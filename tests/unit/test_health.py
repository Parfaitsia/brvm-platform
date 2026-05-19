"""Tests basiques de l'endpoint /health."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.unit
async def test_root_returns_disclaimer(client: AsyncClient) -> None:
    """L'endpoint racine doit toujours afficher le disclaimer perte capital."""
    response = await client.get("/")
    assert response.status_code == 200
    body = response.json()
    assert "disclaimer" in body
    assert "perte en capital" in body["disclaimer"].lower()


@pytest.mark.unit
async def test_health_endpoint(client: AsyncClient) -> None:
    """/health doit retourner 200 avec un payload minimal."""
    response = await client.get("/api/v1/health")
    assert response.status_code == 200

    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == "BRVM Platform"
    assert "version" in body
    assert "timestamp" in body


@pytest.mark.unit
async def test_health_response_schema(client: AsyncClient) -> None:
    """Le schéma de réponse doit contenir tous les champs requis."""
    response = await client.get("/api/v1/health")
    body = response.json()
    expected_keys = {"status", "app", "version", "environment", "timestamp"}
    assert expected_keys.issubset(body.keys())
