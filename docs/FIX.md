# Correctif doublons CRSC/SEMC et ERIM/SIVC

## Cause

Deux societes cotees ont ete renommees. Sika affiche le nom actuel,
la cote BRVM conserve le ticker historique :

| Nom affiche par Sika | Ancien nom | Ticker BRVM |
|---|---|---|
| CROWN SIEM | (devenue Eviosys Packaging) | **SEMC** |
| ERIUM | (ex-Sivom) | **SIVC** |

Le dictionnaire `NAME_TO_TICKER` de `app/scrapers/sika.py` traduisait ces
noms en `CRSC` et `ERIM`, tickers qui n'existent pas dans l'historique.
Resultat : depuis le 22 mai 2026, deux tickers recoivent chaque jour la
meme cotation, ce qui fausse les moyennes sectorielles.

## 1. Corriger le mapping

Dans `app/scrapers/sika.py`, dictionnaire `NAME_TO_TICKER` :

REMPLACER
    "CROWN SIEM": "CRSC",
PAR
    # Crown Siem est devenue Eviosys Packaging ; la cote conserve SEMC
    "CROWN SIEM": "SEMC",

REMPLACER
    "ERIUM": "ERIM",
PAR
    # Erium est l'ex-Sivom ; la cote conserve SIVC
    "ERIUM": "SIVC",

SUPPRIMER egalement les lignes devenues redondantes si elles existent :
    "EVIOSYS PACKAGING SIEM COTE D'IVOIRE": "SEMC",
    "ERIUM COTE D'IVOIRE": "SIVC",
(les conserver ne nuit pas : elles pointent deja vers le bon ticker)

## 2. Corriger le mapping du telechargeur historique

Dans `app/scrapers/sika_history.py`, dictionnaire `SIKA_CODES` :
supprimer les deux entrees erronees, qui pointaient vers des pages
inexistantes (elles avaient d'ailleurs echoue au telechargement) :

    "CRSC": "CRSC.ci",
    "ERIM": "ERIM.ci",

## 3. Nettoyer les donnees deja creees

```powershell
docker compose exec postgres psql -U brvm -d brvm -c "DELETE FROM price_movement_explanations WHERE company_id IN (SELECT id FROM companies WHERE ticker IN ('CRSC','ERIM')); DELETE FROM signals WHERE company_id IN (SELECT id FROM companies WHERE ticker IN ('CRSC','ERIM')); DELETE FROM predictions WHERE company_id IN (SELECT id FROM companies WHERE ticker IN ('CRSC','ERIM')); DELETE FROM prices WHERE company_id IN (SELECT id FROM companies WHERE ticker IN ('CRSC','ERIM')); DELETE FROM companies WHERE ticker IN ('CRSC','ERIM');"
```

Les 7 seances supprimees sont deja presentes sous SEMC et SIVC : aucune
donnee n'est perdue.

## 4. Verifier

```powershell
docker compose exec postgres psql -U brvm -d brvm -c "SELECT COUNT(*) AS societes FROM companies;"
python scripts/run_daily_scraping.py --force
docker compose exec postgres psql -U brvm -d brvm -c "SELECT c.ticker, p.close_price, p.volume FROM prices p JOIN companies c ON c.id=p.company_id WHERE c.ticker IN ('SEMC','SIVC') AND p.trade_date=(SELECT MAX(trade_date) FROM prices);"
```

Attendu : 48 societes au lieu de 50, et SEMC/SIVC alimentes par le
scraping quotidien avec leur historique intact.
