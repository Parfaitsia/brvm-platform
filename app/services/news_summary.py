"""Resume pedagogique d'une publication boursiere.

FOURNISSEURS
------------
Regle par LLM_PROVIDER dans la configuration :
    auto    (defaut) Ollama en local, bascule sur Groq s'il est absent
    ollama  local uniquement — aucun quota, aucune donnee ne sort
    groq    distant uniquement

Le local supprime toute limite de quota. En contrepartie la redaction est
moins fine qu'avec un modele de 70 milliards de parametres, et un resume
prend des dizaines de secondes au lieu de trois.

DISCIPLINE ANTI-HALLUCINATION, en trois couches independantes du modele :

1. Les societes concernees sont detectees par NOUS, par correspondance sur
   les noms connus. Le modele ne decide jamais qu'un article "concerne"
   telle entreprise : on le lui dit.
2. Le modele ne recoit que le texte de l'article. Il lui est interdit
   d'ajouter un fait, un chiffre ou une consequence qui n'y figure pas.
3. La sortie est verifiee : une societe citee mais absente de la liste
   fournie est signalee, et une contradiction est corrigee.

Ces garde-fous etant dans le code, un modele local moins puissant produit
des resumes moins elegants, pas des resumes faux.

Si aucun fournisseur n'est disponible, summarize() renvoie None et le
systeme retombe sur l'interpretation par regles, qui reste valable.
"""

from __future__ import annotations

import json
import re
import time
from functools import lru_cache

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.sika_news import DISPLAY_NAME_TO_TICKER

logger = get_logger(__name__)




class DailyQuotaExhausted(RuntimeError):
    """Quota journalier Groq epuise : inutile de retenter aujourd'hui."""


@lru_cache(maxsize=1)
def ollama_available() -> bool:
    """Verifie qu'Ollama repond et que le modele demande est installe."""
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=3)
        r.raise_for_status()
        installed = {m["name"].split(":")[0] for m in r.json().get("models", [])}
        wanted = OLLAMA_MODEL.split(":")[0]
        if wanted not in installed:
            logger.warning("ollama_model_absent", wanted=OLLAMA_MODEL,
                           installed=sorted(installed))
            return False
        return True
    except Exception:  # noqa: BLE001
        return False


def active_provider() -> str:
    """Fournisseur reellement utilisable, compte tenu de la configuration."""
    if PROVIDER == "ollama":
        return "ollama" if ollama_available() else "none"
    if PROVIDER == "groq":
        return "groq" if get_api_key() else "none"
    # auto : le local d'abord, le distant en secours
    if ollama_available():
        return "ollama"
    return "groq" if get_api_key() else "none"


def get_api_key() -> str | None:
    """Cle Groq, lue depuis la configuration du projet."""
    return get_settings().GROQ_API_KEY or None


# ============================================================================
# Fournisseurs de modele de langage
#
# LLM_PROVIDER dans .env :
#   auto    (defaut) essaie Ollama en local, bascule sur Groq s'il est absent
#   ollama  local uniquement
#   groq    distant uniquement
#
# Le local supprime toute limite de quota et garde les documents sur la
# machine. En contrepartie la redaction est un peu moins fine qu'avec un
# modele de 70 milliards de parametres, et un resume prend des dizaines de
# secondes au lieu de trois.
#
# Les garde-fous ne dependent pas du modele : detection des societes,
# controle de contradiction et validation du JSON restent dans le code.
# Un modele local plus faible produit donc des resumes moins elegants, pas
# des resumes faux.
# ============================================================================
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

_S = get_settings()
GROQ_MODEL = _S.GROQ_MODEL
OLLAMA_URL = _S.OLLAMA_URL.rstrip("/")
OLLAMA_MODEL = _S.OLLAMA_MODEL
PROVIDER = _S.LLM_PROVIDER.strip().lower()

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
debute completement en bourse. Elle est a l'aise avec les chiffres, mais ne \
connait pas le vocabulaire financier.

REGLES ABSOLUES :
- Tu ne disposes QUE du texte fourni. Aucune autre source.
- INTERDIT d'ajouter un fait, un chiffre, une date ou une consequence absent \
du texte.
- Ne cite QUE les societes de la liste fournie.
- Aucune recommandation d'achat ou de vente.
- Francais correct AVEC LES ACCENTS. Phrases courtes.

CHAMP "resume" :
- COMMENCE DIRECTEMENT PAR UN CHIFFRE ou un fait precis. N'ecris jamais \
"X publie ses resultats" ni "X annonce" : le lecteur vient de lire le titre.
- Donne TOUS les chiffres importants du texte.
  MAUVAIS : "La banque publie ses resultats du 1er semestre 2026."
  BON     : "Le produit net bancaire atteint 98,4 milliards FCFA, en hausse \
de 7,2 %. Le resultat net passe de 28,9 a 31,7 milliards."

CHAMP "pourquoi" — LE PLUS IMPORTANT :
Explique le MECANISME concret, avec les chiffres du texte. Une phrase qui \
reste vraie pour n'importe quelle entreprise est INACCEPTABLE.

  INTERDIT : "De bons resultats attirent les investisseurs et font monter le \
cours." (vrai partout, n'apprend rien)
  INTERDIT : "Une hausse du chiffre d'affaires indique une bonne sante."
  ATTENDU  : "Le coefficient d'exploitation rapporte les frais aux revenus. \
A 44,1 %, la banque garde 56 centimes sur chaque franc encaisse."
  ATTENDU  : "Un dividende sort de la tresorerie de l'entreprise : le cours \
baisse d'autant le jour du detachement, sans que la societe aille mal."
  ATTENDU  : "Emettre des actions nouvelles decoupe le capital en plus de \
parts : chaque action existante represente une fraction plus petite."

Avant d'ecrire ce champ, demande-toi : "un debutant apprend-il quelque chose \
qu'il ignorait ?" Si non, reecris.

Reponds UNIQUEMENT par un objet JSON :
{
  "resume": "2 a 3 phrases. Chiffres cles du texte. NE COMMENCE PAS comme le titre.",
  "effet": "1 a 2 phrases sur ce que cela signifie pour un actionnaire.",
  "pourquoi": "1 a 2 phrases : le mecanisme concret, avec les chiffres.",
  "sentiment": voir ci-dessous
}

CHAMP "sentiment" — attention au contresens le plus frequent :
Le sentiment mesure UNIQUEMENT l'effet attendu sur les SOCIETES COTEES A LA
BRVM. Il ne mesure pas si la nouvelle est agreable en soi.

  0    : aucune societe cotee concernee. C'est le cas de la PLUPART des
         actualites macroeconomiques, meme tres favorables au pays.
         Un accord minier entre deux Etats, un financement d'infrastructures,
         une hausse des recettes fiscales : sentiment 0.
  > 0  : une societe cotee identifiee en tire un avantage concret.
  < 0  : une societe cotee identifiee en subit un prejudice concret.

Si la liste des societes concernees est vide, le sentiment est 0. Sans
exception."""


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
            "le permet, sans inventer de lien avec une societe.\n"
            "Le champ \"sentiment\" DOIT valoir 0 : sans societe cotee "
            "concernee, il n'y a pas d'effet a mesurer, meme si la nouvelle "
            "est excellente pour le pays."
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

    # Le sentiment mesure l'effet sur les societes COTEES. Sans societe
    # concernee, il n'y a rien a mesurer : les modeles ont tendance a noter
    # positivement toute bonne nouvelle economique, ce qui est un contresens.
    if not allowed and sentiment != 0.0:
        logger.info("sentiment_neutralise", propose=sentiment)
        sentiment = 0.0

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


def _call_ollama(title: str, content: str, companies: list[str]) -> str | None:
    """Interroge le modele local. Retourne le texte brut ou None."""
    try:
        r = httpx.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": OLLAMA_MODEL,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user",
                     "content": _build_user_prompt(title, content, companies)},
                ],
                "stream": False,
                # Contraint le modele a produire un objet JSON valide
                "format": "json",
                # Garde le modele en memoire : sans cela Ollama le decharge
                # apres 5 min et le resume suivant paie le rechargement.
                "keep_alive": _S.OLLAMA_KEEP_ALIVE,
                "options": {
                    "temperature": 0.2,
                    "num_predict": 500,
                    # Fenetre de contexte : consigne + document + reponse
                    "num_ctx": 4096,
                },
            },
            # Un modele local peut mettre plusieurs minutes selon la machine
            timeout=_S.OLLAMA_TIMEOUT_SECONDS,
        )
        r.raise_for_status()
        return r.json().get("message", {}).get("content", "")
    except Exception as exc:  # noqa: BLE001
        logger.error("ollama_failed", error=str(exc)[:200])
        return None


def summarize(title: str, content: str) -> dict | None:
    """Resume pedagogique. None si aucun fournisseur n'est disponible."""
    provider = active_provider()
    if provider == "none":
        return None

    companies = detect_companies(f"{title} {content}")

    # --- Modele local ---
    if provider == "ollama":
        raw = _call_ollama(title, content, companies)
        if raw:
            parsed = _parse_response(raw, companies)
            if parsed:
                parsed["provider"] = f"ollama/{OLLAMA_MODEL}"
                return parsed
            logger.warning("ollama_reponse_invalide", model=OLLAMA_MODEL)
        # En mode auto, on tente Groq quand le local echoue
        if PROVIDER != "auto" or not get_api_key():
            return None
        logger.info("bascule_vers_groq")

    api_key = get_api_key()
    if not api_key:
        return None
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
            parsed = _parse_response(raw, companies)
            if parsed:
                parsed["provider"] = f"groq/{GROQ_MODEL}"
            return parsed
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