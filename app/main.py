"""Point d'entrée FastAPI — application BRVM Platform."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    explanations,
    manual_portfolio,
    market,
    news,
    portfolio,
    signals,
    status,
    ui,
)
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.database import close_db
from app.core.logging import configure_logging, get_logger
from app.core.redis_client import close_redis

# Configuration logging dès l'import
configure_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Hooks startup / shutdown."""
    settings = get_settings()
    settings.check_production_config()
    logger.info(
        "app_startup",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.ENVIRONMENT,
    )
    yield
    logger.info("app_shutdown_begin")
    await close_db()
    await close_redis()
    logger.info("app_shutdown_complete")


def create_app() -> FastAPI:
    """Application factory."""
    settings = get_settings()

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        debug=settings.DEBUG,
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
        openapi_url="/openapi.json" if not settings.is_production else None,
        lifespan=lifespan,
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Routes v1 (health, etc.)
    app.include_router(api_router, prefix=settings.API_PREFIX)

    # Routes metier — les prefixes sont declares dans chaque router
    app.include_router(market.router)
    app.include_router(signals.router)
    app.include_router(explanations.router)
    app.include_router(portfolio.router)
    app.include_router(news.router)
    # Ecriture en base : ne jamais exposer cette API au-dela de localhost,
    # elle n'a aucune authentification.
    app.include_router(manual_portfolio.router)
    app.include_router(status.router)

    # Interface web
    app.include_router(ui.router)

    # Endpoint racine
    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "name": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "dashboard": "/dashboard",
            "docs": "/docs" if not settings.is_production else "unavailable",
            "disclaimer": (
                "Cette plateforme fournit des aides à la décision, pas des conseils "
                "en investissement. L'investissement sur la BRVM comporte un risque "
                "de perte en capital."
            ),
        }

    return app


app = create_app()