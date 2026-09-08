"""Schemas de reponse de l'API (Pydantic v2)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class CompanyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ticker: str
    name: str
    country: str | None = None
    sector: str | None = None
    is_active: bool = True


class PriceOut(BaseModel):
    trade_date: date
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal
    volume: int = 0


class PriceSeriesOut(BaseModel):
    ticker: str
    count: int
    start_date: date | None = None
    end_date: date | None = None
    prices: list[PriceOut]


class QuoteOut(BaseModel):
    """Derniere cotation avec variation."""

    ticker: str
    name: str | None = None
    sector: str | None = None
    trade_date: date
    close: Decimal
    previous_close: Decimal | None = None
    change_pct: float | None = None
    volume: int = 0
    value_xof: float | None = None


class SignalOut(BaseModel):
    ticker: str
    name: str | None = None
    as_of_date: date
    action: str
    horizon_days: int
    probability_up: float
    entry_price: Decimal | None = None
    stop_loss: Decimal | None = None
    position_size_pct: float | None = None
    rationale: str | None = None
    model_version: str | None = None


class PredictionOut(BaseModel):
    ticker: str
    as_of_date: date
    horizon_days: int
    probability_up: float
    model_name: str
    model_version: str | None = None


class ExplanationOut(BaseModel):
    ticker: str
    trade_date: date
    return_pct: float
    movement_type: str | None = None
    confidence_level: str
    explanation_fr: str
    market_move_pct: float | None = None
    sector_move_pct: float | None = None
    volume: int | None = None


class FeatureSnapshotOut(BaseModel):
    """Indicateurs techniques a la derniere seance."""

    ticker: str
    trade_date: date
    close: float
    rsi_14: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    sma_20: float | None = None
    sma_50: float | None = None
    sma_200: float | None = None
    atr_14: float | None = None
    bb_percent_b: float | None = None
    hist_vol_20: float | None = None
    momentum_20: float | None = None
    regime_trend: str | None = None
    regime_vol: str | None = None


class MarketSummaryOut(BaseModel):
    """Vue d'ensemble de la derniere seance."""

    trade_date: date
    tickers_count: int
    advancers: int
    decliners: int
    unchanged: int
    avg_change_pct: float
    total_value_xof: float
    top_gainers: list[QuoteOut] = Field(default_factory=list)
    top_losers: list[QuoteOut] = Field(default_factory=list)
    most_active: list[QuoteOut] = Field(default_factory=list)


class HealthOut(BaseModel):
    status: str
    # Seuil de conviction de la strategie, expose pour que l'interface
    # n'ait pas a le coder en dur et derive du serveur.
    strategy_threshold: float | None = None
    strategy_horizon_days: int | None = None
    last_trade_date: date | None = None
    days_since_last_price: int | None = None
    total_prices: int
    companies: int
    last_signal_date: date | None = None
    checked_at: datetime


class PositionOut(BaseModel):
    ticker: str
    name: str | None = None
    opened_at: date
    quantity: int
    entry_price: float
    current_price: float
    stop_loss: float | None = None
    market_value: float
    unrealized_pnl: float
    unrealized_pct: float
    distance_to_stop_pct: float | None = None


class PortfolioOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    initial_capital: float
    cash: float
    market_value: float
    total_value: float
    performance_pct: float
    realized_pnl: float
    unrealized_pnl: float
    positions: list[PositionOut] = Field(default_factory=list)
    closed_count: int = 0
    win_rate: float | None = None


class NewsInterpretationOut(BaseModel):
    """Lecture pedagogique d'une publication boursiere."""

    code: str
    label: str
    tone: str           # positif / negatif / neutre / a surveiller
    score: float        # -1 a +1
    quoi: str           # ce que c'est
    effet: str          # effet typique sur le cours, et pourquoi
    action: str         # ce que ca implique concretement
    contexte: list[str] = Field(default_factory=list)


class NewsOut(BaseModel):
    id: int
    ticker: str | None = None
    company_name: str | None = None
    title: str
    summary: str | None = None
    url: str
    published_at: datetime
    feed: str | None = None
    is_communique: bool = False
    interpretation: NewsInterpretationOut | None = None
    # Resume redige a partir du contenu integral (article ou PDF).
    # sentiment_label n'est renseigne que si ce resume existe.
    sentiment_label: str | None = None
    sentiment_score: float | None = None
    is_enriched: bool = False


# ---------------------------------------------------------------------------
# Portefeuilles personnels (saisie manuelle)
# ---------------------------------------------------------------------------
class PortfolioCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    capital: float = Field(gt=0, le=1_000_000_000)
    description: str | None = Field(default=None, max_length=500)


class TradeIn(BaseModel):
    """Un achat ou une vente saisis a la main."""

    ticker: str = Field(default="", max_length=10)
    quantity: int = Field(default=1, gt=0)
    price: float = Field(gt=0)
    trade_date: date | None = None
    notes: str | None = Field(default=None, max_length=500)


class ManualPositionOut(BaseModel):
    id: int
    ticker: str
    name: str | None = None
    sector: str | None = None
    opened_at: date
    quantity: int
    entry_price: float
    current_price: float
    highest_since_entry: float
    # Stop a cliquet : sa distance se resserre a mesure des gains
    stop_level: float
    stop_distance_pct: float      # ecart entre le cours et le stop
    locked_gain_pct: float        # gain garanti si le stop se declenche
    gain_pct: float               # gain au plus haut atteint
    market_value: float
    unrealized_pnl: float
    unrealized_pct: float
    sessions_held: int
    sessions_remaining: int
    still_signaled: bool
    # Strategies signalant encore ce titre a leur derniere emission.
    # Chacune a son calendrier : le momentum se prononce chaque trimestre,
    # les Tortues chaque jour.
    signaled_by: list[str] = Field(default_factory=list)
    # Deduits des REGLES de la strategie, pas d'une opinion
    action: str                   # VENDRE / SURVEILLER / CONSERVER
    action_reason: str
    notes: str | None = None


class ManualPortfolioOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    initial_capital: float
    cash: float
    market_value: float
    total_value: float
    performance_pct: float
    realized_pnl: float
    unrealized_pnl: float
    positions: list[ManualPositionOut] = Field(default_factory=list)
    closed_count: int = 0
    win_rate: float | None = None