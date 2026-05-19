"""Base abstraite des scrapers.

Fournit :
- rotation user-agent
- retry exponentiel via tenacity
- logging structuré uniforme
- comptage des résultats
- contrat strict (PriceData / NewsItem) en sortie
"""

from __future__ import annotations

import abc
import random
from datetime import UTC, datetime
from typing import TypeVar

from tenacity import (
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.logging import get_logger
from app.schemas.ingestion import DataSource, IngestionResult

logger = get_logger(__name__)

T = TypeVar("T")


# Liste de user-agents réalistes — rotation aléatoire pour ne pas se faire blacklister
USER_AGENTS: list[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) " "Gecko/20100101 Firefox/131.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6_1) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.6 Safari/605.1.15",
]


class ScraperError(Exception):
    """Erreur générique de scraping (retryable)."""


class ParseError(Exception):
    """Erreur de parsing (non-retryable, problème structurel)."""


def random_user_agent() -> str:
    """Retourne un UA au hasard."""
    return random.choice(USER_AGENTS)  # noqa: S311  # pas de besoin crypto ici


# Décorateur retry partagé : 3 tentatives, backoff exponentiel 2s → 8s
with_retry = retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type(ScraperError),
    reraise=True,
)


class BaseScraper(abc.ABC):
    """Classe mère de tous les scrapers."""

    source: DataSource

    def __init__(self, timeout_seconds: int = 30) -> None:
        self.timeout_seconds = timeout_seconds
        self._log = logger.bind(scraper=self.__class__.__name__, source=self.source.value)

    @abc.abstractmethod
    async def fetch(self) -> list:
        """Implémentation spécifique : retourne une liste de PriceData / NewsItem."""

    async def run(self) -> IngestionResult:
        """Exécution complète avec mesure et reporting."""
        started_at = datetime.now(UTC)
        items: list = []
        errors: list[str] = []

        self._log.info("scraper_start")

        try:
            items = await self.fetch()
        except RetryError as exc:
            errors.append(f"Retry épuisé : {exc.last_attempt.exception()}")
            self._log.error("scraper_retry_exhausted", error=str(exc))
        except ParseError as exc:
            errors.append(f"Parse error : {exc}")
            self._log.error("scraper_parse_error", error=str(exc))
        except Exception as exc:
            errors.append(f"Erreur inattendue : {exc}")
            self._log.exception("scraper_unexpected_error")

        finished_at = datetime.now(UTC)
        result = IngestionResult(
            source=self.source,
            started_at=started_at,
            finished_at=finished_at,
            items_fetched=len(items),
            items_validated=len(items),  # validés via Pydantic en .fetch()
            items_inserted=0,  # rempli par le repository après run
            items_rejected=0,
            errors=errors,
        )

        self._log.info(
            "scraper_finished",
            items=len(items),
            duration_s=round(result.duration_seconds, 2),
            errors=len(errors),
        )
        return result
