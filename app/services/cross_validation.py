"""Validation croisée des prix entre sources (BRVM officiel vs Sika).

Règle : si écart relatif > 1% sur le close_price d'un ticker, on flag.
Si BRVM est dispo → on prend BRVM comme primaire, on log la divergence.
Si BRVM down → on prend Sika et on flag tout en avertissement.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.core.logging import get_logger
from app.schemas.ingestion import PriceData

logger = get_logger(__name__)

# Seuil de divergence acceptable entre sources
PRICE_DIVERGENCE_THRESHOLD = Decimal("0.01")  # 1%


@dataclass
class CrossValidationReport:
    """Résultat de la validation croisée."""

    primary_count: int
    secondary_count: int
    matched_tickers: list[str]
    divergent_tickers: list[tuple[str, Decimal]]  # (ticker, écart relatif)
    only_in_primary: list[str]
    only_in_secondary: list[str]

    @property
    def has_critical_divergence(self) -> bool:
        """True si plus de 10% des tickers divergent → problème de source probable."""
        if not self.matched_tickers:
            return False
        ratio = len(self.divergent_tickers) / len(self.matched_tickers)
        return ratio > 0.10


def cross_validate(
    primary: list[PriceData],
    secondary: list[PriceData],
) -> CrossValidationReport:
    """Compare deux jeux de prix par ticker.

    Args:
        primary: prix source primaire (BRVM officiel)
        secondary: prix source secondaire (Sika)

    Returns:
        Rapport listant divergences et tickers manquants.
    """
    primary_by_ticker = {p.ticker: p for p in primary}
    secondary_by_ticker = {p.ticker: p for p in secondary}

    common = set(primary_by_ticker.keys()) & set(secondary_by_ticker.keys())
    only_primary = sorted(set(primary_by_ticker.keys()) - common)
    only_secondary = sorted(set(secondary_by_ticker.keys()) - common)

    matched: list[str] = []
    divergent: list[tuple[str, Decimal]] = []

    for ticker in sorted(common):
        p1 = primary_by_ticker[ticker]
        p2 = secondary_by_ticker[ticker]
        if p1.close_price == 0:
            continue
        relative_diff = abs(p1.close_price - p2.close_price) / p1.close_price
        if relative_diff > PRICE_DIVERGENCE_THRESHOLD:
            divergent.append((ticker, relative_diff))
            logger.warning(
                "price_divergence",
                ticker=ticker,
                primary_price=str(p1.close_price),
                secondary_price=str(p2.close_price),
                relative_diff_pct=f"{relative_diff * 100:.2f}",
            )
        else:
            matched.append(ticker)

    report = CrossValidationReport(
        primary_count=len(primary),
        secondary_count=len(secondary),
        matched_tickers=matched,
        divergent_tickers=divergent,
        only_in_primary=only_primary,
        only_in_secondary=only_secondary,
    )

    if report.has_critical_divergence:
        logger.error(
            "cross_validation_critical",
            divergent_count=len(divergent),
            matched_count=len(matched),
            divergent_pct=f"{len(divergent) / len(matched) * 100:.1f}",
        )
    else:
        logger.info(
            "cross_validation_ok",
            matched=len(matched),
            divergent=len(divergent),
            only_primary=len(only_primary),
            only_secondary=len(only_secondary),
        )

    return report
