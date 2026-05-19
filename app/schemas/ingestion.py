"""Schémas Pydantic pour les données ingérées via scrapers.

Source de vérité pour la validation : tout ce qui entre via scraping
passe d'abord par ces modèles avant insertion en DB.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DataSource(StrEnum):
    """Sources de données autorisées (miroir de l'ENUM PostgreSQL)."""

    BRVM = "BRVM"
    SIKA = "SIKA"
    CREPMF = "CREPMF"
    BCEAO = "BCEAO"
    FINANCIAL_AFRIK = "FINANCIAL_AFRIK"
    MANUAL = "MANUAL"


class PriceData(BaseModel):
    """OHLCV journalier d'un ticker — produit par chaque scraper de prix."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    ticker: Annotated[str, Field(min_length=2, max_length=10)]
    trade_date: date
    open_price: Decimal | None = None
    high_price: Decimal | None = None
    low_price: Decimal | None = None
    close_price: Annotated[Decimal, Field(gt=0)]
    previous_close: Decimal | None = None
    volume: Annotated[int, Field(ge=0)] = 0
    value_xof: Decimal | None = None
    num_trades: int | None = None
    vwap: Decimal | None = None
    source: DataSource
    raw_payload: dict | None = None

    @field_validator("ticker")
    @classmethod
    def ticker_uppercase(cls, v: str) -> str:
        return v.upper().strip()

    @model_validator(mode="after")
    def check_ohlc_coherence(self) -> PriceData:
        """Garde-fou : high ≥ close ≥ low si tous présents."""
        if self.high_price is not None and self.high_price < self.close_price:
            raise ValueError(
                f"high ({self.high_price}) < close ({self.close_price}) pour {self.ticker}"
            )
        if self.low_price is not None and self.low_price > self.close_price:
            raise ValueError(
                f"low ({self.low_price}) > close ({self.close_price}) pour {self.ticker}"
            )
        if (
            self.high_price is not None
            and self.low_price is not None
            and self.high_price < self.low_price
        ):
            raise ValueError(f"high < low pour {self.ticker}")
        return self

    @model_validator(mode="after")
    def check_date_not_future(self) -> PriceData:
        if self.trade_date > date.today():
            raise ValueError(f"trade_date dans le futur : {self.trade_date}")
        return self


class NewsItem(BaseModel):
    """Article de presse / news financière."""

    model_config = ConfigDict(str_strip_whitespace=True)

    source: DataSource
    source_url: Annotated[str, Field(min_length=10)]
    title: Annotated[str, Field(min_length=3, max_length=1000)]
    content: str | None = None
    summary: str | None = None
    author: str | None = None
    published_at: datetime
    language: Annotated[str, Field(min_length=2, max_length=2)] = "fr"
    ticker: str | None = None  # peut être rattaché à un ticker
    topics: list[str] = Field(default_factory=list)


class MacroIndicator(BaseModel):
    """Indicateur macroéconomique (BCEAO, UEMOA)."""

    model_config = ConfigDict(str_strip_whitespace=True)

    indicator_code: Annotated[str, Field(min_length=2, max_length=50)]
    indicator_name: Annotated[str, Field(min_length=2, max_length=255)]
    observation_date: date
    value: Decimal
    unit: str | None = None
    frequency: str | None = None
    source: DataSource


class DividendAnnouncement(BaseModel):
    """Annonce de dividende."""

    model_config = ConfigDict(str_strip_whitespace=True)

    ticker: str
    announcement_date: date | None = None
    ex_dividend_date: date
    record_date: date | None = None
    payment_date: date | None = None
    amount_per_share: Annotated[Decimal, Field(gt=0)]
    currency: str = "XOF"
    dividend_type: str = "CASH"
    fiscal_year: int | None = None
    source: DataSource


class IngestionResult(BaseModel):
    """Résultat agrégé d'une session de scraping (pour logs + audit)."""

    source: DataSource
    started_at: datetime
    finished_at: datetime
    items_fetched: int
    items_validated: int
    items_inserted: int
    items_rejected: int
    errors: list[str] = Field(default_factory=list)

    @property
    def duration_seconds(self) -> float:
        return (self.finished_at - self.started_at).total_seconds()

    @property
    def is_success(self) -> bool:
        return self.items_inserted > 0 and len(self.errors) == 0
