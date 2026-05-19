"""Tests parsing du scraper Sika."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.schemas.ingestion import DataSource
from app.scrapers.base import ParseError
from app.scrapers.sika import SikaScraper

FIXTURE_DIR = Path(__file__).parent.parent.parent / "fixtures" / "html"


@pytest.mark.unit
def test_sika_parse_extracts_all_rows() -> None:
    """Sika doit extraire les 11 lignes valides du fixture."""
    html = (FIXTURE_DIR / "sika_sample.html").read_text()
    scraper = SikaScraper()
    prices = scraper.parse(html, trade_date=date(2025, 1, 15))

    assert len(prices) == 11
    tickers = {p.ticker for p in prices}
    assert tickers == {
        "SNTS",
        "SGBC",
        "BICC",
        "ETIT",
        "ORAGON",
        "BOAB",
        "SLBC",
        "STBC",
        "UNXC",
        "NEIC",
        "SHEC",
    }


@pytest.mark.unit
def test_sika_snts_values_match() -> None:
    html = (FIXTURE_DIR / "sika_sample.html").read_text()
    scraper = SikaScraper()
    prices = scraper.parse(html, trade_date=date(2025, 1, 15))

    snts = next(p for p in prices if p.ticker == "SNTS")
    assert snts.close_price == Decimal("12700")
    assert snts.previous_close == Decimal("12500")
    assert snts.volume == 5230
    assert snts.source == DataSource.SIKA


@pytest.mark.unit
def test_sika_parse_no_table_raises() -> None:
    scraper = SikaScraper()
    with pytest.raises(ParseError):
        scraper.parse("<html><body></body></html>", trade_date=date.today())
