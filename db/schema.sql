-- =============================================================================
-- SIA BRVM Solution — Schéma PostgreSQL complet
-- Version : 0.1
-- Cible   : PostgreSQL 15+ (TimescaleDB 2.x optionnel)
-- =============================================================================

-- Extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
-- CREATE EXTENSION IF NOT EXISTS "timescaledb";  -- décommenter si activé

-- =============================================================================
-- TYPES ENUM
-- =============================================================================
CREATE TYPE signal_action AS ENUM ('BUY', 'HOLD', 'SELL');
CREATE TYPE market_regime AS ENUM ('BULL', 'BEAR', 'SIDEWAYS', 'HIGH_VOL', 'LOW_VOL');
CREATE TYPE data_source AS ENUM ('BRVM', 'SIKA', 'CREPMF', 'BCEAO', 'FINANCIAL_AFRIK', 'MANUAL');
CREATE TYPE corporate_action_type AS ENUM ('SPLIT', 'REVERSE_SPLIT', 'RIGHTS_ISSUE', 'BONUS', 'SPIN_OFF', 'MERGER');
CREATE TYPE risk_event_severity AS ENUM ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL');

-- =============================================================================
-- 1. COMPANIES — référentiel des sociétés cotées
-- =============================================================================
CREATE TABLE companies (
    id              SERIAL PRIMARY KEY,
    ticker          VARCHAR(10) NOT NULL UNIQUE,
    isin            VARCHAR(12) UNIQUE,
    name            VARCHAR(255) NOT NULL,
    sector          VARCHAR(100),
    sub_sector      VARCHAR(100),
    country         CHAR(3) NOT NULL,                  -- ISO 3166-1 alpha-3
    currency        CHAR(3) NOT NULL DEFAULT 'XOF',
    listing_date    DATE,
    delisting_date  DATE,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    shares_outstanding BIGINT,
    market_cap_xof  BIGINT,
    description     TEXT,
    website         VARCHAR(255),
    metadata        JSONB DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_company_dates CHECK (delisting_date IS NULL OR delisting_date >= listing_date)
);

CREATE INDEX idx_companies_ticker ON companies(ticker);
CREATE INDEX idx_companies_sector ON companies(sector) WHERE is_active = TRUE;
CREATE INDEX idx_companies_active ON companies(is_active);

-- =============================================================================
-- 2. PRICES — données OHLCV journalières
-- =============================================================================
CREATE TABLE prices (
    id              BIGSERIAL PRIMARY KEY,
    company_id      INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    trade_date      DATE NOT NULL,
    open_price      NUMERIC(14,4),
    high_price      NUMERIC(14,4),
    low_price       NUMERIC(14,4),
    close_price     NUMERIC(14,4) NOT NULL,
    previous_close  NUMERIC(14,4),
    volume          BIGINT NOT NULL DEFAULT 0,
    value_xof       NUMERIC(20,2),                     -- valeur échangée
    num_trades      INTEGER,
    vwap            NUMERIC(14,4),
    is_adjusted     BOOLEAN NOT NULL DEFAULT FALSE,    -- ajusté splits/divs
    is_imputed      BOOLEAN NOT NULL DEFAULT FALSE,    -- valeur forward-fill
    source          data_source NOT NULL,
    raw_payload     JSONB,                              -- trace brute scraping
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_prices_company_date UNIQUE (company_id, trade_date),
    CONSTRAINT chk_prices_positive CHECK (close_price > 0 AND volume >= 0),
    CONSTRAINT chk_prices_ohlc CHECK (
        (high_price IS NULL OR high_price >= close_price) AND
        (low_price IS NULL OR low_price <= close_price) AND
        (high_price IS NULL OR low_price IS NULL OR high_price >= low_price)
    )
);

CREATE INDEX idx_prices_company_date ON prices(company_id, trade_date DESC);
CREATE INDEX idx_prices_date ON prices(trade_date DESC);
CREATE INDEX idx_prices_imputed ON prices(company_id, trade_date) WHERE is_imputed = TRUE;

-- Si TimescaleDB activé :
-- SELECT create_hypertable('prices', 'trade_date', chunk_time_interval => INTERVAL '1 year');

-- =============================================================================
-- 3. DIVIDENDS — distributions de dividendes
-- =============================================================================
CREATE TABLE dividends (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    announcement_date   DATE,
    ex_dividend_date    DATE NOT NULL,
    record_date         DATE,
    payment_date        DATE,
    amount_per_share    NUMERIC(14,4) NOT NULL,
    currency            CHAR(3) NOT NULL DEFAULT 'XOF',
    dividend_type       VARCHAR(50) DEFAULT 'CASH',     -- CASH / STOCK / SPECIAL
    fiscal_year         INTEGER,
    source              data_source NOT NULL,
    notes               TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_dividends UNIQUE (company_id, ex_dividend_date, dividend_type),
    CONSTRAINT chk_dividend_positive CHECK (amount_per_share > 0)
);

CREATE INDEX idx_dividends_company ON dividends(company_id, ex_dividend_date DESC);
CREATE INDEX idx_dividends_ex_date ON dividends(ex_dividend_date DESC);

-- =============================================================================
-- 4. CORPORATE_ACTIONS — splits, augmentations de capital, etc.
-- =============================================================================
CREATE TABLE corporate_actions (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    action_type         corporate_action_type NOT NULL,
    announcement_date   DATE,
    effective_date      DATE NOT NULL,
    ratio_numerator     NUMERIC(10,4),                  -- ex: split 2:1 → 2
    ratio_denominator   NUMERIC(10,4),                  -- ex: split 2:1 → 1
    description         TEXT,
    source              data_source NOT NULL,
    metadata            JSONB DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_corp_action UNIQUE (company_id, effective_date, action_type)
);

CREATE INDEX idx_corp_actions_company ON corporate_actions(company_id, effective_date DESC);

-- =============================================================================
-- 5. FUNDAMENTALS — données financières trimestrielles / annuelles
-- =============================================================================
CREATE TABLE fundamentals (
    id                      BIGSERIAL PRIMARY KEY,
    company_id              INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    period_end              DATE NOT NULL,
    period_type             VARCHAR(10) NOT NULL,        -- Q1, Q2, Q3, Q4, ANNUAL
    fiscal_year             INTEGER NOT NULL,
    reporting_date          DATE,                         -- date de publication réelle
    currency                CHAR(3) NOT NULL DEFAULT 'XOF',

    -- Compte de résultat
    revenue                 NUMERIC(20,2),
    operating_income        NUMERIC(20,2),
    net_income              NUMERIC(20,2),
    ebitda                  NUMERIC(20,2),

    -- Bilan
    total_assets            NUMERIC(20,2),
    total_equity            NUMERIC(20,2),
    total_debt              NUMERIC(20,2),
    cash_and_equivalents    NUMERIC(20,2),

    -- Cash flow
    operating_cash_flow     NUMERIC(20,2),
    free_cash_flow          NUMERIC(20,2),
    capex                   NUMERIC(20,2),

    -- Ratios calculés (peut être NULL si non calculable)
    eps                     NUMERIC(14,4),
    book_value_per_share    NUMERIC(14,4),
    roe                     NUMERIC(8,4),
    roa                     NUMERIC(8,4),
    debt_to_equity          NUMERIC(8,4),
    current_ratio           NUMERIC(8,4),
    gross_margin            NUMERIC(8,4),
    net_margin              NUMERIC(8,4),

    source                  data_source NOT NULL,
    source_document_url     TEXT,
    raw_payload             JSONB,
    is_audited              BOOLEAN DEFAULT FALSE,
    ingested_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_fundamentals UNIQUE (company_id, period_end, period_type),
    CONSTRAINT chk_period_type CHECK (period_type IN ('Q1','Q2','Q3','Q4','H1','H2','ANNUAL'))
);

CREATE INDEX idx_fundamentals_company ON fundamentals(company_id, period_end DESC);
CREATE INDEX idx_fundamentals_period ON fundamentals(period_end DESC);
CREATE INDEX idx_fundamentals_reporting ON fundamentals(reporting_date DESC);

-- =============================================================================
-- 6. NEWS — actualités financières scrappées
-- =============================================================================
CREATE TABLE news (
    id              BIGSERIAL PRIMARY KEY,
    company_id      INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    source          data_source NOT NULL,
    source_url      TEXT NOT NULL,
    source_url_hash CHAR(64) NOT NULL,                   -- SHA-256 pour dédup
    title           TEXT NOT NULL,
    content         TEXT,
    summary         TEXT,
    author          VARCHAR(255),
    published_at    TIMESTAMPTZ NOT NULL,
    language        CHAR(2) DEFAULT 'fr',
    sentiment_score NUMERIC(5,4),                        -- [-1, 1]
    sentiment_label VARCHAR(20),                          -- POSITIVE / NEUTRAL / NEGATIVE
    embedding       BYTEA,                                -- vecteur sentence-transformer
    topics          TEXT[],
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_news_url_hash UNIQUE (source_url_hash),
    CONSTRAINT chk_sentiment_range CHECK (sentiment_score IS NULL OR sentiment_score BETWEEN -1 AND 1)
);

CREATE INDEX idx_news_company_published ON news(company_id, published_at DESC);
CREATE INDEX idx_news_published ON news(published_at DESC);
CREATE INDEX idx_news_source ON news(source);

-- =============================================================================
-- 7. MACRO_INDICATORS — indicateurs macroéconomiques UEMOA / BCEAO
-- =============================================================================
CREATE TABLE macro_indicators (
    id              BIGSERIAL PRIMARY KEY,
    indicator_code  VARCHAR(50) NOT NULL,                 -- ex: BCEAO_TPM, UEMOA_INFLATION
    indicator_name  VARCHAR(255) NOT NULL,
    observation_date DATE NOT NULL,
    value           NUMERIC(20,6) NOT NULL,
    unit            VARCHAR(20),                          -- %, XOF, INDEX
    frequency       VARCHAR(20),                          -- DAILY, MONTHLY, QUARTERLY
    source          data_source NOT NULL,
    metadata        JSONB DEFAULT '{}'::jsonb,
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_macro UNIQUE (indicator_code, observation_date)
);

CREATE INDEX idx_macro_code_date ON macro_indicators(indicator_code, observation_date DESC);

-- =============================================================================
-- 8. FEATURES — matrice de features calculées (snapshot quotidien)
-- =============================================================================
CREATE TABLE features (
    id              BIGSERIAL PRIMARY KEY,
    company_id      INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    as_of_date      DATE NOT NULL,
    feature_version VARCHAR(20) NOT NULL,                 -- ex: v1.0.0
    feature_hash    CHAR(64) NOT NULL,                    -- SHA-256 reproductibilité
    payload         JSONB NOT NULL,                       -- { "rsi_14": 65.2, "macd": ..., ... }
    market_regime   market_regime,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_features UNIQUE (company_id, as_of_date, feature_version)
);

CREATE INDEX idx_features_company_date ON features(company_id, as_of_date DESC);
CREATE INDEX idx_features_version ON features(feature_version);

-- =============================================================================
-- 9. PREDICTIONS — sorties brutes des modèles
-- =============================================================================
CREATE TABLE predictions (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    as_of_date          DATE NOT NULL,
    horizon_days        INTEGER NOT NULL,                 -- 5, 10, 30
    model_name          VARCHAR(100) NOT NULL,            -- xgboost_v1, garch_v1
    model_version       VARCHAR(20) NOT NULL,
    probability_up      NUMERIC(6,4),
    expected_return     NUMERIC(8,4),
    expected_volatility NUMERIC(8,4),
    feature_hash        CHAR(64) NOT NULL,
    raw_output          JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_predictions UNIQUE (company_id, as_of_date, model_name, model_version, horizon_days),
    CONSTRAINT chk_proba_range CHECK (probability_up IS NULL OR probability_up BETWEEN 0 AND 1)
);

CREATE INDEX idx_predictions_company_date ON predictions(company_id, as_of_date DESC);
CREATE INDEX idx_predictions_model ON predictions(model_name, model_version);

-- =============================================================================
-- 10. SIGNALS — recommandations finales (sortie stacking + risk engine)
-- =============================================================================
CREATE TABLE signals (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    generated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    as_of_date          DATE NOT NULL,
    action              signal_action NOT NULL,
    horizon_days        INTEGER NOT NULL DEFAULT 30,
    probability_up      NUMERIC(6,4) NOT NULL,
    confidence_score    NUMERIC(6,4) NOT NULL,
    expected_return     NUMERIC(8,4),
    risk_score          NUMERIC(6,4),
    entry_price         NUMERIC(14,4),
    stop_loss           NUMERIC(14,4),
    take_profit         NUMERIC(14,4),
    position_size_pct   NUMERIC(6,4),                     -- % du portefeuille
    rationale           TEXT,                              -- explication humaine
    feature_hash        CHAR(64) NOT NULL,
    model_version       VARCHAR(50) NOT NULL,             -- stack_v1.2.3
    is_published        BOOLEAN NOT NULL DEFAULT FALSE,

    CONSTRAINT chk_signal_proba CHECK (probability_up BETWEEN 0 AND 1),
    CONSTRAINT chk_signal_confidence CHECK (confidence_score BETWEEN 0 AND 1),
    CONSTRAINT chk_signal_position CHECK (position_size_pct IS NULL OR position_size_pct BETWEEN 0 AND 1)
);

CREATE INDEX idx_signals_company_date ON signals(company_id, as_of_date DESC);
CREATE INDEX idx_signals_action_date ON signals(action, as_of_date DESC);
CREATE INDEX idx_signals_published ON signals(is_published, generated_at DESC);

-- =============================================================================
-- 11. MANAGEMENT_SCORES — score qualité management
-- =============================================================================
CREATE TABLE management_scores (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    as_of_date          DATE NOT NULL,
    composite_score     NUMERIC(5,2) NOT NULL,            -- 0-100
    ceo_stability       NUMERIC(5,2),
    cfo_turnover        NUMERIC(5,2),
    audit_quality       NUMERIC(5,2),
    nlp_sentiment       NUMERIC(5,2),
    governance_score    NUMERIC(5,2),
    political_exposure  NUMERIC(5,2),
    rationale           TEXT,
    source_documents    TEXT[],
    computed_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_mgmt_score UNIQUE (company_id, as_of_date),
    CONSTRAINT chk_mgmt_composite CHECK (composite_score BETWEEN 0 AND 100)
);

CREATE INDEX idx_mgmt_company_date ON management_scores(company_id, as_of_date DESC);

-- =============================================================================
-- 12. BACKTESTS — résultats de backtest
-- =============================================================================
CREATE TABLE backtests (
    id                  BIGSERIAL PRIMARY KEY,
    backtest_uuid       UUID NOT NULL DEFAULT uuid_generate_v4() UNIQUE,
    name                VARCHAR(255) NOT NULL,
    description         TEXT,
    model_version       VARCHAR(50) NOT NULL,
    strategy_config     JSONB NOT NULL,
    start_date          DATE NOT NULL,
    end_date            DATE NOT NULL,
    initial_capital_xof BIGINT NOT NULL,
    final_capital_xof   BIGINT,

    -- Métriques de performance
    total_return        NUMERIC(10,4),
    annualized_return   NUMERIC(10,4),
    sharpe_ratio        NUMERIC(10,4),
    sortino_ratio       NUMERIC(10,4),
    calmar_ratio        NUMERIC(10,4),
    max_drawdown        NUMERIC(10,4),
    profit_factor       NUMERIC(10,4),
    hit_rate            NUMERIC(6,4),
    num_trades          INTEGER,

    -- Métadonnées
    benchmark_return    NUMERIC(10,4),                    -- BRVM Composite
    alpha               NUMERIC(10,4),
    beta                NUMERIC(10,4),
    detailed_results    JSONB,
    trades_csv_path     TEXT,
    created_by          VARCHAR(100),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_backtest_dates CHECK (end_date > start_date)
);

CREATE INDEX idx_backtests_model ON backtests(model_version, created_at DESC);
CREATE INDEX idx_backtests_dates ON backtests(start_date, end_date);

-- =============================================================================
-- 13. MODEL_METRICS — drift et performance des modèles en production
-- =============================================================================
CREATE TABLE model_metrics (
    id                  BIGSERIAL PRIMARY KEY,
    model_name          VARCHAR(100) NOT NULL,
    model_version       VARCHAR(50) NOT NULL,
    metric_date         DATE NOT NULL,
    metric_type         VARCHAR(50) NOT NULL,             -- DRIFT_KS, ROLLING_HITRATE, BRIER, etc.
    metric_value        NUMERIC(20,8) NOT NULL,
    threshold_warning   NUMERIC(20,8),
    threshold_critical  NUMERIC(20,8),
    is_alert            BOOLEAN DEFAULT FALSE,
    metadata            JSONB DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_model_metrics UNIQUE (model_name, model_version, metric_date, metric_type)
);

CREATE INDEX idx_model_metrics_date ON model_metrics(metric_date DESC);
CREATE INDEX idx_model_metrics_alerts ON model_metrics(is_alert, metric_date DESC) WHERE is_alert = TRUE;

-- =============================================================================
-- 14. RISK_EVENTS — événements de risque détectés
-- =============================================================================
CREATE TABLE risk_events (
    id              BIGSERIAL PRIMARY KEY,
    event_uuid      UUID NOT NULL DEFAULT uuid_generate_v4() UNIQUE,
    company_id      INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    event_type      VARCHAR(100) NOT NULL,                -- LIQUIDITY_LOSS, EXTREME_VOL, etc.
    severity        risk_event_severity NOT NULL,
    detected_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    description     TEXT NOT NULL,
    metric_value    NUMERIC(20,8),
    threshold       NUMERIC(20,8),
    is_acknowledged BOOLEAN DEFAULT FALSE,
    acknowledged_by VARCHAR(100),
    acknowledged_at TIMESTAMPTZ,
    metadata        JSONB DEFAULT '{}'::jsonb
);

CREATE INDEX idx_risk_events_company ON risk_events(company_id, detected_at DESC);
CREATE INDEX idx_risk_events_severity ON risk_events(severity, detected_at DESC) WHERE is_acknowledged = FALSE;

-- =============================================================================
-- 15. PRICE_MOVEMENT_EXPLANATIONS — explications post-mortem des mouvements
-- =============================================================================
CREATE TABLE price_movement_explanations (
    id                      BIGSERIAL PRIMARY KEY,
    company_id              INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    trade_date              DATE NOT NULL,

    -- Caractérisation du mouvement
    return_pct              NUMERIC(8,4) NOT NULL,
    volume                  BIGINT,
    significance_score      NUMERIC(8,4),                  -- Z-score |return| / sigma_30d
    movement_type           VARCHAR(30),                    -- BULLISH, BEARISH, VOLUME_SPIKE, COMBO

    -- Preuves factuelles (références aux données existantes)
    related_news_ids        BIGINT[],                       -- IDs de news pertinentes
    related_dividend_ids    BIGINT[],
    related_corp_action_ids BIGINT[],
    related_fundamentals_id BIGINT REFERENCES fundamentals(id),  -- si résultats publiés

    -- Contexte agrégé
    sector_move_pct         NUMERIC(8,4),                   -- mouvement médian du secteur
    market_move_pct         NUMERIC(8,4),                   -- mouvement BRVMC ce jour
    macro_context           JSONB,                           -- événements macro pertinents

    -- Synthèse générée
    confidence_level        VARCHAR(20) NOT NULL,            -- HIGH, MEDIUM, LOW, UNKNOWN
    explanation_fr          TEXT NOT NULL,                   -- texte généré en français
    explanation_factors     JSONB,                           -- structure pondérée des facteurs

    -- Métadonnées de génération
    llm_model               VARCHAR(100),                    -- ex: groq/llama-3.3-70b-versatile
    llm_prompt_hash         CHAR(64),                        -- pour cache + reproductibilité
    is_user_validated       BOOLEAN DEFAULT FALSE,           -- feedback humain optionnel
    user_feedback           TEXT,
    generated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_explanation UNIQUE (company_id, trade_date),
    CONSTRAINT chk_confidence CHECK (confidence_level IN ('HIGH','MEDIUM','LOW','UNKNOWN'))
);

CREATE INDEX idx_explanations_company_date ON price_movement_explanations(company_id, trade_date DESC);
CREATE INDEX idx_explanations_significance ON price_movement_explanations(significance_score DESC) WHERE significance_score IS NOT NULL;
CREATE INDEX idx_explanations_confidence ON price_movement_explanations(confidence_level, trade_date DESC);

-- =============================================================================
-- 16. AUDIT_LOGS — traçabilité complète
-- =============================================================================
CREATE TABLE audit_logs (
    id              BIGSERIAL PRIMARY KEY,
    event_time      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actor           VARCHAR(100) NOT NULL,                -- système, user, prefect_job
    action          VARCHAR(100) NOT NULL,                -- SIGNAL_GENERATED, DATA_INGESTED, etc.
    entity_type     VARCHAR(50),                          -- signal, price, model
    entity_id       BIGINT,
    changes         JSONB,                                 -- {before, after}
    metadata        JSONB DEFAULT '{}'::jsonb,
    ip_address      INET
);

CREATE INDEX idx_audit_event_time ON audit_logs(event_time DESC);
CREATE INDEX idx_audit_entity ON audit_logs(entity_type, entity_id);
CREATE INDEX idx_audit_actor ON audit_logs(actor, event_time DESC);

-- =============================================================================
-- 16. WATCHLISTS — listes de suivi personnalisées par analyste
-- =============================================================================
CREATE TABLE watchlists (
    id              SERIAL PRIMARY KEY,
    user_id         INTEGER NOT NULL,                     -- FK users (déclarée après users)
    name            VARCHAR(100) NOT NULL,
    description     TEXT,
    is_default      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_watchlist_user_name UNIQUE (user_id, name)
);

CREATE INDEX idx_watchlists_user ON watchlists(user_id);

CREATE TABLE watchlist_items (
    id              BIGSERIAL PRIMARY KEY,
    watchlist_id    INTEGER NOT NULL REFERENCES watchlists(id) ON DELETE CASCADE,
    company_id      INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    notes           TEXT,
    added_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_watchlist_company UNIQUE (watchlist_id, company_id)
);

CREATE INDEX idx_watchlist_items_wl ON watchlist_items(watchlist_id);

-- =============================================================================
-- 17. PORTFOLIOS — portefeuilles simulés (paper trading, suivi performance)
-- =============================================================================
CREATE TABLE portfolios (
    id                  SERIAL PRIMARY KEY,
    user_id             INTEGER NOT NULL,
    name                VARCHAR(100) NOT NULL,
    description         TEXT,
    initial_capital_xof BIGINT NOT NULL,
    current_cash_xof    BIGINT NOT NULL,
    benchmark_ticker    VARCHAR(10) DEFAULT 'BRVMC',      -- BRVM Composite
    is_active           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_portfolio_user_name UNIQUE (user_id, name),
    CONSTRAINT chk_portfolio_capital CHECK (initial_capital_xof > 0)
);

CREATE INDEX idx_portfolios_user ON portfolios(user_id, is_active);

CREATE TABLE portfolio_positions (
    id                  BIGSERIAL PRIMARY KEY,
    portfolio_id        INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    company_id          INTEGER NOT NULL REFERENCES companies(id) ON DELETE RESTRICT,
    opened_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at           TIMESTAMPTZ,
    quantity            BIGINT NOT NULL,
    entry_price         NUMERIC(14,4) NOT NULL,
    exit_price          NUMERIC(14,4),
    stop_loss           NUMERIC(14,4),
    take_profit         NUMERIC(14,4),
    fees_xof            NUMERIC(14,2) NOT NULL DEFAULT 0,
    realized_pnl_xof    NUMERIC(20,2),
    signal_id           BIGINT REFERENCES signals(id),    -- traçabilité signal d'origine
    notes               TEXT,

    CONSTRAINT chk_position_quantity CHECK (quantity > 0),
    CONSTRAINT chk_position_close CHECK (
        (closed_at IS NULL AND exit_price IS NULL AND realized_pnl_xof IS NULL) OR
        (closed_at IS NOT NULL AND exit_price IS NOT NULL)
    )
);

CREATE INDEX idx_positions_portfolio_open ON portfolio_positions(portfolio_id) WHERE closed_at IS NULL;
CREATE INDEX idx_positions_portfolio_closed ON portfolio_positions(portfolio_id, closed_at DESC) WHERE closed_at IS NOT NULL;
CREATE INDEX idx_positions_signal ON portfolio_positions(signal_id) WHERE signal_id IS NOT NULL;

-- Vue : valeur actuelle des portefeuilles
CREATE OR REPLACE VIEW v_portfolio_summary AS
SELECT
    p.id AS portfolio_id,
    p.user_id,
    p.name,
    p.initial_capital_xof,
    p.current_cash_xof,
    COALESCE(SUM(pp.quantity * lp.close_price), 0)::BIGINT AS positions_value_xof,
    (p.current_cash_xof + COALESCE(SUM(pp.quantity * lp.close_price), 0))::BIGINT AS total_value_xof,
    COUNT(pp.id) FILTER (WHERE pp.closed_at IS NULL) AS open_positions_count
FROM portfolios p
LEFT JOIN portfolio_positions pp ON pp.portfolio_id = p.id AND pp.closed_at IS NULL
LEFT JOIN v_latest_prices lp ON lp.company_id = pp.company_id
WHERE p.is_active = TRUE
GROUP BY p.id;

-- =============================================================================
-- 18. USERS & AUTH (minimal pour MVP)
-- =============================================================================
CREATE TABLE users (
    id              SERIAL PRIMARY KEY,
    email           VARCHAR(255) NOT NULL UNIQUE,
    hashed_password VARCHAR(255) NOT NULL,
    full_name       VARCHAR(255),
    role            VARCHAR(50) NOT NULL DEFAULT 'analyst',  -- analyst, admin, viewer
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    last_login_at   TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_users_email ON users(email);

-- FK différées (users déclarée après watchlists/portfolios pour lisibilité)
ALTER TABLE watchlists
    ADD CONSTRAINT fk_watchlists_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE portfolios
    ADD CONSTRAINT fk_portfolios_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

-- =============================================================================
-- VUES UTILITAIRES
-- =============================================================================

-- Dernier prix par société
CREATE OR REPLACE VIEW v_latest_prices AS
SELECT DISTINCT ON (p.company_id)
    p.company_id, c.ticker, c.name, p.trade_date, p.close_price,
    p.volume, p.value_xof
FROM prices p
JOIN companies c ON c.id = p.company_id
WHERE c.is_active = TRUE
ORDER BY p.company_id, p.trade_date DESC;

-- Derniers signaux publiés
CREATE OR REPLACE VIEW v_active_signals AS
SELECT s.*, c.ticker, c.name, c.sector
FROM signals s
JOIN companies c ON c.id = s.company_id
WHERE s.is_published = TRUE
  AND s.generated_at >= NOW() - INTERVAL '7 days'
ORDER BY s.generated_at DESC;

-- =============================================================================
-- TRIGGERS — updated_at automatique
-- =============================================================================
CREATE OR REPLACE FUNCTION trg_set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_companies_updated_at
    BEFORE UPDATE ON companies
    FOR EACH ROW EXECUTE FUNCTION trg_set_updated_at();

CREATE TRIGGER trg_users_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW EXECUTE FUNCTION trg_set_updated_at();

CREATE TRIGGER trg_watchlists_updated_at
    BEFORE UPDATE ON watchlists
    FOR EACH ROW EXECUTE FUNCTION trg_set_updated_at();

CREATE TRIGGER trg_portfolios_updated_at
    BEFORE UPDATE ON portfolios
    FOR EACH ROW EXECUTE FUNCTION trg_set_updated_at();

-- =============================================================================
-- FIN DU SCHÉMA
-- =============================================================================
