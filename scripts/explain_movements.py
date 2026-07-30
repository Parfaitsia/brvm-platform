"""Explique les mouvements de prix notables de la derniere seance.

Collecte les preuves en SQL, applique les regles d'analyse, et archive
le resultat dans price_movement_explanations.

Usage :
    python scripts/explain_movements.py
    python scripts/explain_movements.py --date 2026-07-24
    python scripts/explain_movements.py --ticker SNTS --all
    python scripts/explain_movements.py --llm          # reformulation Groq
"""

import argparse
import asyncio
import json
from datetime import datetime

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging
from app.services.explanations import (
    GROQ_MODEL,
    NEWS_WINDOW_DAYS,
    SECTORS,
    SIGNIFICANT_MOVE_PCT,
    Evidence,
    analyse,
    enrich_with_llm,
)

configure_logging()



async def collect_evidence(session, trade_date, only_ticker, include_all):
    """Retourne la liste des Evidence pour la seance demandee."""
    # Variations du jour pour tout l'univers
    rows = (
        await session.execute(
            text("""
                WITH d AS (
                    SELECT p.company_id, c.ticker, p.close_price, p.volume,
                           LAG(p.close_price) OVER (
                               PARTITION BY p.company_id ORDER BY p.trade_date
                           ) AS prev_close,
                           p.trade_date
                    FROM prices p JOIN companies c ON c.id = p.company_id
                    WHERE p.trade_date <= :d
                )
                SELECT company_id, ticker, close_price, prev_close, volume
                FROM d
                WHERE trade_date = :d AND prev_close IS NOT NULL AND prev_close > 0
            """),
            {"d": trade_date},
        )
    ).all()
    if not rows:
        return []

    universe = []
    for cid, ticker, close, prev, vol in rows:
        universe.append({
            "company_id": cid, "ticker": ticker,
            "close": float(close), "prev": float(prev),
            "volume": int(vol or 0),
            "change": float(close) / float(prev) - 1,
        })

    # Agregats de marche
    changes = [u["change"] for u in universe]
    market_avg = sum(changes) / len(changes)
    market_up = sum(1 for c in changes if c > 0) / len(changes)

    # Agregats sectoriels
    by_sector: dict[str, list[dict]] = {}
    for u in universe:
        sec = SECTORS.get(u["ticker"])
        u["sector"] = sec
        if sec:
            by_sector.setdefault(sec, []).append(u)

    evidences = []
    for u in universe:
        if only_ticker and u["ticker"] != only_ticker:
            continue
        if not include_all and abs(u["change"]) < SIGNIFICANT_MOVE_PCT:
            continue

        # Mediane de volume 30 seances
        med = (
            await session.execute(
                text("""
                    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY volume)
                    FROM (
                        SELECT volume FROM prices
                        WHERE company_id = :cid AND trade_date < :d
                        ORDER BY trade_date DESC LIMIT 30
                    ) t
                """),
                {"cid": u["company_id"], "d": trade_date},
            )
        ).scalar()
        med = float(med or 0)

        # Secteur hors le titre lui-meme
        peers = [p for p in by_sector.get(u["sector"] or "", []) if p["ticker"] != u["ticker"]]
        sec_avg = (sum(p["change"] for p in peers) / len(peers)) if peers else None

        # Publications recentes rattachees au titre
        news_rows = (
            await session.execute(
                text("""
                    SELECT n.published_at::date, n.title, n.sentiment_label
                    FROM news n
                    WHERE n.company_id = :cid
                      AND n.published_at::date
                          BETWEEN CAST(:d AS date) - CAST(:w AS integer)
                              AND CAST(:d AS date)
                    ORDER BY n.published_at DESC
                    LIMIT 5
                """),
                {"cid": u["company_id"], "d": trade_date, "w": NEWS_WINDOW_DAYS},
            )
        ).all()
        news = [
            {"date": r[0].strftime("%d/%m/%Y"), "title": r[1], "tone": r[2]}
            for r in news_rows
        ]

        # Dividende proche
        div = (
            await session.execute(
                text("""
                    SELECT ex_dividend_date, amount_per_share
                    FROM dividends
                    WHERE company_id = :cid
                      AND ex_dividend_date
                          BETWEEN CAST(:d AS date) - 10
                              AND CAST(:d AS date) + 10
                    ORDER BY ABS(ex_dividend_date - CAST(:d AS date))
                    LIMIT 1
                """),
                {"cid": u["company_id"], "d": trade_date},
            )
        ).first()

        evidences.append(Evidence(
            ticker=u["ticker"],
            trade_date=trade_date,
            close=u["close"],
            previous_close=u["prev"],
            change_pct=u["change"],
            volume=u["volume"],
            median_volume_30d=med,
            volume_ratio=(u["volume"] / med) if med > 0 else 0.0,
            market_avg_change_pct=market_avg,
            market_up_ratio=market_up,
            sector=u["sector"],
            sector_avg_change_pct=sec_avg,
            sector_peers=len(peers),
            dividend_ex_date=div[0] if div else None,
            dividend_amount=float(div[1]) if div else None,
            news=news,
        ))
    return evidences


async def main(args) -> None:
    async with db_session() as session:
        if args.date:
            trade_date = datetime.strptime(args.date, "%Y-%m-%d").date()
        else:
            trade_date = (
                await session.execute(text("SELECT MAX(trade_date) FROM prices"))
            ).scalar()

        evidences = await collect_evidence(
            session, trade_date,
            args.ticker.upper() if args.ticker else None,
            args.all,
        )

    if not evidences:
        print(f"\nAucun mouvement notable (>= {SIGNIFICANT_MOVE_PCT:.0%}) "
              f"le {trade_date}.")
        print("Utiliser --all pour analyser tous les titres.")
        await close_db()
        return

    explanations = []
    for ev in evidences:
        expl = analyse(ev)
        if args.llm:
            expl = enrich_with_llm(expl, ev)
        explanations.append((ev, expl))

    explanations.sort(key=lambda x: abs(x[1].change_pct), reverse=True)

    print(f"\n{'='*74}")
    print(f"  MOUVEMENTS EXPLIQUES — seance du {trade_date}")
    print(f"{'='*74}")
    for ev, e in explanations:
        print(f"\n  [{e.confidence:<7}] {e.ticker}  {e.change_pct*100:+.2f}%"
              f"   ({e.primary_cause})")
        for line in _wrap(e.text, 70):
            print(f"      {line}")

    # Archivage
    async with db_session() as session:
        for ev, e in explanations:
            cid = (
                await session.execute(
                    text("SELECT id FROM companies WHERE ticker = :t"),
                    {"t": e.ticker},
                )
            ).scalar()
            if cid is None:
                continue
            factors = json.dumps({
                "evidence_used": e.evidence_used,
                "volume_ratio": round(ev.volume_ratio, 2),
                "median_volume_30d": round(ev.median_volume_30d, 1),
                "market_up_ratio": round(ev.market_up_ratio, 3),
                "sector": ev.sector,
                "sector_peers": ev.sector_peers,
                "dividend_ex_date": (
                    ev.dividend_ex_date.isoformat() if ev.dividend_ex_date else None
                ),
            })
            await session.execute(
                text("""
                    INSERT INTO price_movement_explanations
                        (company_id, trade_date, return_pct, volume,
                         significance_score, movement_type,
                         sector_move_pct, market_move_pct,
                         confidence_level, explanation_fr,
                         explanation_factors, llm_model)
                    VALUES
                        (:cid, :d, :ret, :vol, :sig, :mtype,
                         :sec, :mkt, :conf, :txt,
                         CAST(:factors AS jsonb), :llm)
                    ON CONFLICT (company_id, trade_date) DO UPDATE SET
                        return_pct = EXCLUDED.return_pct,
                        volume = EXCLUDED.volume,
                        significance_score = EXCLUDED.significance_score,
                        movement_type = EXCLUDED.movement_type,
                        sector_move_pct = EXCLUDED.sector_move_pct,
                        market_move_pct = EXCLUDED.market_move_pct,
                        confidence_level = EXCLUDED.confidence_level,
                        explanation_fr = EXCLUDED.explanation_fr,
                        explanation_factors = EXCLUDED.explanation_factors,
                        llm_model = EXCLUDED.llm_model,
                        generated_at = NOW()
                """),
                {
                    "cid": cid,
                    "d": e.trade_date,
                    "ret": round(e.change_pct, 4),
                    "vol": ev.volume,
                    # significance = ampleur du mouvement en points de pourcentage
                    "sig": round(abs(e.change_pct) * 100, 4),
                    "mtype": e.primary_cause[:30],
                    "sec": (
                        round(ev.sector_avg_change_pct, 4)
                        if ev.sector_avg_change_pct is not None else None
                    ),
                    "mkt": round(ev.market_avg_change_pct, 4),
                    "conf": e.confidence,
                    "txt": e.text,
                    "factors": factors,
                    "llm": GROQ_MODEL if "llm" in e.evidence_used else None,
                },
            )

    counts: dict[str, int] = {}
    for _, e in explanations:
        counts[e.confidence] = counts.get(e.confidence, 0) + 1
    print(f"\n  {'-'*70}")
    print(f"  {len(explanations)} mouvement(s) analyse(s) et archive(s) : "
          + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if not args.llm:
        print("  (mode regles ; --llm pour une reformulation Groq)")

    await close_db()


def _wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="Seance a analyser (YYYY-MM-DD)")
    parser.add_argument("--ticker", help="Limiter a un titre")
    parser.add_argument("--all", action="store_true",
                        help="Analyser tous les titres, pas seulement les mouvements notables")
    parser.add_argument("--llm", action="store_true",
                        help="Reformuler via Groq (necessite GROQ_API_KEY)")
    asyncio.run(main(parser.parse_args()))