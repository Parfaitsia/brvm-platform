"""Alerte par courriel quand le pipeline echoue.

POURQUOI
--------
Trois incidents silencieux depuis le debut du projet : deux mois de donnees
perdues en mai-juillet 2026 (Docker eteint), une seance fantome enregistree
avant cloture, et le pipeline interrompu le 5 aout. A chaque fois le
probleme a ete decouvert par hasard, plusieurs jours apres.

Six portefeuilles papier dependent maintenant du pipeline quotidien : une
interruption non detectee fausse une experience prevue pour six mois.

CONFIGURATION (.env)
--------------------
    ALERT_EMAIL_TO=toi@exemple.com
    ALERT_EMAIL_FROM=ton.compte@gmail.com
    ALERT_SMTP_HOST=smtp.gmail.com
    ALERT_SMTP_PORT=587
    ALERT_SMTP_USER=ton.compte@gmail.com
    ALERT_SMTP_PASSWORD=mot_de_passe_application

Pour Gmail, il faut un "mot de passe d'application" (Compte Google >
Securite > Validation en deux etapes > Mots de passe des applications).
Le mot de passe habituel du compte ne fonctionne pas.

Sans configuration, les alertes sont simplement ecrites dans le journal :
le systeme continue de fonctionner normalement.
"""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from functools import lru_cache

from app.core.logging import get_logger

logger = get_logger(__name__)


@lru_cache(maxsize=1)
def _config() -> dict:
    """Configuration SMTP, lue depuis les settings du projet."""
    from app.core.config import get_settings

    s = get_settings()
    return {
        "to": getattr(s, "ALERT_EMAIL_TO", "") or "",
        "from": getattr(s, "ALERT_EMAIL_FROM", "") or "",
        "host": getattr(s, "ALERT_SMTP_HOST", "") or "",
        "port": int(getattr(s, "ALERT_SMTP_PORT", 587) or 587),
        "user": getattr(s, "ALERT_SMTP_USER", "") or "",
        "password": getattr(s, "ALERT_SMTP_PASSWORD", "") or "",
    }


def is_configured() -> bool:
    c = _config()
    return bool(c["to"] and c["host"] and c["user"] and c["password"])


def send_alert(subject: str, body: str) -> bool:
    """Envoie une alerte. Retourne False si non configuree ou en echec.

    L'echec d'envoi ne doit jamais interrompre le pipeline : une alerte
    qui plante serait pire que pas d'alerte du tout.
    """
    c = _config()
    if not is_configured():
        logger.warning("alerte_non_configuree", sujet=subject)
        return False

    message = EmailMessage()
    message["Subject"] = f"[BRVM] {subject}"
    message["From"] = c["from"] or c["user"]
    message["To"] = c["to"]
    message.set_content(body)

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(c["host"], c["port"], timeout=30) as server:
            server.starttls(context=context)
            server.login(c["user"], c["password"])
            server.send_message(message)
        logger.info("alerte_envoyee", sujet=subject, destinataire=c["to"])
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("alerte_echec", error=str(exc)[:200])
        return False
