# SIA BRVM Solution — Architecture Globale

> **Version** : 0.1 (fondation)
> **Statut** : à valider avant implémentation
> **Auteur** : Dave (projet personnel SIA BRVM)

---

## 1. Vue d'ensemble

Plateforme d'aide à la décision d'investissement sur la BRVM, structurée en
**5 couches** indépendantes et **2 plans transverses** (sécurité, observabilité).

```mermaid
flowchart TB
    subgraph "Couche 1 — Ingestion"
        S1[Playwright Scrapers<br/>BRVM, Sika, CREPMF]
        S2[News Scrapers<br/>Financial Afrik]
        S3[Macro Scrapers<br/>BCEAO]
        PREFECT[Prefect Orchestrator<br/>Jobs quotidiens 18h GMT]
    end

    subgraph "Couche 2 — Stockage"
        PG[(PostgreSQL<br/>+ TimescaleDB ext.)]
        REDIS[(Redis<br/>cache + pub/sub)]
        S3STORE[(Object Storage<br/>rapports PDF, modèles ML)]
    end

    subgraph "Couche 3 — Intelligence"
        FE[Feature Engineering<br/>technique + fondamental + régimes]
        ML1[Niveau 1<br/>XGBoost / LightGBM]
        ML2[Niveau 2<br/>ARIMA / GARCH]
        ML3[Niveau 3<br/>LSTM optionnel]
        STACK[Stacking Ensemble<br/>3 horizons : 5j / 30j / 90j]
        NLP[NLP rapports + news<br/>sentence-transformers]
        MGMT[Management Score]
        RISK[Risk Engine<br/>position sizing, stops]
        BT[Backtest Engine<br/>vectorbt + walk-forward]
        EXP[Explanations Engine<br/>détection + attribution + LLM]
    end

    subgraph "Couche 4 — API"
        API[FastAPI<br/>REST + JWT]
        DOCS[Swagger / OpenAPI]
    end

    subgraph "Couche 5 — Présentation"
        FRONT[Next.js Dashboard<br/>Tailwind + Recharts]
    end

    subgraph "Transverse"
        OBS[Prometheus + Grafana<br/>logs JSON + alertes]
        SEC[JWT + rate limit<br/>audit trail]
    end

    PREFECT --> S1 & S2 & S3
    S1 & S2 & S3 --> PG
    S2 --> NLP
    NLP --> PG
    PG <--> FE
    FE --> ML1 & ML2 & ML3
    ML1 & ML2 & ML3 --> STACK
    STACK --> RISK
    PG --> MGMT --> STACK
    STACK --> PG
    RISK --> PG
    PG <--> BT
    PG --> EXP
    NLP --> EXP
    EXP --> PG
    PG <--> API
    REDIS <--> API
    API --> FRONT
    API --> OBS
    PREFECT --> OBS
```

---

## 2. Flux de données (cycle quotidien)

```
18h00 GMT  →  Clôture BRVM
18h15      →  Prefect déclenche pipeline `daily_ingestion`
              1. Scrape prix de clôture BRVM
              2. Scrape nouvelles publications financières
              3. Scrape news (Sika, Financial Afrik)
              4. Valide données (schémas Pydantic + règles métier)
              5. Insère en PG avec audit_log
18h45      →  Pipeline `feature_engineering`
              - Recalcule features J pour chaque ticker actif
              - Stocke matrice de features (table dédiée)
19h00      →  Pipeline `inference`
              - Charge derniers modèles versionnés (5j / 30j / 90j)
              - Génère signaux + probas + confidence par horizon
              - Risk engine calcule stops + position sizing
              - Écrit dans table `signals`
19h15      →  Pipeline `daily_explanations` (NOUVEAU)
              - Détecte mouvements significatifs (|ret| > 3% ou > 2σ)
              - Attribution multi-sources :
                * news pertinentes J-7→J
                * dividendes / corp actions
                * mouvement sectoriel + marché
                * contexte macro
              - Appel LLM (Groq llama-3.3-70b) avec preuves structurées
              - Stocke dans `price_movement_explanations`
19h30      →  Pipeline `monitoring`
              - Calcule data drift (KS test sur features)
              - Vérifie performance rolling (hit rate 30j)
              - Émet alertes si seuils franchis
19h45      →  Dashboard rafraîchi, notifications utilisateur
```

---

## 3. Décisions techniques clés

### 3.1 Pourquoi PostgreSQL + extension TimescaleDB

PostgreSQL est imposé par le brief. **Recommandation** : activer l'extension
**TimescaleDB** sur les tables `prices`, `predictions`, `signals` (hypertables).
Avantages BRVM :
- compression native des séries OHLCV (gain 90%+ sur volumes historiques)
- requêtes `time_bucket()` natives pour resampling
- continuous aggregates pour rolling features
- 100% compatible SQL standard, rollback trivial

**Si tu refuses TimescaleDB**, on reste sur PG vanilla avec partitionnement par
année sur `prices` (à partir de 5 ans d'historique).

### 3.2 Pourquoi Prefect (vs Airflow / Celery)

- **DAGs Python natifs** (pas de YAML), versionnables comme du code
- **Retries / cache** natifs, idéal pour scrapers fragiles BRVM
- **UI moderne**, déploiement Docker simple
- **Observabilité** : chaque tâche émet logs structurés vers Prometheus

Airflow = trop lourd pour ce volume. Celery = pas d'orchestration de DAG.

### 3.3 Stack ML — empilage 3 niveaux

| Niveau | Modèles | Rôle | Justification |
|--------|---------|------|---------------|
| 1 | XGBoost, LightGBM | Direction + proba 30j | Tabular, robuste, explicable (SHAP) |
| 2 | ARIMA, GARCH(1,1) | Volatilité, rendement attendu | Statistique éprouvée, peu de data nécessaire |
| 3 | LSTM | Capture séquences longues | **Conditionnel** : ≥ 5 ans de data dense |
| Stack | Logistic Regression / Ridge | Combinateur final | Simple, explicable, anti-overfitting |

⚠️ **Anti-overfitting impératif** sur BRVM (peu de tickers liquides) :
- walk-forward avec embargo de 5 jours entre train/test
- purged k-fold (López de Prado)
- max 50 features après sélection (mutual_info + lasso)
- validation finale sur 1 an out-of-sample jamais touché

### 3.4 Gestion réalisme BRVM

| Contrainte | Mitigation |
|------------|------------|
| Faible liquidité | Filtre volume médian 20j > seuil (configurable par secteur) |
| Spreads larges | Slippage = max(0.5%, spread_estimé) dans backtest |
| Frais | Courtage 0.6% + TOB 0.2% + dépositaire — paramétrés en config |
| Données manquantes | Forward-fill **limité à 3 jours** + flag `is_imputed` + log |
| Dividendes irréguliers | Source de vérité : annonces CREPMF + recoupement |
| Risque pays UEMOA | Score régional intégré comme feature macro |

### 3.5 Module Explanations Engine — explication post-mortem des mouvements

**Objectif** : pour chaque mouvement significatif, produire une explication en
français basée uniquement sur les données factuelles disponibles.

**Détection (seuils ET conditions) :**
- `|return_daily| > 3%` OU `|return_daily| > 2 × σ_30d`
- OU `volume_daily > 3 × volume_median_30d` (anomalie sans mouvement de prix)

**Sources d'attribution (par ordre de priorité) :**

| Source | Fenêtre | Poids indicatif |
|--------|---------|-----------------|
| News spécifiques au ticker | J-3 à J | 35% |
| Annonces dividendes / corp actions | J-7 à J | 25% |
| Publication résultats récents | J-14 à J | 20% |
| Mouvement sectoriel (médiane secteur) | J | 10% |
| Mouvement marché global (BRVMC) | J | 5% |
| Événements macro UEMOA/BCEAO | J-7 à J | 5% |

**Génération LLM :**
- Provider : Groq API (llama-3.3-70b-versatile)
- Fallback : Hugging Face Inference API (mistralai/Mixtral-8x7B-Instruct)
- Prompt structuré contenant **uniquement les preuves trouvées**
- Output : 3-5 phrases en français, ton analyste financier sobre

**Garde-fous anti-hallucination (critique) :**
- Si aucune source n'est trouvée → `confidence_level = UNKNOWN`, texte explicite
  "Aucun facteur explicatif clair identifié — possible flux technique ou
  liquidité ponctuelle"
- Le prompt LLM **interdit** explicitement toute information non listée dans
  les preuves
- Stockage `llm_prompt_hash` → cache déterministe + reproductibilité
- Validation : audit aléatoire de 10% des explications par l'utilisateur (champ
  `is_user_validated` + `user_feedback`)

**Affichage frontend :**
- Sur la page Détail société : timeline des mouvements significatifs avec
  explication cliquable
- Badge de confiance (vert HIGH / orange MEDIUM / rouge LOW / gris UNKNOWN)
- Liens directs vers les news sources citées
- Possibilité de marquer "explication satisfaisante / insuffisante" (feedback)

### 3.6 Sécurité & audit

- **JWT** avec refresh tokens, rotation des clés
- **Rate limiting** par utilisateur (Redis)
- **Audit trail complet** : table `audit_logs` reçoit chaque signal généré
  (model_version, feature_hash, input_snapshot)
- **Reproductibilité** : chaque prédiction est ré-exécutable à partir du
  feature_hash + model_version stockés
- **Disclaimer perte en capital** affiché en permanence sur le dashboard

---

## 4. Stratégie de tests

| Niveau | Outil | Couverture cible |
|--------|-------|------------------|
| Unitaire | pytest + hypothesis | ≥ 80% sur `core/`, `ml/`, `risk/` |
| Intégration | pytest + testcontainers (PG/Redis) | flux ingestion → signal complet |
| Anti look-ahead | tests dédiés | aucune feature ne doit dépendre de t+1 |
| Backtest validation | walk-forward sur 3 périodes | métriques stables d'une période à l'autre |
| Charge | locust | API tient 50 req/s sur endpoint /signals |

---

## 5. Points de scalabilité futurs (hors MVP)

1. Passage à TimescaleDB Cloud / Postgres managé
2. Workers ML séparés (GPU pour LSTM si activé)
3. Streaming temps réel via Kafka (si BRVM passe en intraday)
4. Multi-utilisateurs (V2, si ouverture à d'autres investisseurs)
5. Module portfolio optimization (Markowitz / Black-Litterman)

---

## 6. Disclaimers obligatoires (à coder dans le frontend)

> Les signaux générés par cette plateforme sont des **aides à la décision**.
> Ils ne constituent en aucun cas un conseil en investissement personnalisé.
> L'investissement sur la BRVM comporte un **risque de perte en capital**,
> y compris partielle ou totale. Les performances passées ne préjugent pas
> des performances futures.
