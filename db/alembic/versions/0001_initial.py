"""initial schema — applique db/schema.sql

Revision ID: 0001_initial
Revises:
Create Date: 2026-01-15 00:00:00.000000

Stratégie :
- La source de vérité du schéma initial est `db/schema.sql`.
- Cette migration l'exécute via op.execute() pour rester cohérente.
- Les évolutions futures passent par des migrations Alembic classiques.
"""
from __future__ import annotations

from pathlib import Path

from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels = None
depends_on = None


SCHEMA_FILE = Path(__file__).parent.parent.parent / "schema.sql"


def upgrade() -> None:
    """Charge et exécute db/schema.sql en bloc."""
    if not SCHEMA_FILE.exists():
        raise FileNotFoundError(f"Schema SQL introuvable : {SCHEMA_FILE}")

    sql = SCHEMA_FILE.read_text(encoding="utf-8")

    # Exécute en mode "raw" : psycopg/asyncpg n'aiment pas le multi-statement
    # par défaut, mais op.execute via Alembic le supporte si on passe par
    # exec_driver_sql sur la connection.
    connection = op.get_bind()
    connection.exec_driver_sql(sql)


def downgrade() -> None:
    """Drop toutes les tables — destructif, à n'utiliser qu'en dev."""
    # Ordre inverse des FK (les vues/triggers tombent avec leurs tables)
    tables = [
        "audit_logs",
        "portfolio_positions",
        "portfolios",
        "watchlist_items",
        "watchlists",
        "users",
        "price_movement_explanations",
        "risk_events",
        "model_metrics",
        "backtests",
        "management_scores",
        "signals",
        "predictions",
        "features",
        "macro_indicators",
        "news",
        "fundamentals",
        "corporate_actions",
        "dividends",
        "prices",
        "companies",
    ]
    for table in tables:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")

    op.execute("DROP TYPE IF EXISTS risk_event_severity")
    op.execute("DROP TYPE IF EXISTS corporate_action_type")
    op.execute("DROP TYPE IF EXISTS data_source")
    op.execute("DROP TYPE IF EXISTS market_regime")
    op.execute("DROP TYPE IF EXISTS signal_action")
    op.execute("DROP FUNCTION IF EXISTS trg_set_updated_at()")
