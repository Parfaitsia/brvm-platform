"""Service de fusion des prix multi-sources.

Strategie :
- BRVM = source primaire (close fiable, volume officiel, ticker direct)
- Sika = complement (apporte high/low que BRVM ne fournit pas)

GARDE-FOU OHLC : les deux sources ne sont pas captees au meme instant.
Le close BRVM peut donc sortir de la fourchette high/low de Sika.
On ajuste alors la fourchette pour rester coherent :
    high = max(sika_high, close, open)
    low  = min(sika_low,  close, open)
Chaque ajustement est logge pour tracabilite.
"""

from __future__ import annotations

from decimal import Decimal

from app.core.logging import get_logger
from app.schemas.ingestion import PriceData

logger = get_logger(__name__)


def _coherent_high_low(
    close: Decimal,
    open_price: Decimal | None,
    candidate_high: Decimal | None,
    candidate_low: Decimal | None,
) -> tuple[Decimal | None, Decimal | None, bool]:
    """Retourne (high, low, adjusted) coherents avec close et open.

    Invariant garanti : high >= max(close, open) et low <= min(close, open).
    """
    if candidate_high is None and candidate_low is None:
        return None, None, False

    # Bornes imposees par les prix connus et fiables (BRVM)
    known = [close]
    if open_price is not None:
        known.append(open_price)
    floor_high = max(known)
    ceil_low = min(known)

    adjusted = False

    high = candidate_high
    if high is not None and high < floor_high:
        high = floor_high
        adjusted = True
    elif high is None:
        high = floor_high
        adjusted = True

    low = candidate_low
    if low is not None and low > ceil_low:
        low = ceil_low
        adjusted = True
    elif low is None:
        low = ceil_low
        adjusted = True

    # Securite finale : high >= low
    if high is not None and low is not None and high < low:
        high, low = low, high
        adjusted = True

    return high, low, adjusted


def merge_prices(
    primary: list[PriceData],
    secondary: list[PriceData],
) -> list[PriceData]:
    """Fusionne deux jeux de prix en enrichissant le primaire avec le secondaire.

    Args:
        primary: prix source primaire (BRVM) — reference pour close/volume
        secondary: prix source secondaire (Sika) — sert pour high/low manquants

    Returns:
        Liste de PriceData enrichis, OHLC toujours coherent.
    """
    secondary_by_ticker = {p.ticker: p for p in secondary}
    merged: list[PriceData] = []
    enriched_count = 0
    adjusted_count = 0
    primary_tickers: set[str] = set()

    for p in primary:
        primary_tickers.add(p.ticker)
        sika = secondary_by_ticker.get(p.ticker)

        if sika and (p.high_price is None or p.low_price is None):
            high, low, adjusted = _coherent_high_low(
                close=p.close_price,
                open_price=p.open_price or sika.open_price,
                candidate_high=p.high_price or sika.high_price,
                candidate_low=p.low_price or sika.low_price,
            )
            if adjusted:
                adjusted_count += 1
                logger.debug(
                    "ohlc_adjusted",
                    ticker=p.ticker,
                    close=str(p.close_price),
                    sika_high=str(sika.high_price),
                    sika_low=str(sika.low_price),
                    final_high=str(high),
                    final_low=str(low),
                )

            enriched = p.model_copy(
                update={
                    "high_price": high,
                    "low_price": low,
                    "open_price": p.open_price or sika.open_price,
                }
            )
            merged.append(enriched)
            if high is not None:
                enriched_count += 1
        else:
            merged.append(p)

    # Tickers presents uniquement dans Sika
    only_secondary = 0
    for ticker, sika in secondary_by_ticker.items():
        if ticker not in primary_tickers:
            # Meme garde-fou sur les donnees Sika seules
            high, low, adjusted = _coherent_high_low(
                close=sika.close_price,
                open_price=sika.open_price,
                candidate_high=sika.high_price,
                candidate_low=sika.low_price,
            )
            if adjusted:
                adjusted_count += 1
            merged.append(sika.model_copy(update={"high_price": high, "low_price": low}))
            only_secondary += 1

    logger.info(
        "prices_merged",
        primary=len(primary),
        secondary=len(secondary),
        enriched_with_highlow=enriched_count,
        ohlc_adjusted=adjusted_count,
        added_from_secondary=only_secondary,
        total=len(merged),
    )
    return merged