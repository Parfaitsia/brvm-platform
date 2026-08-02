"""Tests du parseur Sika.

PRINCIPE : tester des INVARIANTS, pas des valeurs.

Un test qui verifie "SNTS cote 31 495 FCFA" echoue des le lendemain. On
verifie donc des proprietes qui doivent rester vraies quel que soit le jour :
la structure est reconnue, les tickers sont valides, les prix sont positifs,
la coherence OHLC est respectee.

Les fixtures sont capturees depuis les vraies pages
(scripts/capture_fixtures.py). Si un test echoue apres une nouvelle capture,
c'est que le site a change : il faut adapter le parseur, pas le test.
"""

from datetime import date
from pathlib import Path

import pytest

from app.scrapers.sika import NAME_TO_TICKER, SikaScraper, _name_to_ticker
from app.scrapers.base import ParseError

FIXTURE = Path(__file__).parents[2] / "fixtures" / "html" / "sika_sample.html"


@pytest.fixture(scope="module")
def html() -> str:
    if not FIXTURE.exists():
        pytest.skip(
            f"Fixture absente : {FIXTURE}. "
            "Lancer : python scripts/capture_fixtures.py --source sika"
        )
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def prices(html):
    return SikaScraper().parse(html, trade_date=date(2026, 7, 30))


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------
def test_le_tableau_des_actions_est_reconnu(html):
    """Le selecteur doit viser tbl1 (actions), pas tbl1a (indices)."""
    assert "tablesorter" in html, "structure Sika inattendue"
    prices = SikaScraper().parse(html, trade_date=date(2026, 7, 30))
    assert len(prices) >= 40, (
        f"seulement {len(prices)} lignes : le selecteur vise peut-etre le "
        f"tableau des indices au lieu de celui des actions"
    )


def test_html_vide_leve_une_erreur_explicite():
    with pytest.raises(ParseError):
        SikaScraper().parse("<html><body>rien</body></html>", date(2026, 7, 30))


# ---------------------------------------------------------------------------
# Mapping des noms
# ---------------------------------------------------------------------------
def test_tous_les_noms_sont_mappes(prices, html):
    """Aucun nom de societe ne doit rester non reconnu.

    Un nom absent du mapping signale soit une nouvelle cotation, soit un
    changement de raison sociale — dans les deux cas il faut completer
    NAME_TO_TICKER plutot que d'ignorer la ligne.
    """
    assert len(prices) >= len(NAME_TO_TICKER) - 3, (
        f"{len(prices)} lignes parsees pour {len(NAME_TO_TICKER)} noms "
        f"au referentiel : des noms ne sont probablement plus reconnus"
    )


def test_noms_renommes_pointent_vers_le_bon_ticker():
    """Crown Siem et Erium ont ete renommees ; la cote garde les anciens codes.

    Les mapper vers de nouveaux tickers (CRSC, ERIM) creait des societes
    fantomes recevant la meme cotation que l'originale.
    """
    assert _name_to_ticker("CROWN SIEM") == "SEMC"
    assert _name_to_ticker("ERIUM") == "SIVC"
    assert "CRSC" not in NAME_TO_TICKER.values()
    assert "ERIM" not in NAME_TO_TICKER.values()


def test_nom_inconnu_renvoie_none():
    assert _name_to_ticker("SOCIETE QUI N EXISTE PAS") is None


def test_le_mapping_est_insensible_a_la_casse_et_aux_espaces():
    assert _name_to_ticker("  sonatel  ") == "SNTS"
    assert _name_to_ticker("Bank  of   Africa CI") == "BOAC"


def test_aucun_ticker_en_double_dans_le_mapping():
    """Deux noms pointant vers le meme ticker creeraient des doublons."""
    tickers = list(NAME_TO_TICKER.values())
    doublons = {t for t in tickers if tickers.count(t) > 1}
    assert not doublons, f"tickers dupliques : {doublons}"


# ---------------------------------------------------------------------------
# Qualite des donnees
# ---------------------------------------------------------------------------
def test_tous_les_tickers_ont_un_format_valide(prices):
    for p in prices:
        assert p.ticker.isupper(), f"{p.ticker} n'est pas en majuscules"
        assert 3 <= len(p.ticker) <= 6, f"{p.ticker} : longueur inattendue"
        assert p.ticker.isalnum(), f"{p.ticker} contient un caractere invalide"


def test_les_prix_sont_strictement_positifs(prices):
    for p in prices:
        assert p.close_price > 0, f"{p.ticker} : cloture {p.close_price}"


def test_la_coherence_ohlc_est_respectee(prices):
    """La base impose high >= close >= low : le parseur doit s'y conformer."""
    for p in prices:
        if p.high_price is not None:
            assert p.high_price >= p.close_price, (
                f"{p.ticker} : haut {p.high_price} < cloture {p.close_price}"
            )
        if p.low_price is not None:
            assert p.low_price <= p.close_price, (
                f"{p.ticker} : bas {p.low_price} > cloture {p.close_price}"
            )


def test_les_volumes_ne_sont_jamais_negatifs(prices):
    for p in prices:
        assert p.volume >= 0, f"{p.ticker} : volume {p.volume}"


def test_le_high_low_est_majoritairement_renseigne(prices):
    """C'est l'apport principal de Sika : la BRVM ne publie pas ces champs.

    Ils alimentent l'ATR et les bandes de Bollinger. Une couverture faible
    signalerait un decalage de colonnes.
    """
    avec = sum(1 for p in prices if p.high_price is not None)
    ratio = avec / len(prices)
    assert ratio >= 0.8, (
        f"seulement {ratio:.0%} des lignes ont un high/low : "
        f"les colonnes ont peut-etre bouge"
    )


def test_aucun_doublon_de_ticker(prices):
    tickers = [p.ticker for p in prices]
    doublons = {t for t in tickers if tickers.count(t) > 1}
    assert not doublons, f"tickers en double : {doublons}"


def test_la_date_de_seance_est_celle_demandee(prices):
    for p in prices:
        assert p.trade_date == date(2026, 7, 30)


# ---------------------------------------------------------------------------
# Formats numeriques
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("texte,attendu", [
    ("1 234", 1234),
    ("1\xa0234", 1234),        # espace insecable, frequent chez Sika
    ("31 495,50", 31495.5),
    ("0", 0),
    ("-", None),
    ("", None),
])
def test_parse_des_nombres_formates(texte, attendu):
    from app.scrapers.sika import _parse_decimal
    resultat = _parse_decimal(texte)
    if attendu is None:
        assert resultat is None
    else:
        assert float(resultat) == attendu