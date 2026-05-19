"""Modèles ORM SQLAlchemy 2 — companies & prices.

Les autres modèles arriveront dans les phases ultérieures (signals, predictions,
features, etc.) au fur et à mesure des besoins. On commence par ce qui est
nécessaire pour Phase 1.
"""

from __future__ import annotations

from datetime import date as date_type
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Company(Base):
    """Référentiel des sociétés cotées BRVM."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    isin: Mapped[str | None] = mapped_column(String(12), unique=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    sector: Mapped[str | None] = mapped_column(String(100))
    sub_sector: Mapped[str | None] = mapped_column(String(100))
    country: Mapped[str] = mapped_column(String(3), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="XOF")
    listing_date: Mapped[date_type | None] = mapped_column(Date)
    delisting_date: Mapped[date_type | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    shares_outstanding: Mapped[int | None] = mapped_column(BigInteger)
    market_cap_xof: Mapped[int | None] = mapped_column(BigInteger)
    description: Mapped[str | None] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(String(255))
    company_metadata: Mapped[dict | None] = mapped_column("metadata", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    prices: Mapped[list[Price]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Company {self.ticker} ({self.name})>"


class Price(Base):
    """OHLCV journalier."""

    __tablename__ = "prices"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    open_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    high_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    low_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    close_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    previous_close: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    value_xof: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    num_trades: Mapped[int | None] = mapped_column(Integer)
    vwap: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    is_adjusted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_imputed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source: Mapped[str] = mapped_column(
        ENUM(
            "BRVM",
            "SIKA",
            "CREPMF",
            "BCEAO",
            "FINANCIAL_AFRIK",
            "MANUAL",
            name="data_source",
            create_type=False,
        ),
        nullable=False,
    )
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    company: Mapped[Company] = relationship(back_populates="prices")

    __table_args__ = (
        UniqueConstraint("company_id", "trade_date", name="uq_prices_company_date"),
        CheckConstraint("close_price > 0 AND volume >= 0", name="chk_prices_positive"),
        Index("idx_prices_company_date", "company_id", "trade_date"),
        Index("idx_prices_date", "trade_date"),
    )

    def __repr__(self) -> str:
        return f"<Price {self.company_id}@{self.trade_date}={self.close_price}>"
