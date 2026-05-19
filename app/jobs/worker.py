"""Point d'entrée du worker Prefect.

En production, on créera des deployments Prefect via :
    prefect deployment build app/jobs/daily_ingestion.py:daily_ingestion_flow \\
        --name daily-ingestion-prod \\
        --cron "15 18 * * 1-5"

En dev, ce module peut être lancé directement pour tester :
    python -m app.jobs.worker
"""

from __future__ import annotations

import asyncio

from app.core.logging import configure_logging, get_logger
from app.jobs.daily_ingestion import daily_ingestion_flow

configure_logging()
logger = get_logger(__name__)


async def main() -> None:
    """Run unique du flow pour validation locale."""
    logger.info("worker_started")
    result = await daily_ingestion_flow()
    logger.info("worker_run_done", result=result)


if __name__ == "__main__":
    asyncio.run(main())
