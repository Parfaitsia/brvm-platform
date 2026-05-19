"""Tests d'intégration nécessitant DB + Redis disponibles.

Lancement :
    docker compose up -d postgres redis
    pytest tests/integration -m integration
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.integration
async def test_readiness_probe_when_services_up(client: AsyncClient) -> None:
    """Avec DB + Redis up, readiness retourne ok sur tous les checks."""
    response = await client.get("/api/v1/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "ok"
