"""Tests du parseur BRVM.

Memes principes que pour Sika : on verifie des invariants, pas des valeurs
du jour. La fixture est capturee depuis la vraie page
(scripts/capture_fixtures.py), qui charge son tableau en JavaScript.
"""

from datetime import date
from pathlib import Path

import pytest

from app.scrapers.base import ParseError
from app.scrapers.brvm import BRVMScraper

FIXTURE = Path(__file__).parents[2] / "fixtures" / "html" / "brvm_sample.html"


@pytest.fixture(scope="module")
def html() -> str:
    if not FIXTURE.exists():
        pytest.skip(
            f"Fixture absente : {FIXTURE}. "
            "Lancer : python scripts/capture_fixtures.py --source brvm"
        )
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def prices(html):
    return BRVMScraper().parse(html, trade_date=date(2026, 7, 30))


# ---------------------------------------------------------------------------
def test_le_tableau_est_reconnu(prices):
    """La cote compte 48 valeurs ; on tolere quelques absences."""
    assert len(prices) >= 40, (
        f"seulement {len(prices)} lignes : le tableau n'a peut-etre pas ete "
        f"trouve, ou la page a ete capturee avant le chargement JavaScript"
    )


def test_html_vide_leve_une_erreur_explicite():
    with pytest.raises(ParseError):
        BRVMScraper().parse("<html><body>rien</body></html>", date(2026, 7, 30))


def test_tous_les_tickers_ont_un_format_valide(prices):
    for p in prices:
        assert p.ticker.isupper()
        assert 3 <= len(p.ticker) <= 6
        assert p.ticker.isalnum()


def test_les_prix_sont_strictement_positifs(prices):
    for p in prices:
        assert p.close_price > 0, f"{p.ticker} : cloture {p.close_price}"


def test_les_volumes_ne_sont_jamais_negatifs(prices):
    for p in prices:
        assert p.volume >= 0


def test_aucun_doublon_de_ticker(prices):
    tickers = [p.ticker for p in prices]
    doublons = {t for t in tickers if tickers.count(t) > 1}
    assert not doublons, f"tickers en double : {doublons}"


def test_la_source_est_correctement_etiquetee(prices):
    from app.schemas.ingestion import DataSource
    for p in prices:
        assert p.source == DataSource.BRVM


def test_les_tickers_connus_sont_presents(prices):
    """Quelques valeurs majeures doivent figurer dans toute seance.

    Leur absence signalerait un parsing partiel plutot qu'une radiation :
    ce sont les plus grosses capitalisations de la cote.
    """
    tickers = {p.ticker for p in prices}
    majeures = {"SNTS", "SGBC", "ORAC", "ETIT"}
    manquantes = majeures - tickers
    assert not manquantes, f"valeurs majeures absentes : {manquantes}"


def test_la_date_de_seance_est_celle_demandee(prices):
    for p in prices:
        assert p.trade_date == date(2026, 7, 30)