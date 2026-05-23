"""Service de fusion des prix multi-sources.

Strategie :
- BRVM = source primaire (close fiable, volume officiel, ticker direct)
- Sika = complement (apporte high/low que BRVM ne fournit pas)

Quand un ticker existe dans les 2 sources, on garde les donnees BRVM
mais on enrichit avec le high/low de Sika si BRVM ne les a pas.
"""

from __future__ import annotations

from app.core.logging import get_logger
from app.schemas.ingestion import PriceData

logger = get_logger(__name__)


def merge_prices(
    primary: list[PriceData],
    secondary: list[PriceData],
) -> list[PriceData]:
    """Fusionne deux jeux de prix en enrichissant le primaire avec le secondaire.

    Args:
        primary: prix source primaire (BRVM) — gardes tels quels pour close/volume
        secondary: prix source secondaire (Sika) — utilises pour high/low manquants

    Returns:
        Liste de PriceData enrichis. Garde tous les tickers du primaire,
        ajoute ceux du secondaire absents du primaire.
    """
    secondary_by_ticker = {p.ticker: p for p in secondary}
    merged: list[PriceData] = []
    enriched_count = 0

    primary_tickers = set()

    for p in primary:
        primary_tickers.add(p.ticker)
        sika = secondary_by_ticker.get(p.ticker)

        # Si BRVM n'a pas high/low mais Sika oui -> on enrichit
        if sika and (p.high_price is None or p.low_price is None):
            # PriceData est frozen (immutable), on cree une copie enrichie
            enriched = p.model_copy(
                update={
                    "high_price": p.high_price or sika.high_price,
                    "low_price": p.low_price or sika.low_price,
                    "open_price": p.open_price or sika.open_price,
                }
            )
            merged.append(enriched)
            if sika.high_price is not None:
                enriched_count += 1
        else:
            merged.append(p)

    # Ajoute les tickers presents uniquement dans Sika (pas dans BRVM)
    only_secondary = 0
    for ticker, sika in secondary_by_ticker.items():
        if ticker not in primary_tickers:
            merged.append(sika)
            only_secondary += 1

    logger.info(
        "prices_merged",
        primary=len(primary),
        secondary=len(secondary),
        enriched_with_highlow=enriched_count,
        added_from_secondary=only_secondary,
        total=len(merged),
    )
    return merged
