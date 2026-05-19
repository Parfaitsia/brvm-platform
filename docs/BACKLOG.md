# SIA BRVM Solution — Backlog Atomique

> Chaque ticket est conçu pour être livrable en **1 à 3 jours** par un seul ingénieur.
> Format : `BRVM-XXX` | Phase | Estimation (j) | Dépendances | Acceptance Criteria

---

## Légende
- 🟢 = peut commencer immédiatement (pas de dépendance)
- 🟡 = dépend d'un ou plusieurs tickets
- 🔴 = bloquant pour la suite de la phase

---

## PHASE 0 — Fondation

### BRVM-001 🟢 🔴 — Init repo + structure dossiers (0.5j)
- Créer repo GitHub `brvm-platform`
- Structure `/app`, `/db`, `/deploy`, `/docs`, `/tests` selon ARCHITECTURE.md
- Branche `main` protégée (require PR + 1 review + CI green)
- `.gitignore` Python + Node + IDE
- `README.md` de base
- **AC** : `tree -L 2` montre la structure complète

### BRVM-002 🟡 🔴 — Pre-commit hooks (0.5j) — dépend 001
- Ruff (lint Python), Black (format), Mypy (types stricts)
- ESLint + Prettier (frontend)
- Commitlint (conventional commits)
- **AC** : `pre-commit run --all-files` passe au vert

### BRVM-003 🟡 🔴 — Docker compose + .env (1j) — dépend 001
- Copier `docker-compose.yml` fourni
- Créer `.env.example`
- Dockerfiles vides squelettes (`deploy/Dockerfile.api`, `.worker`, `.frontend`)
- **AC** : `docker compose config` valide la syntaxe

### BRVM-004 🟡 🔴 — Schéma DB + Alembic (1.5j) — dépend 003
- Copier `db/schema.sql`
- Configurer Alembic avec autogeneration
- Migration initiale = schema complet
- Tests de migration up/down
- **AC** : `alembic upgrade head` crée toutes les tables ; `alembic downgrade base` les supprime

### BRVM-005 🟡 — CI GitHub Actions (1j) — dépend 002
- Workflow `ci.yml` : lint + tests Python sur push + PR
- Workflow `ci-frontend.yml` pour Next.js
- Service container Postgres pour tests
- Badge dans README
- **AC** : un commit hello-world déclenche CI verte

### BRVM-006 🟡 — Base FastAPI hello world (1j) — dépend 003,004
- `app/main.py` minimal avec endpoint `/health`
- Connexion DB async (asyncpg + SQLAlchemy 2)
- Connexion Redis
- Logs structurés (structlog)
- **AC** : `curl localhost:8000/health` retourne `{"status":"ok","db":"ok","redis":"ok"}`

---

## PHASE 1 — Ingestion

### BRVM-101 🟢 — Scraper BRVM prix (2j)
- Playwright headless avec user-agent rotation
- Parse table cotation BRVM officielle
- Sortie : list[PriceData] validée Pydantic
- Tests avec fixtures HTML capturées
- **AC** : Récupère prix de 10 tickers connus avec valeurs cohérentes

### BRVM-102 🟢 — Scraper Sika Finance fallback (1.5j)
- Même contrat que BRVM-101
- Source de secours si BRVM indisponible
- **AC** : Mêmes 10 tickers, écart < 0.1% vs BRVM

### BRVM-103 🟡 — Validation croisée des prix (1j) — dépend 101,102
- Si écart > 1% entre sources → flag + log + alerte
- Choisit source primaire BRVM, fallback Sika
- **AC** : Test simulant divergence déclenche bien l'alerte

### BRVM-104 🟢 — Scraper Financial Afrik news (1.5j)
- Récupère titre + contenu + date publication
- Dédup par `source_url_hash`
- **AC** : Pas de doublons, dates parsées correctement

### BRVM-105 🟢 — Scraper BCEAO macro (1.5j)
- Indicateurs : TPM, inflation UEMOA, réserves FX
- Cadence mensuelle (job séparé)
- **AC** : Au moins 5 indicateurs ingérés

### BRVM-106 🟡 — Repository pattern prices/news/macro (1.5j) — dépend 004
- `app/repositories/prices.py` : `upsert_batch()`, `get_by_ticker()`, etc.
- Idempotent (utilise `UNIQUE` constraints)
- **AC** : Tests d'intégration insertion + idempotence

### BRVM-107 🟡 🔴 — Pipeline Prefect `daily_ingestion` (2j) — dépend 101→106
- Flow Prefect qui chaîne : scrape → validate → upsert → audit_log
- Retry 3x avec backoff exponentiel
- Schedule : tous les jours ouvrés 18h15 GMT
- **AC** : Exécution manuelle complète sans erreur sur 1 ticker

### BRVM-108 🟡 — Détection anomalies données (1j) — dépend 106
- Variation > 30% sans corp_action → flag + risk_event
- Volume = 0 sur 5j → alerte liquidité
- **AC** : Test injectant données aberrantes déclenche l'événement

### BRVM-109 🟡 🔴 — Backfill historique 10 ans (3j) — dépend 106
- Script `app/scrapers/backfill.py` séparé du daily scraping
- Stratégie multi-sources cascadée :
  1. BRVM archives historiques (CSV/HTML par année si dispo)
  2. Sika Finance archives (fallback)
  3. **Utilitaire CSV import** pour data déjà acquise via Refinitiv/Bloomberg ou sources tierces
- Mode `--from YYYY-MM-DD --to YYYY-MM-DD --ticker SNTS`
- Idempotent : ne ré-insère pas si déjà présent
- Rate limiting strict (1 req/2s) pour ne pas se faire bannir
- Rapport de complétude : % de jours ouvrés couverts par ticker
- **AC** : 10 ans (2015-2025) couverts sur ≥ 8 des 10 tickers prioritaires, complétude ≥ 90% jours ouvrés
- **Risque assumé** : si BRVM bloque, on documente et on fait import CSV manuel

---

## PHASE 2 — Feature Engineering

### BRVM-201 🟡 🔴 — Features techniques (2j) — dépend 106
- `compute_technical_features(prices_df) -> dict`
- RSI(14), MACD, ATR(14), Bollinger(20,2), MM(20/50/200), OBV, momentum(20)
- Tests : valeurs comparées à TA-Lib reference
- **AC** : Écart < 0.01% vs TA-Lib

### BRVM-202 🟡 — Volatilité GARCH(1,1) (1.5j) — dépend 201
- Via librairie `arch`
- Output : volatilité conditionnelle attendue
- **AC** : Modèle converge sur 10 tickers test

### BRVM-203 🟡 — Features fondamentales (1.5j) — dépend 004
- PER, P/B, ROE, dividend yield, debt/equity
- Forward-fill limité à 90j post-publication
- **AC** : Test calcul sur dataset connu

### BRVM-204 🟡 — Détection régime marché (1.5j) — dépend 201
- Règles simples v1 : volatilité 60j + tendance 200j
- Sortie : `BULL/BEAR/SIDEWAYS/HIGH_VOL/LOW_VOL`
- **AC** : Backtest manuel : 2020 = HIGH_VOL+BEAR cohérent

### BRVM-205 🟡 🔴 — `build_feature_matrix()` + persistence (1.5j) — dépend 201-204
- Aggregate tout dans table `features` avec `feature_hash`
- Test reproductibilité : mêmes inputs → même hash
- **AC** : Hash stable sur 10 runs consécutifs

### BRVM-206 🟡 🔴 — Tests anti-look-ahead (1j) — dépend 205
- Tests dédiés : aucune feature à `t` n'utilise `t+1`
- Simulation : tronquer dataset à `t`, recalculer, comparer
- **AC** : 100% des features passent le test

---

## PHASE 3 — Machine Learning v1

### BRVM-301 🟡 — Génération labels 5j/30j/90j (1.5j) — dépend 205
- 3 labels binaires par observation : direction(5j), direction(30j), direction(90j)
- Seuils nets de frais : +1% (5j), +2% (30j), +5% (90j)
- Embargo 5j pour walk-forward sur l'horizon le plus long
- **AC** : Distribution labels documentée pour chaque horizon

### BRVM-302 🟡 — Train XGBoost (3 horizons) (2.5j) — dépend 301
- 1 modèle par horizon (5j, 30j, 90j), même features
- Walk-forward CV avec purged k-fold
- Hyperparams tunés via Optuna (budget limité par horizon)
- **AC** : Hit rate OOS ≥ 55% sur horizon 30j ; ≥ 52% sur 5j ; ≥ 58% sur 90j

### BRVM-303 🟡 — Train LightGBM (3 horizons) (2j) — dépend 301
- Idem XGBoost, paramètres différents
- **AC** : Comparaison documentée vs XGBoost par horizon

### BRVM-304 🟡 — Stacking ensemble (3 horizons) (2.5j) — dépend 302,303
- 1 méta-modèle Logistic Regression par horizon
- Validation que stack > meilleur modèle L1 par horizon
- **AC** : Gain Brier score ≥ 5% vs meilleur L1, vérifié sur les 3 horizons

### BRVM-305 🟡 — Sélection features SHAP (1j) — dépend 302
- Top 30-50 features retenues
- Rapport SHAP summary + dependence plots
- **AC** : Features top 10 cohérentes avec intuition (momentum, vol)

### BRVM-306 🟡 🔴 — Versionning modèles (1j) — dépend 304
- Sauvegarde modèle + meta (date train, features, métriques) dans `models_data`
- Naming `stack_v{major}.{minor}.{patch}.joblib`
- **AC** : Chargement modèle reproductible

### BRVM-307 🟡 — Pipeline `daily_inference` (2j) — dépend 306
- Charge les 3 modèles versionnés (5j, 30j, 90j) les plus récents
- Lit features J, génère 3 predictions par ticker (1 par horizon)
- Insère dans table `predictions` (1 ligne par horizon)
- **AC** : 10 tickers × 3 horizons prédits en < 10s

---

## PHASE 4 — Backtesting

### BRVM-401 🟡 🔴 — Config frais & slippage BRVM (0.5j)
- YAML : courtage 0.6%, TOB 0.2%, slippage 0.5% min
- Paramétrable par ticker (illiquides = slippage majoré)
- **AC** : Documenté + appliqué dans tests

### BRVM-402 🟡 🔴 — Moteur backtest vectorbt (2j) — dépend 307,401
- Long-only v1 (pas de short sur BRVM)
- Prise en compte dividendes
- Logs trades détaillés
- **AC** : Backtest 3 ans sur top 10 tickers tourne en < 2 min

### BRVM-403 🟡 — Walk-forward 3 périodes (1.5j) — dépend 402
- Période 1 : 2018-2020, P2 : 2021-2022, P3 : 2023-2024
- Réentraînement entre périodes
- **AC** : Métriques stables (écart < 30%) entre périodes

### BRVM-404 🟡 — Métriques de performance (1j) — dépend 402
- Sharpe, Sortino, Calmar, Max DD, Profit Factor, Hit Rate
- Comparaison vs benchmark BRVM Composite
- **AC** : Toutes métriques calculées + persistées table `backtests`

### BRVM-405 🟡 — Rapport HTML backtest (1j) — dépend 404
- Quantstats ou tearsheet maison
- Equity curve, drawdown curve, distribution returns
- **AC** : Rapport généré automatiquement après chaque backtest

---

## PHASE 5 — Risk Engine + Signaux

### BRVM-501 🟡 🔴 — Position sizing Kelly + cap (1j)
- Kelly fractionnel (1/4 Kelly) + cap 2% par position
- Cap 30% par secteur
- **AC** : Tests : portefeuille respecte caps en toutes circonstances

### BRVM-502 🟡 — Stop-loss adaptatif ATR (0.5j) — dépend 201
- Stop = entry - 2 * ATR(14)
- Take-profit = entry + 3 * ATR(14)
- **AC** : Niveaux cohérents documentés

### BRVM-503 🟡 — Filtre liquidité (0.5j)
- Volume médian 20j > seuil (300k XOF/jour configurable)
- Tickers sous le seuil : signal forcé à HOLD
- **AC** : Liste tickers filtrés disponible

### BRVM-504 🟡 🔴 — Génération signal final (2j) — dépend 307,501-503
- Compose : prediction(30j) primaire + cohérence avec 5j/90j + risk + filtres → `signals`
- Boost confidence si les 3 horizons convergent (même direction)
- Réduit confidence si divergence (ex: BUY 5j mais SELL 90j)
- Génère `rationale` texte (template + top 3 SHAP features par horizon)
- **AC** : Chaque signal a action, confidence, stop, target, rationale ; cohérence cross-horizon documentée

### BRVM-505 🟡 — Disclaimer + validation finale (0.5j) — dépend 504
- Disclaimer perte capital injecté dans payload API
- Validation Pydantic : aucun signal sans tous les champs requis
- **AC** : Tests : signal sans stop → rejet

---

## PHASE 5b — Explanations Engine

### BRVM-551 🟡 🔴 — Détecteur de mouvements significatifs (1j) — dépend 201
- Service `detect_significant_moves(date) -> list[MovementEvent]`
- Seuils configurables : |return| > 3% OU > 2σ_30d OU volume > 3× médiane
- Retourne événements avec movement_type (BULLISH / BEARISH / VOLUME_SPIKE / COMBO)
- **AC** : Tests sur dataset historique connu : événements 2020-2024 marquants détectés

### BRVM-552 🟡 🔴 — Service d'attribution multi-sources (2j) — dépend 551,104
- `attribute_factors(movement_event) -> AttributionPayload`
- Recherche news J-7→J (filtrage par ticker name + sentiment + similarity)
- Recherche dividendes / corp actions dans fenêtre
- Calcul mouvement sectoriel médian + BRVMC du jour
- Recherche événements macro pertinents
- Retour structuré JSON pour LLM
- **AC** : Test : si event sans aucune source → confidence_level = UNKNOWN automatique

### BRVM-553 🟡 — Client LLM Groq + prompt structuré (1.5j) — dépend 552
- Client Groq API avec retry + timeout (5s max)
- Prompt template français interdisant toute info non listée
- Fallback Hugging Face Inference API si Groq down
- Cache Redis basé sur `llm_prompt_hash`
- **AC** : Test : prompt vide → réponse "aucun facteur identifié" ; pas de hallucination détectable sur 20 cas

### BRVM-554 🟡 🔴 — Pipeline Prefect `daily_explanations` (1j) — dépend 551-553
- Flow chaîné : detect → attribute → generate → store
- S'exécute après `daily_inference` à 19h15
- Génère explications pour tous tickers actifs avec mouvement significatif
- Insère dans `price_movement_explanations`
- **AC** : Run quotidien complet en < 5 min pour 15 tickers

### BRVM-555 🟡 — Endpoint API + intégration frontend (1j) — dépend 554
- GET `/explanations/{ticker}` : timeline 90 derniers jours
- GET `/explanations/{ticker}/{date}` : détail avec sources cliquables
- POST `/explanations/{id}/feedback` : marquage satisfaction utilisateur
- **AC** : Auth requise ; un utilisateur peut feedback ses propres consultations

### BRVM-556 🟡 — Backfill explanations historiques (0.5j) — dépend 554
- Script ré-exécutant le pipeline sur les 30 derniers jours après mise en prod
- Sert d'audit qualité initial
- **AC** : 30 jours backfilled, taux UNKNOWN < 40%

---

## PHASE 6 — API

### BRVM-601 🟡 🔴 — Auth JWT (1j) — dépend 006
- Login, refresh, logout
- Hashage bcrypt
- **AC** : Tests : token valide → 200, expiré → 401

### BRVM-602 🟡 — Endpoints `/signals` (1j) — dépend 504,601
- GET `/signals` (paginé, filtré par date/action)
- GET `/signals/{ticker}/latest`
- **AC** : Swagger documenté, tests d'intégration verts

### BRVM-603 🟡 — Endpoints `/companies`, `/market` (1j)
- Liste sociétés, détail société, état marché du jour
- **AC** : Pagination + tri fonctionnels

### BRVM-604 🟡 — Endpoints `/backtests` (0.5j) — dépend 404
- Liste backtests, détail (avec métriques + rapport HTML)
- **AC** : Lecture seule, sécurisée par auth admin

### BRVM-605 🟡 — Rate limiting Redis (0.5j) — dépend 601
- 10 req/s par user (configurable)
- Headers Retry-After
- **AC** : Test charge dépasse le seuil → 429

### BRVM-606 🟡 — Tests charge locust (0.5j) — dépend 602
- Scénario : 50 req/s pendant 5 min sur `/signals`
- **AC** : < 1% erreurs, p99 < 500ms

### BRVM-607 🟡 — Endpoints `/watchlists` (1j) — dépend 601
- CRUD watchlists + items (ajout/retrait ticker)
- Filtrage signaux par watchlist
- **AC** : Un user voit uniquement ses propres watchlists

### BRVM-608 🟡 — Endpoints `/portfolios` (1.5j) — dépend 601,504
- CRUD portefeuilles simulés
- Endpoint "open position from signal" → crée position liée à signal_id
- Endpoint "close position" → calcule P&L réalisé, applique frais BRVM
- Endpoint "summary" : valeur actuelle, P&L, vs benchmark
- **AC** : Cycle complet open→close fonctionnel, frais appliqués correctement

---

## PHASE 7 — Frontend

### BRVM-701 🟢 — Setup Next.js 14 + Tailwind (0.5j)
- App router, dark mode par défaut
- Police, palette de couleurs (dark mode finance — bleu/violet/vert/rouge sobres)
- **AC** : Page d'accueil affiche disclaimer

### BRVM-702 🟡 — Page Login (0.5j) — dépend 701,601
- Formulaire, gestion token, redirect dashboard
- **AC** : Login OK → cookie sécurisé + redirect

### BRVM-703 🟡 🔴 — Page Watchlist (1.5j) — dépend 702
- Liste top 10 tickers + dernier prix + signal du jour
- Tri par confidence, filtre par action
- **AC** : Refresh auto toutes les 5 min

### BRVM-704 🟡 — Page Détail société (2j) — dépend 703
- Graphique OHLC + MM + Bollinger (Recharts ou lightweight-charts)
- Carte signal avec **3 horizons côte à côte** (5j / 30j / 90j) : action, confidence, stop, target
- Rationale détaillé du signal 30j (primaire)
- Historique signaux 6 mois
- **AC** : Toutes les infos en 1 scroll, lisible

### BRVM-705 🟡 — Page Backtests (1j) — dépend 604
- Liste + détail avec rapport HTML embarqué
- **AC** : Téléchargement CSV trades

### BRVM-706 🟡 — Page Watchlist + Portefeuilles (1.5j) — dépend 607,608
- Gestion watchlists (création, ajout/retrait tickers)
- Vue portefeuille : positions ouvertes, P&L, vs benchmark BRVMC
- Bouton "ouvrir position depuis signal" (paper trading)
- **AC** : Cycle complet utilisateur testable

### BRVM-707 🟡 — Tests Cypress 3 journeys (1j) — dépend 706
- Login → Watchlist → Détail SNTS → Ouvrir position → Logout
- **AC** : Tests passent en CI

### BRVM-708 🟡 — Lighthouse + accessibility (0.5j) — dépend 707
- Score ≥ 85 dans toutes les catégories
- **AC** : Rapport Lighthouse archivé

---

## PHASE 8 — Monitoring

### BRVM-801 🟡 — Health checks complets (0.5j) — dépend 006
- `/health` détaillé : db, redis, last_ingestion, last_signal
- **AC** : Tous statuts visibles

### BRVM-802 🟡 — Exposition métriques Prometheus (0.5j)
- prometheus-fastapi-instrumentator
- Métriques custom : signals_generated_total, prediction_latency
- **AC** : `curl /metrics` retourne format Prometheus

### BRVM-803 🟡 — Détection drift features (1j) — dépend 205
- KS test sur top 10 features (production vs train)
- Insert dans `model_metrics` quotidiennement
- **AC** : Drift artificiel détecté en < 24h

### BRVM-804 🟡 — Détection perf dégradée (0.5j) — dépend 404
- Hit rate rolling 30j calculé chaque semaine
- Si < seuil → risk_event + email
- **AC** : Simulation : hit rate à 40% → alerte

### BRVM-805 🟡 — Dashboard Grafana (0.5j) — dépend 802
- 3 panels : ingestion, modèle, API
- **AC** : Importable depuis JSON exporté

### BRVM-806 🟡 — Runbooks alertes (0.5j) — dépend 803,804
- Markdown : pour chaque type d'alerte, action à mener
- **AC** : Au moins 5 alertes documentées

---

## Récap

| Phase | Tickets | Effort total (j) |
|-------|---------|------------------|
| 0 — Fondation | 6 | 5.5 |
| 1 — Ingestion | 9 | 15.5 |
| 2 — Feature Engineering | 6 | 8.5 |
| 3 — ML v1 (3 horizons) | 7 | 13 |
| 4 — Backtesting | 5 | 6 |
| 5 — Risk + Signaux | 5 | 4.5 |
| 5b — Explanations Engine | 6 | 7 |
| 6 — API | 8 | 7 |
| 7 — Frontend | 8 | 8.5 |
| 8 — Monitoring | 6 | 3.5 |
| **TOTAL** | **66** | **79 jours-homme** |

Pour 1 ingénieur full-time : **~16 semaines (~4 mois)**.
Pour 2 ingénieurs avec parallélisation : ~10-11 semaines.

> **Note projet personnel** : si tu codes seul à temps partiel (soir + week-end),
> compte plutôt **6-9 mois** pour le MVP complet. La phase 0-2 (fondation +
> ingestion + features) reste prioritaire et donne déjà une base utile à elle
> seule en ~6 semaines de soir.
