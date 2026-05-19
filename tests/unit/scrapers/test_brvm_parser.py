"""Tests parsing du scraper BRVM."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.schemas.ingestion import DataSource
from app.scrapers.base import ParseError
from app.scrapers.brvm import BRVMScraper, _parse_decimal, _parse_int

FIXTURE_DIR = Path(__file__).parent.parent.parent / "fixtures" / "html"


@pytest.mark.unit
def test_parse_decimal_formats() -> None:
    assert _parse_decimal("12 500") == Decimal("12500")
    assert _parse_decimal("12 500,50") == Decimal("12500.50")
    assert _parse_decimal("12,5") == Decimal("12.5")
    assert _parse_decimal("-") is None
    assert _parse_decimal("") is None
    assert _parse_decimal("N/A") is None
    assert _parse_decimal("1\xa0250") == Decimal("1250")


@pytest.mark.unit
def test_parse_int_formats() -> None:
    assert _parse_int("5 230") == 5230
    assert _parse_int("1\xa0200") == 1200
    assert _parse_int("-") is None
    assert _parse_int("") is None


@pytest.mark.unit
def test_brvm_parse_extracts_valid_rows() -> None:
    """Le scraper doit extraire 4 lignes valides du HTML fixture (sur 6)."""
    html = (FIXTURE_DIR / "brvm_sample.html").read_text()
    scraper = BRVMScraper()
    prices = scraper.parse(html, trade_date=date(2025, 1, 15))

    assert len(prices) == 4  # SNTS, SGBC, BICC, ETIT (PALMCI + colspan skippés)

    snts = next(p for p in prices if p.ticker == "SNTS")
    assert snts.close_price == Decimal("12700")
    assert snts.volume == 5230
    assert snts.previous_close == Decimal("12500")
    assert snts.high_price == Decimal("12800")
    assert snts.low_price == Decimal("12400")
    assert snts.source == DataSource.BRVM
    assert snts.trade_date == date(2025, 1, 15)


@pytest.mark.unit
def test_brvm_parse_empty_html_raises() -> None:
    scraper = BRVMScraper()
    with pytest.raises(ParseError):
        scraper.parse("<html><body>no table</body></html>", trade_date=date.today())


@pytest.mark.unit
def test_brvm_parse_table_without_rows_raises() -> None:
    html = '<html><body><table class="cours_actions_jour"><tbody></tbody></table></body></html>'
    scraper = BRVMScraper()
    with pytest.raises(ParseError):
        scraper.parse(html, trade_date=date.today())
