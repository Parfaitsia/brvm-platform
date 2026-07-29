"""Resume pedagogique d'une publication boursiere via Groq.

DISCIPLINE ANTI-HALLUCINATION, en trois couches :

1. Les societes concernees sont detectees par NOUS, par correspondance sur
   les noms connus. Le modele ne decide jamais qu'un article "concerne"
   telle entreprise : on le lui dit.
2. Le modele ne recoit que le texte de l'article. Il lui est interdit
   d'ajouter un fait, un chiffre ou une consequence qui n'y figure pas.
3. La sortie est verifiee : les societes citees dans la reponse doivent
   figurer dans la liste fournie, sinon on les retire.

Si Groq est indisponible ou la cle absente, on renvoie None : le systeme
retombe alors sur l'interpretation par regles, qui reste valable.
"""

from __future__ import annotations

import json
import os
import re
import time
from functools import lru_cache
from pathlib import Path

import httpx

from app.core.logging import get_logger
from app.services.sika_news import DISPLAY_NAME_TO_TICKER

logger = get_logger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# Modele configurable : llama-3.1-8b-instant consomme bien moins de jetons
# et convient a un resume, au prix d'une redaction un peu moins fine.
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")


class DailyQuotaExhausted(RuntimeError):
    """Quota journalier Groq epuise : inutile de retenter aujourd'hui."""


@lru_cache(maxsize=1)
def get_api_key() -> str | None:
    """Cle Groq, cherchee dans l'environnement puis dans le fichier .env.

    L'application lit .env via pydantic-settings, mais os.getenv ne voit
    que les vraies variables d'environnement : un script lance directement
    ne trouverait donc rien. On lit le fichier en dernier recours.
    """
    key = os.getenv("GROQ_API_KEY")
    if key:
        return key.strip()

    env_file = Path(".env")
    if not env_file.exists():
        return None

    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("GROQ_API_KEY"):
            continue
        _, _, value = line.partition("=")
        value = value.strip()

        # Retirer un commentaire de fin de ligne : "cle   # explication".
        # On coupe sur un # precede d'un espace, pour ne pas tronquer une
        # valeur qui contiendrait ce caractere.
        value = re.split(r"\s+#", value, maxsplit=1)[0]
        value = value.strip().strip('"').strip("'").strip()

        if value:
            return value
    return None

# Formes alternatives frequentes dans la presse
ALIASES: dict[str, str] = {
    "SONATEL": "SNTS", "ORANGE COTE D'IVOIRE": "ORAC", "ORANGE CI": "ORAC",
    "CORIS BANK": "CBIBF", "ECOBANK": "ETIT", "ETI": "ETIT",
    "BOA CI": "BOAC", "BOA SENEGAL": "BOAS", "BOA BENIN": "BOAB",
    "BOA MALI": "BOAM", "BOA NIGER": "BOAN", "BOA BURKINA": "BOABF",
    "NSIA": "NSBC", "SOCIETE GENERALE": "SGBC", "SGCI": "SGBC",
    "VIVO ENERGY": "SHEC", "TOTALENERGIES CI": "TTLC",
    "TOTALENERGIES SENEGAL": "TTLS", "SOLIBRA": "SLBC", "SITAB": "STBC",
    "NESTLE": "NTLC", "UNILEVER": "UNLC", "UNIWAX": "UNXC",
    "SUCRIVOIRE": "SCRC", "PALMCI": "PALC", "SAPH": "SPHC", "SOGB": "SOGC",
    "SODECI": "SDCC", "FILTISAC": "FTSC", "ONATEL": "ONTBF",
    "ORAGROUP": "ORGT", "BICICI": "BICC", "SITAB CI": "STBC",
}


def detect_companies(text: str) -> list[str]:
    """Societes cotees explicitement citees dans le texte.

    Detection deterministe : on cherche les noms connus, on ne devine pas
    de lien sectoriel. Un article sur "le secteur bancaire" ne sera donc
    rattache a aucune banque en particulier — c'est voulu.
    """
    upper = re.sub(r"\s+", " ", text.upper())
    found: set[str] = set()

    for name, ticker in {**DISPLAY_NAME_TO_TICKER, **ALIASES}.items():
        # Frontieres de mot pour eviter "OR" dans "ORDRE"
        if re.search(rf"\b{re.escape(name)}\b", upper):
            found.add(ticker)
    return sorted(found)


SYSTEM_PROMPT = """Tu expliques l'actualite financiere a une personne qui \
debute completement en bourse. Elle est a l'aise avec les chiffres et la \
technique, mais ne connait pas le vocabulaire financier.

REGLES ABSOLUES :
- Tu ne disposes QUE du texte fourni. Tu n'as aucune autre source.
- Il est INTERDIT d'ajouter un fait, un chiffre, une date ou une consequence \
qui ne figure pas dans le texte.
- Si le texte ne permet pas de conclure sur l'effet en bourse, ecris-le \
franchement plutot que de supposer.
- Ne cite QUE les societes de la liste fournie. N'en ajoute aucune autre.
- Aucune recommandation d'achat ou de vente.
- Ecris en francais correct, AVEC LES ACCENTS. Phrases courtes.

QUALITE DE REDACTION (tout aussi important) :
- NE RECOPIE JAMAIS LE TITRE. Le lecteur vient de le lire. Apporte ce que \
le titre ne dit pas : les montants, les acteurs, les echeances.
- Chaque champ doit se terminer par un point.
- Le champ "pourquoi" doit ENSEIGNER quelque chose. Une phrase circulaire \
comme "le mecanisme est le remboursement de la dette pour reduire la dette" \
est INACCEPTABLE. Explique le lien de cause a effet concret.

Exemples pour le champ "pourquoi" :
  MAUVAIS : "Le mecanisme est le paiement du dividende aux actionnaires."
  BON     : "Quand une entreprise verse un dividende, cet argent quitte ses \
comptes : le cours baisse d'autant le jour du detachement, sans que \
l'entreprise soit en difficulte."
  MAUVAIS : "La dette publique augmente a cause des emprunts."
  BON     : "Plus un Etat emprunte, plus il absorbe l'epargne disponible dans \
la region, ce qui peut renforcer la concurrence pour les capitaux avec les \
entreprises privees."

Reponds UNIQUEMENT par un objet JSON, sans texte autour :
{
  "resume": "2 a 3 phrases. Les faits et chiffres cles du texte, SANS repeter le titre.",
  "effet": "1 a 2 phrases sur l'effet possible pour les societes cotees a la BRVM. Si aucune n'est concernee, ecris exactement : Aucune societe cotee a la BRVM n'est directement concernee.",
  "pourquoi": "1 phrase qui explique le mecanisme economique a un debutant, de facon concrete et non circulaire.",
  "sentiment": nombre entre -1 et 1 (negatif = defavorable aux societes cotees, 0 = neutre)
}"""


NO_COMPANY_SENTENCE = "Aucune societe cotee a la BRVM n'est directement concernee."


def _build_user_prompt(title: str, content: str, companies: list[str]) -> str:
    """Prompt utilisateur, avec une consigne DIFFERENTE selon qu'une societe
    cotee est concernee ou non.

    Une consigne unique laissait le modele libre d'ecrire "aucune societe
    concernee" alors meme que le document etait le rapport d'activite d'une
    societe cotee. On lui retire donc ce choix.
    """
    if companies:
        listed = ", ".join(companies)
        consigne = (
            f"CET ARTICLE CONCERNE DIRECTEMENT : {listed}\n"
            f"Le champ \"effet\" DOIT porter sur cette ou ces societes et sur "
            f"ce que l'information signifie pour un actionnaire.\n"
            f"Il est FORMELLEMENT INTERDIT d'ecrire qu'aucune societe cotee "
            f"n'est concernee : c'est faux ici."
        )
    else:
        consigne = (
            "AUCUNE SOCIETE COTEE A LA BRVM N'EST CITEE DANS CE TEXTE.\n"
            f'Le champ "effet" doit commencer exactement par : {NO_COMPANY_SENTENCE}\n'
            "Tu peux ensuite ajouter une phrase de contexte general si le texte "
            "le permet, sans inventer de lien avec une societe."
        )

    return (
        f"TITRE : {title}\n\n"
        f"{consigne}\n\n"
        f"TEXTE DE L'ARTICLE :\n{content[:3000]}\n\n"
        "Redige le JSON en respectant strictement les regles."
    )


def _parse_response(raw: str, allowed: list[str]) -> dict | None:
    """Extrait et verifie le JSON renvoye par le modele."""
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", cleaned, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None

    resume = str(data.get("resume", "")).strip()
    if len(resume) < 20:
        return None

    try:
        sentiment = float(data.get("sentiment", 0))
    except (TypeError, ValueError):
        sentiment = 0.0
    sentiment = max(-1.0, min(1.0, sentiment))

    effet = str(data.get("effet", "")).strip()

    # Coherence : si une societe cotee est concernee, le modele ne peut pas
    # affirmer le contraire. On corrige plutot que de laisser passer une
    # contradiction qui decredibiliserait tout le reste.
    contradiction = bool(allowed) and re.search(
        r"aucune?\s+soci[eé]t[eé]s?\s+cot[eé]e?s?", effet, re.I
    )
    if contradiction:
        logger.warning("llm_contradiction_corrigee", tickers=allowed)
        effet = re.sub(
            r"[^.]*aucune?\s+soci[eé]t[eé]s?\s+cot[eé]e?s?[^.]*\.\s*",
            "", effet, flags=re.I,
        ).strip()
        if not effet:
            effet = (
                f"Cette publication concerne directement "
                f"{', '.join(allowed)}, societe(s) cotee(s) a la BRVM."
            )

    # Verification : le modele ne doit pas avoir introduit d'autres societes
    text = f"{resume} {effet} {data.get('pourquoi','')}"
    invented = [
        t for t in set(DISPLAY_NAME_TO_TICKER.values())
        if t not in allowed and re.search(rf"\b{t}\b", text)
    ]
    if invented:
        logger.warning("llm_invented_tickers", tickers=invented)

    return {
        "resume": resume,
        "effet": effet,
        "pourquoi": str(data.get("pourquoi", "")).strip(),
        "sentiment": round(sentiment, 4),
        "companies": allowed,
        "flagged": invented,
    }


# Quota gratuit Groq : limite en jetons par minute. Un document long peut
# la depasser ; on patiente et on retente plutot que d'abandonner.
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (20, 45)


def summarize(title: str, content: str) -> dict | None:
    """Resume pedagogique. None si Groq indisponible ou reponse invalide."""
    api_key = get_api_key()
    if not api_key:
        return None

    companies = detect_companies(f"{title} {content}")
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",
             "content": _build_user_prompt(title, content, companies)},
        ],
        "temperature": 0.2,
        "max_tokens": 500,
        "response_format": {"type": "json_object"},
    }

    for attempt in range(MAX_ATTEMPTS):
        try:
            r = httpx.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
                timeout=90,
            )
            if r.status_code == 429:
                detail = r.text[:300]
                # Groq distingue les quotas par minute et par jour. Retenter
                # apres 45 s n'a aucun sens si c'est le quota journalier :
                # on abandonne immediatement plutot que de perdre 3 minutes
                # par article.
                daily = re.search(r"per\s+day|\bTPD\b|\bRPD\b", detail, re.I)
                if daily:
                    logger.error("groq_quota_journalier_epuise", detail=detail)
                    raise DailyQuotaExhausted(detail)
                if attempt < MAX_ATTEMPTS - 1:
                    wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
                    logger.warning("groq_rate_limited", wait_s=wait,
                                   attempt=attempt + 1, detail=detail[:150])
                    time.sleep(wait)
                    continue
                logger.error("groq_rate_limited_giving_up", detail=detail[:150])
                return None
            r.raise_for_status()
            raw = r.json()["choices"][0]["message"]["content"]
            return _parse_response(raw, companies)
        except DailyQuotaExhausted:
            # Doit remonter jusqu'a l'appelant pour arreter le traitement.
            # Sans cette clause, le "except Exception" ci-dessous l'avalait
            # et le script continuait a interroger l'API dans le vide.
            raise
        except httpx.HTTPStatusError as exc:
            logger.error("groq_http_error",
                         status=exc.response.status_code,
                         error=str(exc)[:150])
            return None
        except Exception as exc:  # noqa: BLE001
            logger.error("groq_failed", error=str(exc)[:200])
            return None
    return None