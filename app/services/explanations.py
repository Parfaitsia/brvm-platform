"""Moteur d'explication des mouvements de prix.

PRINCIPE ANTI-HALLUCINATION :
1. Les PREUVES sont collectees de facon deterministe (SQL sur nos donnees).
2. La REDACTION ne peut utiliser que ces preuves.
3. Sans preuve suffisante -> "cause non identifiee". C'est une reponse valide.

Le LLM (optionnel) ne fait que reformuler les preuves en francais naturel.
Il ne recoit aucune liberte factuelle.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date

import httpx

# Seuils de detection
SIGNIFICANT_MOVE_PCT = 0.03      # variation jugee notable
VOLUME_SPIKE_RATIO = 3.0         # volume vs mediane 30j
MARKET_MOVE_PCT = 0.01           # mouvement de marche juge notable
DIVIDEND_WINDOW_DAYS = 5         # proximite d'un detachement
NEWS_WINDOW_DAYS = 3             # une publication de moins de 3 jours peut
                                 # expliquer un mouvement

# Sika publie chaque soir un commentaire de seance intitule "BRVM : ...".
# Ces textes DECRIVENT ce qui vient de se passer : les presenter comme une
# cause possible reviendrait a prendre le compte rendu pour l'explication.
MARKET_REPORT_RE = re.compile(r"^\s*BRVM\s*[:\-]", re.I)

# Secteurs BRVM (referentiel manuel, companies.sector n'est pas alimente)
SECTORS: dict[str, str] = {
    # Telecommunications
    "SNTS": "Telecommunications", "ONTBF": "Telecommunications",
    "ORAC": "Telecommunications",
    # Finance
    "BOAB": "Finance", "BOABF": "Finance", "BOAC": "Finance",
    "BOAM": "Finance", "BOAN": "Finance", "BOAS": "Finance",
    "BICB": "Finance", "BICC": "Finance", "CBIBF": "Finance",
    "ECOC": "Finance", "NSBC": "Finance", "SGBC": "Finance",
    "SIBC": "Finance", "ETIT": "Finance", "ORGT": "Finance",
    "SAFC": "Finance",
    # Agriculture
    "PALC": "Agriculture", "SOGC": "Agriculture", "SPHC": "Agriculture",
    "SCRC": "Agriculture", "SICC": "Agriculture",
    # Energie / distribution carburants
    "TTLC": "Energie", "TTLS": "Energie", "SHEC": "Energie",
    # Services publics
    "SDCC": "Services publics", "CIEC": "Services publics",
    # Consommation
    "NTLC": "Consommation", "SLBC": "Consommation", "UNLC": "Consommation",
    "STBC": "Consommation",
    # Industrie
    "UNXC": "Industrie", "FTSC": "Industrie", "CABC": "Industrie",
    "SIVC": "Industrie", "SEMC": "Industrie", "SMBC": "Industrie",
    "STAC": "Industrie", "CRSC": "Industrie", "ERIM": "Industrie",
    # Distribution / transport / services
    "CFAC": "Distribution", "PRSC": "Distribution", "BNBC": "Distribution",
    "ABJC": "Services", "SDSC": "Transport", "MOVI": "Transport",
    "NEIC": "Services", "LNBB": "Services",
}


@dataclass
class Evidence:
    """Faits collectes — aucune interpretation a ce stade."""

    ticker: str
    trade_date: date
    close: float
    previous_close: float
    change_pct: float
    volume: int
    median_volume_30d: float
    volume_ratio: float
    market_avg_change_pct: float
    market_up_ratio: float
    sector: str | None = None
    sector_avg_change_pct: float | None = None
    sector_peers: int = 0
    dividend_ex_date: date | None = None
    dividend_amount: float | None = None
    news: list[dict] = field(default_factory=list)

    @property
    def is_significant(self) -> bool:
        return abs(self.change_pct) >= SIGNIFICANT_MOVE_PCT


def is_market_report(title: str) -> bool:
    """Un commentaire de seance decrit le mouvement, il ne l'explique pas."""
    return bool(MARKET_REPORT_RE.match(title or ""))


def causal_news(news: list[dict]) -> list[dict]:
    """Publications susceptibles d'avoir INFLUENCE le cours.

    On ecarte les commentaires de seance : citer "BOA CI prolonge son rallye"
    pour expliquer la hausse de BOA CI serait un raisonnement circulaire.
    """
    return [n for n in news if not is_market_report(n.get("title", ""))]


def _news_mention(ev: "Evidence") -> str:
    """Phrase evoquant les publications recentes, sans affirmer de causalite.

    Une publication proche d'un mouvement est un indice, pas une preuve :
    la formulation reste au conditionnel. Les commentaires de seance sont
    signales comme tels.
    """
    causal = causal_news(ev.news)
    reports = [n for n in ev.news if is_market_report(n.get("title", ""))]

    parts: list[str] = []
    if causal:
        first = causal[0]
        others = len(causal) - 1
        suffix = (
            f" ({others} autre publication sur la meme periode)"
            if others == 1
            else f" ({others} autres publications sur la meme periode)"
            if others > 1
            else ""
        )
        parts.append(
            f" Une publication du {first.get('date','')} est susceptible "
            f"d'avoir joue : \u00ab {(first.get('title') or '').strip()} "
            f"\u00bb{suffix}."
        )
    if reports:
        parts.append(
            f" Sika a par ailleurs commente cette seance "
            f"(\u00ab {(reports[0].get('title') or '').strip()} \u00bb) : "
            f"ce compte rendu decrit le mouvement, il ne l'explique pas."
        )
    return "".join(parts)


@dataclass
class Explanation:
    ticker: str
    trade_date: date
    change_pct: float
    confidence: str          # HIGH / MEDIUM / LOW / UNKNOWN
    primary_cause: str       # code court
    text: str                # redaction lisible
    evidence_used: list[str] = field(default_factory=list)


# ============================================================================
# Analyse des preuves -> cause + confiance (deterministe, testable)
# ============================================================================
def analyse(ev: Evidence) -> Explanation:
    """Deduit la cause la plus probable a partir des seules preuves.

    Ordre de priorite : dividende > marche entier > secteur > volume > inconnu.
    """
    used: list[str] = []
    direction = "hausse" if ev.change_pct > 0 else "baisse"
    move = f"{ev.change_pct*100:+.2f}%"
    head = (
        f"{ev.ticker} : {direction} de {move} le {ev.trade_date} "
        f"({ev.previous_close:,.0f} -> {ev.close:,.0f} FCFA)."
    )

    # --- 1. Detachement de dividende ---
    if ev.dividend_ex_date is not None and ev.change_pct < 0:
        gap = abs((ev.trade_date - ev.dividend_ex_date).days)
        theo = -(ev.dividend_amount or 0) / ev.previous_close
        if gap <= DIVIDEND_WINDOW_DAYS and abs(theo) > 0.005:
            used.append("dividende")
            conf = "MEDIUM"  # nos ex-dates sont approximees
            txt = (
                f"{head} Un detachement de dividende de "
                f"{ev.dividend_amount:,.0f} FCFA est situe autour du "
                f"{ev.dividend_ex_date} (a {gap} jour(s)), ce qui implique "
                f"mecaniquement une baisse theorique de {theo*100:.1f}%. "
                f"La baisse observee est donc probablement technique, "
                f"pas un signal negatif. "
                f"Reserve : nos dates ex-dividende sont approximees."
            )
            if ev.news:
                used.append("publication")
                txt += _news_mention(ev)
            return Explanation(ev.ticker, ev.trade_date, ev.change_pct,
                               conf, "DIVIDEND_DETACHMENT", txt, used)

    # --- 2. Mouvement general du marche ---
    same_way = (ev.change_pct > 0) == (ev.market_avg_change_pct > 0)
    if same_way and abs(ev.market_avg_change_pct) >= MARKET_MOVE_PCT:
        used.append("marche")
        share = ev.market_avg_change_pct / ev.change_pct if ev.change_pct else 0
        if share >= 0.6:
            conf, cause = "HIGH", "MARKET_WIDE"
            explan = (
                f"Le mouvement suit celui du marche : l'ensemble de la cote "
                f"varie de {ev.market_avg_change_pct*100:+.2f}% ce jour "
                f"({ev.market_up_ratio*100:.0f}% des titres en hausse). "
                f"Le titre ne se distingue pas particulierement."
            )
        else:
            conf, cause = "MEDIUM", "MARKET_AMPLIFIED"
            explan = (
                f"Le marche varie de {ev.market_avg_change_pct*100:+.2f}% "
                f"({ev.market_up_ratio*100:.0f}% de titres en hausse) : la "
                f"tendance generale explique une partie du mouvement, mais le "
                f"titre amplifie nettement le mouvement d'ensemble."
            )
        if ev.sector_avg_change_pct is not None and ev.sector_peers >= 2:
            used.append("secteur")
            explan += (
                f" Le secteur {ev.sector} varie de "
                f"{ev.sector_avg_change_pct*100:+.2f}% en moyenne "
                f"({ev.sector_peers} autres titres)."
            )
        if ev.news:
            used.append("publication")
            explan += _news_mention(ev)
        return Explanation(ev.ticker, ev.trade_date, ev.change_pct,
                           conf, cause, f"{head} {explan}", used)

    # --- 3. Mouvement sectoriel ---
    if (
        ev.sector_avg_change_pct is not None
        and ev.sector_peers >= 2
        and (ev.change_pct > 0) == (ev.sector_avg_change_pct > 0)
        and abs(ev.sector_avg_change_pct) >= MARKET_MOVE_PCT
    ):
        used.append("secteur")
        txt = (
            f"{head} Le secteur {ev.sector} evolue dans le meme sens "
            f"({ev.sector_avg_change_pct*100:+.2f}% en moyenne sur "
            f"{ev.sector_peers} autres titres) alors que le marche global "
            f"varie de {ev.market_avg_change_pct*100:+.2f}%. Le mouvement "
            f"semble donc sectoriel plutot que propre a la societe."
        )
        if ev.news:
            used.append("publication")
            txt += _news_mention(ev)
        return Explanation(ev.ticker, ev.trade_date, ev.change_pct,
                           "MEDIUM", "SECTOR_MOVE", txt, used)

    # --- 4. Anomalie de volume, sans cause identifiee ---
    if ev.volume_ratio >= VOLUME_SPIKE_RATIO:
        used.append("volume")
        txt = (
            f"{head} Le volume atteint {ev.volume:,} titres, soit "
            f"{ev.volume_ratio:.1f} fois la mediane des 30 dernieres seances "
            f"({ev.median_volume_30d:,.0f}), alors que ni le marche "
            f"({ev.market_avg_change_pct*100:+.2f}%) ni le secteur "
            f"n'expliquent le mouvement."
        )
        if causal_news(ev.news):
            used.append("publication")
            txt += _news_mention(ev)
            conf, cause = "MEDIUM", "VOLUME_SPIKE_WITH_NEWS"
        else:
            txt += (
                " Un flux acheteur ou vendeur important est intervenu sur le "
                "titre, mais nos donnees ne permettent pas d'en identifier "
                "la cause."
            )
            conf, cause = "LOW", "VOLUME_SPIKE_UNEXPLAINED"
        return Explanation(ev.ticker, ev.trade_date, ev.change_pct,
                           conf, cause, txt, used)

    # --- 5. Rien de probant ---
    if causal_news(ev.news):
        used.append("publication")
        txt = (
            f"{head} Ni le marche ({ev.market_avg_change_pct*100:+.2f}%) ni le "
            f"volume ({ev.volume:,} titres, dans la normale) n'expliquent ce "
            f"mouvement."
            + _news_mention(ev)
            + " Le rapprochement reste indicatif : la proximite dans le temps "
            "ne prouve pas le lien de cause a effet."
        )
        return Explanation(ev.ticker, ev.trade_date, ev.change_pct,
                           "LOW", "NEWS_NEARBY", txt, used)

    txt = (
        f"{head} Aucune cause identifiable dans nos donnees : le marche varie "
        f"de {ev.market_avg_change_pct*100:+.2f}%, le volume "
        f"({ev.volume:,} titres) reste dans la normale, et aucune publication "
        f"n'est rattachee au titre a cette date. "
        f"Sur un marche peu liquide comme la BRVM, un mouvement isole peut "
        f"resulter d'une simple transaction de taille moyenne."
    )
    return Explanation(ev.ticker, ev.trade_date, ev.change_pct,
                       "UNKNOWN", "NO_CAUSE_FOUND", txt, used)


# ============================================================================
# Couche LLM optionnelle — reformulation SANS ajout de faits
# ============================================================================
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "llama-3.3-70b-versatile"

SYSTEM_PROMPT = """Tu es analyste financier sur la BRVM (bourse d'Afrique de l'Ouest).

REGLES ABSOLUES :
- Tu ne disposes QUE des faits fournis. Tu n'as AUCUNE autre connaissance utilisable.
- Il est INTERDIT d'inventer une cause, un evenement, une actualite ou un chiffre.
- Si les faits ne suffisent pas, ecris explicitement que la cause n'est pas identifiee.
- Ne fais aucune recommandation d'achat ou de vente.
- Reponds en francais, 3 phrases maximum, ton factuel et sobre.
"""


def enrich_with_llm(expl: Explanation, ev: Evidence) -> Explanation:
    """Reformule l'explication via Groq. Retourne l'original si indisponible."""
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        return expl

    facts = [
        f"Titre : {ev.ticker} ({ev.sector or 'secteur inconnu'})",
        f"Date : {ev.trade_date}",
        f"Cours : {ev.previous_close:,.0f} -> {ev.close:,.0f} FCFA "
        f"({ev.change_pct*100:+.2f}%)",
        f"Volume : {ev.volume:,} titres (mediane 30j : "
        f"{ev.median_volume_30d:,.0f}, ratio {ev.volume_ratio:.1f}x)",
        f"Marche global ce jour : {ev.market_avg_change_pct*100:+.2f}% "
        f"({ev.market_up_ratio*100:.0f}% de titres en hausse)",
    ]
    if ev.sector_avg_change_pct is not None:
        facts.append(
            f"Secteur {ev.sector} : {ev.sector_avg_change_pct*100:+.2f}% "
            f"sur {ev.sector_peers} autres titres"
        )
    if ev.dividend_ex_date:
        facts.append(
            f"Dividende de {ev.dividend_amount:,.0f} FCFA, ex-date approximative "
            f"{ev.dividend_ex_date}"
        )
    for n in ev.news[:3]:
        facts.append(f"Actualite {n.get('date','?')} : {n.get('title','')}")

    user = (
        "FAITS DISPONIBLES :\n" + "\n".join(f"- {f}" for f in facts)
        + f"\n\nCONCLUSION DE L'ANALYSE AUTOMATIQUE : {expl.primary_cause} "
        f"(confiance {expl.confidence})\n\n"
        "Redige l'explication du mouvement en respectant strictement les regles."
    )

    try:
        r = httpx.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": GROQ_MODEL,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user},
                ],
                "temperature": 0.2,
                "max_tokens": 300,
            },
            timeout=30,
        )
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"].strip()
        if text:
            expl.text = text
            expl.evidence_used.append("llm")
    except Exception:  # noqa: BLE001
        pass  # on garde la version deterministe
    return expl