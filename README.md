# SIA BRVM Platform

> Plateforme personnelle d'aide à la décision d'investissement sur la BRVM
> (Bourse Régionale des Valeurs Mobilières — UEMOA).

[![CI Backend](https://img.shields.io/badge/CI-passing-brightgreen)](.github/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

---

## ⚠️ Disclaimer

Cette plateforme fournit des **aides à la décision**, pas des conseils en
investissement personnalisés. L'investissement sur la BRVM comporte un **risque
de perte en capital**, y compris partielle ou totale. Les performances passées
ne préjugent pas des performances futures.

---

## 🎯 Objectif

Générer quotidiennement, pour les principales valeurs cotées à la BRVM :

- des **signaux** BUY / HOLD / SELL avec niveau de confiance et stop/take-profit
- des **prédictions** à 5j, 30j et 90j (probabilité de hausse + rendement attendu)
- des **explications post-mortem** des mouvements de prix significatifs
- un **backtest** validé walk-forward avec frais BRVM réels
- un **dashboard** Next.js pour suivre watchlists et portefeuilles simulés

## 🏗️ Stack

| Domaine | Tech |
|---------|------|
| Backend | FastAPI, SQLAlchemy 2 async, Pydantic v2 |
| DB | PostgreSQL 15 + TimescaleDB |
| Cache | Redis 7 |
| Orchestration | Prefect 3 |
| ML | XGBoost, LightGBM, scikit-learn, SHAP, statsmodels, arch |
| Scraping | Playwright, BeautifulSoup |
| LLM | Groq (llama-3.3-70b-versatile) |
| Frontend | Next.js 14, Tailwind, TypeScript |
| Infra | Docker, docker-compose, GitHub Actions |
| Observabilité | Prometheus, Grafana, structlog |

## 📁 Structure

```
brvm-platform/
├── app/
│   ├── api/v1/endpoints/    # endpoints FastAPI
│   ├── core/                # config, db, redis, logging, security
│   ├── models/              # SQLAlchemy ORM
│   ├── schemas/             # Pydantic
│   ├── services/            # logique métier
│   │   └── explanations/    # module Explanations Engine
│   ├── repositories/        # accès DB
│   ├── ml/{features,models,inference}/
│   ├── backtesting/
│   ├── risk/
│   ├── monitoring/
│   ├── scrapers/            # Playwright
│   ├── jobs/                # flows Prefect
│   └── main.py
├── frontend/                # Next.js dashboard
├── db/
│   ├── schema.sql           # source de vérité initiale
│   └── alembic/             # migrations versionnées
├── deploy/                  # Dockerfiles + prometheus.yml
├── docs/                    # ARCHITECTURE, ROADMAP, BACKLOG
├── tests/{unit,integration}/
├── .github/workflows/       # CI
├── docker-compose.yml
├── pyproject.toml
└── .env.example
```

## 🚀 Quickstart

### Prérequis

- Docker Desktop (avec WSL2 si Windows)
- Python 3.11+
- Node 20+ (uniquement pour dev frontend hors Docker)
- Make (optionnel)

### 1. Configuration

```bash
git clone <repo> brvm-platform
cd brvm-platform
cp .env.example .env

# Générer des mots de passe forts
python -c "import secrets; print('JWT_SECRET_KEY=' + secrets.token_hex(32))"
python -c "import secrets; print('POSTGRES_PASSWORD=' + secrets.token_urlsafe(24))"
python -c "import secrets; print('REDIS_PASSWORD=' + secrets.token_urlsafe(24))"

# Coller ces valeurs dans .env
```

### 2. Démarrer le stack Docker

```bash
# Profile par défaut : postgres, redis, api, worker, frontend, prefect
docker compose up -d

# Avec observabilité (Prometheus + Grafana)
docker compose --profile observability up -d

# Avec Adminer (UI DB en dev)
docker compose --profile dev up -d
```

Une fois démarré :

| Service | URL | Notes |
|---------|-----|-------|
| API | http://localhost:8000 | Swagger : `/docs` |
| Frontend | http://localhost:3000 | |
| Prefect | http://localhost:4200 | UI orchestration |
| Adminer | http://localhost:8080 | profile `dev` |
| Grafana | http://localhost:3001 | profile `observability` |
| Prometheus | http://localhost:9090 | profile `observability` |

### 3. Migrations DB

Le `schema.sql` est appliqué automatiquement par Postgres au premier démarrage.
Pour les migrations futures :

```bash
# Marquer la baseline (1ʳᵉ fois uniquement)
docker compose exec api alembic stamp head

# Créer une nouvelle migration
docker compose exec api alembic revision -m "add new column" --autogenerate

# Appliquer
docker compose exec api alembic upgrade head
```

### 4. Développement Python (hors Docker)

```bash
python -m venv .venv
source .venv/bin/activate          # macOS/Linux
# .venv\Scripts\activate           # Windows PowerShell

pip install -e ".[dev]"
pre-commit install
pre-commit install --hook-type commit-msg

# Lancer l'API en local (PG + Redis doivent tourner via Docker)
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### 5. Tests

```bash
# Tests unitaires (rapides, pas de services externes)
pytest tests/unit -m unit

# Tests intégration (nécessitent PG + Redis up)
docker compose up -d postgres redis
pytest tests/integration -m integration

# Couverture
pytest --cov=app --cov-report=html
open htmlcov/index.html
```

### 6. Vérifier que tout fonctionne

```bash
# Health check
curl http://localhost:8000/api/v1/health

# Readiness (DB + Redis)
curl http://localhost:8000/api/v1/health/ready

# Swagger UI
open http://localhost:8000/docs
```

## 📚 Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — architecture détaillée + décisions techniques
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — phases du MVP avec critères de validation
- [`docs/BACKLOG.md`](docs/BACKLOG.md) — tickets atomiques par phase

## 🛠️ Conventions de développement

- **Branches** : `main` (prod) ← `develop` ← `feat/BRVM-NNN-slug`
- **Commits** : [Conventional Commits](https://www.conventionalcommits.org)
  (`feat:`, `fix:`, `chore:`, `docs:`, `refactor:`, `test:`)
- **PR** : minimum 1 review, CI verte, couverture ≥ seuil de la phase
- **Code style** : Black + Ruff + Mypy (vérifié par pre-commit + CI)

## 📊 État d'avancement

| Phase | Statut |
|-------|--------|
| 0 — Fondation | 🟢 En cours / fait |
| 1 — Ingestion (scrapers + backfill 10 ans) | ⚪ À faire |
| 2 — Feature engineering | ⚪ À faire |
| 3 — ML (5j/30j/90j) | ⚪ À faire |
| 4 — Backtesting | ⚪ À faire |
| 5 — Risk + Signaux | ⚪ À faire |
| 5b — Explanations Engine | ⚪ À faire |
| 6 — API complète | ⚪ À faire |
| 7 — Frontend dashboard | ⚪ À faire |
| 8 — Monitoring | ⚪ À faire |

## 📝 Licence

Projet personnel — usage privé.
