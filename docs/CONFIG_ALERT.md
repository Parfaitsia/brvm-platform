# Configuration de l'alerte par courriel

## 1. Ajouter les reglages dans `app/core/config.py`

Dans la classe `Settings`, apres le bloc LLM :

```python
    # ---- Alertes -----------------------------------------------------
    # Vides = alertes desactivees, le systeme fonctionne normalement.
    ALERT_EMAIL_TO: str = ""
    ALERT_EMAIL_FROM: str = ""
    ALERT_SMTP_HOST: str = "smtp.gmail.com"
    ALERT_SMTP_PORT: int = 587
    ALERT_SMTP_USER: str = ""
    ALERT_SMTP_PASSWORD: str = ""
```

## 2. Obtenir un mot de passe d'application Gmail

Le mot de passe habituel du compte ne fonctionne pas avec SMTP.

1. Compte Google > Securite
2. Activer la validation en deux etapes si ce n'est pas fait
3. Rechercher "Mots de passe des applications"
4. Creer un mot de passe pour "Autre" nomme par exemple "BRVM"
5. Copier les 16 caracteres affiches

## 3. Renseigner `.env`

```dotenv
ALERT_EMAIL_TO=ton.adresse@exemple.com
ALERT_EMAIL_FROM=ton.compte@gmail.com
ALERT_SMTP_HOST=smtp.gmail.com
ALERT_SMTP_PORT=587
ALERT_SMTP_USER=ton.compte@gmail.com
ALERT_SMTP_PASSWORD=les16caracteres
```

## 4. Tester

```powershell
python scripts/health_check.py --test-alert
```

Un courriel de controle doit arriver dans la minute.

## 5. Verifier en conditions reelles

```powershell
docker compose stop postgres
python scripts/health_check.py
docker compose start postgres
```

Tu dois recevoir une alerte signalant que la base est injoignable.
