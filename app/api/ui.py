"""Sert le tableau de bord (fichier statique unique)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["ui"])

DASHBOARD = Path(__file__).resolve().parent.parent / "static" / "dashboard.html"


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
async def dashboard() -> HTMLResponse:
    """Tableau de bord : cote du jour, convictions, mouvements expliques."""
    if not DASHBOARD.exists():
        raise HTTPException(500, f"Fichier introuvable : {DASHBOARD}")
    return HTMLResponse(DASHBOARD.read_text(encoding="utf-8"))
