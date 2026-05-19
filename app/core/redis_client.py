"""Client Redis async (cache, rate limit, pub/sub)."""

from __future__ import annotations

from redis import asyncio as aioredis

from app.core.config import get_settings

_redis: aioredis.Redis | None = None


def get_redis() -> aioredis.Redis:
    """Singleton Redis async."""
    global _redis
    if _redis is None:
        settings = get_settings()
        _redis = aioredis.from_url(
            str(settings.REDIS_URL),
            decode_responses=True,
            health_check_interval=30,
        )
    return _redis


async def close_redis() -> None:
    """À appeler au shutdown."""
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None
