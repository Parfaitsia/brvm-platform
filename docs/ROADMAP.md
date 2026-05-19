# SIA BRVM Solution — Roadmap MVP

> **Cible** : MVP production-ready en **11 semaines**
> **Méthode** : phases bloquantes, chaque phase doit passer ses critères avant la suivante
> **Définition MVP** : signaux quotidiens BUY/HOLD/SELL sur les 10-15 tickers les plus liquides du BRVM, avec backtest validé et dashboard fonctionnel.

---

## Vue d'ensemble

| Phase | Durée | Nom | Livrable principal |
|-------|-------|-----|-------------------|
| 0 | 1 sem | Fondation | Docker stack + DB + repo + CI |
| 1 | 2 sem | Ingestion | Pipeline scraping quotidien fiable + backfill 10 ans |
| 2 | 1 sem | Feature Engineering | Matrice features versionnée |
| 3 | 2 sem | ML v1 | XGBoost + LightGBM + stacking (5j/30j/90j) |
| 4 | 1 sem | Backtesting | Walk-forward + métriques validées |
| 5 | 1 sem | Risk + Signaux | Position sizing + signaux finaux |
| 5b | 1 sem | **Explanations Engine** | Explication post-mortem mouvements (LLM) |
| 6 | 1 sem | API | FastAPI sécurisé documenté |
| 7 | 2 sem | Frontend | Dashboard Next.js complet |
| 8 | 0.5 sem | Monitoring | Prometheus + alertes drift |

**Total : 12.5 semaines (≈ 3 mois) à temps plein**
**Projet personnel à temps partiel : 6-9 mois réalistes**

Hors MVP (V2) : LSTM, management score NLP avancé, modules portfolio
optimization, multi-tenant.

---

## Phase 0 — Fondation (Semaine 1)

### Objectifs
Mettre en place toute l'infrastructure pour que l'équipe puisse coder en
parallèle dès la semaine 2.

### Livrables
- Repo Git initialisé avec structure dossiers complète
- Pre-commit hooks (ruff, mypy, black)
- `docker compose up` lance tout le stack (PG, Redis, API, frontend, Prefect)
- Migrations Alembic initiales fonctionnelles
- CI GitHub Actions : lint + tests sur chaque PR
- README + ARCHITECTURE.md à jour
- Branche `main` protégée

### Critères de validation
- [ ] `docker compose up` démarre sans erreur
- [ ] Connexion PG depuis API OK
- [ ] CI passe au vert sur un commit hello-world
- [ ] Tous les tests d'intégration de base passent

---

## Phase 1 — Ingestion (Semaines 2-3)

### Objectifs
Avoir un pipeline quotidien automatisé qui ingère prix, dividendes, et news.

### Livrables
- Scrapers Playwright : BRVM (prix), Sika Finance (fallback), Financial Afrik (news)
- Validation Pydantic stricte de chaque payload
- Pipeline Prefect `daily_ingestion` planifié à 18h15 GMT
- Gestion retries + rotation user-agent + backoff exponentiel
- Logs JSON structurés vers Loki/stdout
- Tests unitaires sur parsing HTML + tests intégration avec fixtures HTML réelles

### Critères de validation
- [ ] 10 jours consécutifs d'ingestion sans erreur
- [ ] Couverture tests ≥ 80% sur module `scrapers/`
- [ ] Detection automatique des données aberrantes (variation > 30% sans corp action)
- [ ] Table `audit_logs` reçoit chaque ingestion

---

## Phase 2 — Feature Engineering (Semaine 4)

### Objectifs
Calculer reproductiblement toutes les features à partir des données brutes.

### Livrables
- Module `app/ml/features/` avec :
  - Features techniques (RSI, MACD, ATR, Bollinger, OBV, momentum)
  - Volatilité historique + GARCH(1,1)
  - Ratios fondamentaux (PER, P/B, ROE, dividend yield)
  - Régimes de marché (HMM ou règles simples sur volatilité)
- Snapshot quotidien dans table `features` avec `feature_hash` reproductible
- **Garde-fou anti look-ahead** : tests dédiés vérifiant qu'aucune feature à `t`
  n'utilise de donnée `>= t+1`

### Critères de validation
- [ ] Calcul reproductible : même `feature_hash` pour mêmes inputs
- [ ] Test anti look-ahead passe (pytest)
- [ ] Matrice générée pour 10 tickers x 2 ans en < 30 secondes
- [ ] Documentation de chaque feature (formule + range attendu)

---

## Phase 3 — ML v1 (Semaines 5-6)

### Objectifs
Premier modèle de prédiction directionnel à 30 jours, entraîné et explicable.

### Livrables
- Pipeline d'entraînement avec walk-forward validation + embargo 5j
- XGBoost + LightGBM entraînés sur features Phase 2
- Stacking ensemble (Logistic Regression comme méta-modèle)
- Sélection de features (mutual_info + lasso, max 50 features)
- Explicabilité SHAP par prédiction
- Modèles versionnés et stockés (volume Docker `models_data`)

### Critères de validation
- [ ] Hit rate out-of-sample ≥ 55% sur 1 an jamais touché
- [ ] Brier score < 0.25
- [ ] Pas d'overfitting détectable (gap train/test < 10 pts)
- [ ] Top features SHAP cohérentes avec intuition métier

---

## Phase 4 — Backtesting (Semaine 7)

### Objectifs
Valider la rentabilité simulée du modèle avec frais et slippage BRVM réels.

### Livrables
- Moteur de backtest avec vectorbt
- Configuration BRVM-réaliste : courtage 0.6%, TOB 0.2%, slippage min 0.5%
- Walk-forward sur 3 périodes minimum
- Comparaison vs benchmark BRVM Composite
- Rapports : Sharpe, Sortino, Calmar, Max DD, Profit Factor, Hit Rate

### Critères de validation
- [ ] Sharpe ratio ≥ 1.5 sur l'ensemble walk-forward
- [ ] Max drawdown ≤ 20%
- [ ] Hit rate ≥ 60% sur 30j
- [ ] Pas de look-ahead détecté (validation par audit indépendant du code)
- [ ] Backtest sur période de crise (ex: 2020) → drawdown documenté

---

## Phase 5 — Risk Engine + Signaux (Semaine 8)

### Objectifs
Transformer les prédictions probabilistes en signaux actionnables.

### Livrables
- Module `app/risk/` avec :
  - Position sizing (Kelly fractionnel + cap 2% par position)
  - Stop-loss adaptatif (basé ATR)
  - Take-profit basé sur expected_return + volatilité
  - Filtre liquidité (volume médian 20j > seuil)
  - Filtre diversification sectorielle (max 30% par secteur)
- Pipeline quotidien `generate_signals` produit table `signals`
- Génération automatique du `rationale` texte (template + features SHAP)

### Critères de validation
- [ ] Aucun signal sans `confidence_score` ni `stop_loss`
- [ ] Position size respecte règle 2% systématiquement
- [ ] Disclaimer perte capital présent dans chaque sortie API

---

## Phase 5b — Explanations Engine (Semaine 8.5-9)

### Objectifs
Pour chaque mouvement de prix significatif, générer une explication factuelle
en français basée sur les données disponibles, **sans hallucination**.

### Livrables
- Détecteur de mouvements significatifs (|ret| > 3% ou > 2σ ou volume × 3)
- Service d'attribution multi-sources (news, dividendes, sectoriel, macro)
- Client LLM Groq avec prompt anti-hallucination strict
- Pipeline Prefect `daily_explanations` à 19h15
- Endpoints API + intégration frontend (timeline + sources cliquables)
- Backfill 30 jours pour démarrer avec contenu

### Critères de validation
- [ ] Aucune explication ne contient d'information non présente dans les preuves fournies
- [ ] Si pas de source → `UNKNOWN` + message explicite, jamais d'invention
- [ ] Sources cliquables (news, dividendes) depuis chaque explication
- [ ] Latence < 5s par explication (Groq + cache Redis)
- [ ] Sur 30 jours backfilled, taux UNKNOWN < 40% (sinon il manque des sources)

---

## Phase 6 — API (Semaine 10)

### Objectifs
Exposer signaux et données aux clients (frontend, futurs intégrations).

### Livrables
- Endpoints REST (cf. ARCHITECTURE.md) avec auth JWT
- Documentation Swagger auto-générée
- Rate limiting Redis (10 req/s par utilisateur)
- Tests d'intégration end-to-end
- Pagination + filtrage + tri sur endpoints de liste

### Critères de validation
- [ ] 100% des endpoints documentés dans Swagger
- [ ] Auth JWT fonctionne (login, refresh, revocation)
- [ ] Tenue de charge : 50 req/s sur `/signals` sans erreur (locust)
- [ ] Validation Pydantic sur tous les inputs

---

## Phase 7 — Frontend (Semaines 11-12)

### Objectifs
Dashboard personnel utilisable en 5 minutes pour prendre une décision d'investissement éclairée.

### Livrables
- Pages : Watchlist, Détail société, Signaux du jour, Historique backtests
- Graphiques OHLC + indicateurs (Recharts ou TradingView lightweight)
- Affichage explicite : action, confidence, risk score, stop, target
- Affichage disclaimer perte capital sur chaque page
- Dark mode + responsive
- Auth flow complet (login, logout, session)

### Critères de validation
- [ ] Utilisateur peut consulter le top 3 BUY du jour en < 2 clics
- [ ] Lighthouse score ≥ 85
- [ ] Tests Cypress sur 3 user journeys principaux
- [ ] Documentation utilisateur (manuel de 5 pages)

---

## Phase 8 — Monitoring (Semaine 12.5)

### Objectifs
Détecter automatiquement quand le modèle dérive ou les données pourrissent.

### Livrables
- Endpoints `/health` et `/metrics` Prometheus
- Dashboard Grafana : ingestion, performance modèle, latence API
- Détection drift (KS test sur top 10 features)
- Détection performance dégradée (hit rate rolling 30j < seuil)
- Alertes (email/webhook) sur seuils franchis

### Critères de validation
- [ ] Simulation d'un drift artificiel → alerte déclenchée < 24h
- [ ] Tous les composants ont health check fonctionnel
- [ ] Runbook documenté pour chaque alerte type

---

## Définition of Done globale (MVP)

Le MVP est considéré livré quand :

1. ✅ Pipeline quotidien tourne automatiquement 10 jours d'affilée sans intervention
2. ✅ Backtest sur 3 ans walk-forward montre Sharpe ≥ 1.5, MaxDD ≤ 20%, HR ≥ 60%
3. ✅ Dashboard utilisable sans formation > 30 min
4. ✅ **Explications post-mortem disponibles pour tous mouvements significatifs des 90 derniers jours, avec sources cliquables et taux UNKNOWN < 40%**
5. ✅ Tous les modules ont ≥ 70% de couverture de tests
6. ✅ Documentation complète (README, ARCHITECTURE, API docs, runbooks)
7. ✅ Audit de sécurité de base passé (OWASP top 10 vérifié)
8. ✅ Disclaimer perte capital affiché partout
9. ✅ Plan de rollback documenté

---

## Risques identifiés & mitigations

| Risque | Probabilité | Impact | Mitigation |
|--------|-------------|--------|------------|
| Scrapers BRVM instables | Élevée | Élevé | Multi-sources (Sika fallback) + monitoring + alerte |
| Pas assez de data historique | Moyenne | Élevé | Commencer par 10 tickers les plus liquides uniquement |
| Overfitting modèles | Élevée | Élevé | Walk-forward strict + max 50 features + validation 1 an OOS |
| Faible liquidité fausse les backtests | Moyenne | Élevé | Slippage conservateur + filtre volume |
| Réglementation BCEAO/UEMOA | Faible | Critique | Disclaimer + validation juridique avant production externe |
