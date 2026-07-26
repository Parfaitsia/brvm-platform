"""Genere les predictions et signaux du jour, et les PERSISTE en base.

A lancer chaque jour apres le scraping. Les predictions archivees permettent
de mesurer a posteriori la performance reelle du systeme (paper trading).

Usage :
    python scripts/generate_signals.py
    python scripts/generate_signals.py --date 2026-07-23   # rejouer une date
"""

import argparse
import asyncio
import json
from datetime import date, datetime
from pathlib import Path

import joblib
import pandas as pd
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.ml.features.matrix import FEATURE_VERSION, build_feature_matrix, compute_feature_hash
from app.ml.dataset import FEATURE_COLUMNS, HORIZONS, is_liquid_enough
from app.ml.strategy import (
    CONFIG,
    STRATEGY_VERSION,
    build_rationale,
    compute_position_size,
    compute_stop_loss,
    decide_action,
)

configure_logging()
logger = get_logger("generate_signals")

MODELS_DIR = Path("models")
MODEL_NAME = "xgboost"


async def load_ohlcv(session, ticker: str) -> pd.DataFrame:
    rows = (
        await session.execute(
            text("""
                SELECT p.trade_date, p.open_price, p.high_price, p.low_price,
                       p.close_price, p.volume
                FROM prices p JOIN companies c ON c.id = p.company_id
                WHERE c.ticker = :t
                ORDER BY p.trade_date
            """),
            {"t": ticker},
        )
    ).all()
    df = pd.DataFrame(
        rows, columns=["trade_date", "open", "high", "low", "close", "volume"]
    )
    if df.empty:
        return df
    for c in ("open", "high", "low", "close"):
        df[c] = df[c].astype(float)
    df["volume"] = df["volume"].fillna(0).astype(float)
    return df


def load_models() -> dict:
    models = {}
    for h in HORIZONS:
        path = MODELS_DIR / f"xgb_{h}.joblib"
        if path.exists():
            models[h] = joblib.load(path)
        else:
            logger.warning("model_missing", horizon=h, path=str(path))
    return models


async def main(as_of: date | None) -> None:
    models = load_models()
    if not models:
        print("Aucun modele trouve dans models/. Lance d'abord :")
        print("  python scripts/predict_today.py")
        return

    async with db_session() as session:
        tickers = (
            await session.execute(text("SELECT ticker FROM companies ORDER BY ticker"))
        ).scalars().all()

    rows_pred: list[dict] = []
    skipped: list[str] = []

    for ticker in tickers:
        async with db_session() as session:
            df = await load_ohlcv(session, ticker)
        if df.empty:
            skipped.append(ticker)
            continue

        # Meme filtre de liquidite que l'entrainement
        liquid, _ = is_liquid_enough(df)
        if not liquid:
            skipped.append(ticker)
            continue

        if as_of is not None:
            df = df[df["trade_date"] <= as_of]
            if df.empty:
                skipped.append(ticker)
                continue

        feats = build_feature_matrix(df, with_garch=False)

        # Encodage des regimes en numerique (identique a build_ticker_dataset).
        # build_feature_matrix sort regime_trend / regime_vol en texte ; les
        # modeles attendent les versions _enc.
        feats["regime_trend_enc"] = feats["regime_trend"].map(
            {"BEAR": 0, "SIDEWAYS": 1, "BULL": 2}
        )
        feats["regime_vol_enc"] = feats["regime_vol"].map(
            {"LOW_VOL": 0, "HIGH_VOL": 1}
        )

        last = feats.iloc[-1]
        missing = [col for col in FEATURE_COLUMNS if col not in feats.columns]
        if missing:
            raise RuntimeError(f"Colonnes de features manquantes : {missing}")
        if last[FEATURE_COLUMNS].isna().any():
            skipped.append(ticker)
            continue

        X = pd.DataFrame([last[FEATURE_COLUMNS].values], columns=FEATURE_COLUMNS).astype(
            "float32"
        )
        fhash = compute_feature_hash(last, FEATURE_COLUMNS)

        entry = {
            "ticker": ticker,
            "as_of_date": last["trade_date"],
            "close": float(last["close"]),
            "atr": float(last["atr_14"]) if pd.notna(last.get("atr_14")) else None,
            "rsi": float(last["rsi_14"]) if pd.notna(last.get("rsi_14")) else None,
            "regime": last.get("regime_trend"),
            "feature_hash": fhash,
            "probas": {},
        }
        for h, bundle in models.items():
            proba = bundle["model"].predict_proba(X)[0]
            entry["probas"][h] = {
                "p_down": float(proba[0]),
                "p_flat": float(proba[1]),
                "p_up": float(proba[2]),
            }
        rows_pred.append(entry)

    if not rows_pred:
        print("Aucune prediction generee.")
        await close_db()
        return

    ref = CONFIG["horizon"]
    n_pred = 0
    n_buy = 0

    async with db_session() as session:
        # Purge des signaux existants pour cette date + version (idempotence)
        dates = {r["as_of_date"] for r in rows_pred}
        for d in dates:
            await session.execute(
                text("""
                    DELETE FROM signals
                    WHERE as_of_date = :d AND model_version = :v
                """),
                {"d": d, "v": STRATEGY_VERSION},
            )

        for r in rows_pred:
            cid = (
                await session.execute(
                    text("SELECT id FROM companies WHERE ticker = :t"),
                    {"t": r["ticker"]},
                )
            ).scalar()
            if cid is None:
                continue

            # --- predictions (une ligne par horizon) ---
            for h, p in r["probas"].items():
                await session.execute(
                    text("""
                        INSERT INTO predictions
                            (company_id, as_of_date, horizon_days, model_name,
                             model_version, probability_up, feature_hash, raw_output)
                        VALUES
                            (:cid, :d, :hd, :mn, :mv, :pup, :fh, CAST(:raw AS jsonb))
                        ON CONFLICT (company_id, as_of_date, model_name,
                                     model_version, horizon_days)
                        DO UPDATE SET
                            probability_up = EXCLUDED.probability_up,
                            feature_hash = EXCLUDED.feature_hash,
                            raw_output = EXCLUDED.raw_output
                    """),
                    {
                        "cid": cid,
                        "d": r["as_of_date"],
                        "hd": HORIZONS[h]["days"],
                        "mn": MODEL_NAME,
                        "mv": FEATURE_VERSION,
                        "pup": round(p["p_up"], 4),
                        "fh": r["feature_hash"],
                        "raw": json.dumps(p),
                    },
                )
                n_pred += 1

            # --- signal (horizon de reference uniquement) ---
            pr = r["probas"].get(ref)
            if pr is None:
                continue
            action = decide_action(pr["p_up"], pr["p_down"])
            stop = compute_stop_loss(r["close"], r["atr"])
            rationale = build_rationale(
                r["ticker"], pr["p_up"], pr["p_down"], r["close"], stop,
                r["rsi"], str(r["regime"]) if r["regime"] else None,
            )
            await session.execute(
                text("""
                    INSERT INTO signals
                        (company_id, as_of_date, action, horizon_days,
                         probability_up, confidence_score, entry_price,
                         stop_loss, position_size_pct, rationale,
                         feature_hash, model_version, is_published)
                    VALUES
                        (:cid, :d, CAST(:act AS signal_action), :hd, :pup, :conf,
                         :entry, :stop, :size, :rat, :fh, :mv, TRUE)
                """),
                {
                    "cid": cid,
                    "d": r["as_of_date"],
                    "act": action,
                    "hd": CONFIG["horizon_days"],
                    "pup": round(pr["p_up"], 4),
                    "conf": round(pr["p_up"], 4),
                    "entry": r["close"],
                    "stop": stop if action == "BUY" else None,
                    "size": compute_position_size() if action == "BUY" else None,
                    "rat": rationale,
                    "fh": r["feature_hash"],
                    "mv": STRATEGY_VERSION,
                },
            )
            if action == "BUY":
                n_buy += 1

    ref_date = max(r["as_of_date"] for r in rows_pred)
    print(f"\n{'='*72}")
    print(f"  SIGNAUX DU {ref_date} — strategie {STRATEGY_VERSION}")
    print(f"{'='*72}")
    print(f"  Tickers analyses : {len(rows_pred)} (ignores : {len(skipped)})")
    print(f"  Predictions persistees : {n_pred}")
    print(f"  Signaux ACHAT : {n_buy}\n")

    buys = sorted(
        (r for r in rows_pred if decide_action(
            r["probas"][ref]["p_up"], r["probas"][ref]["p_down"]) == "BUY"),
        key=lambda r: r["probas"][ref]["p_up"], reverse=True,
    )
    if buys:
        print(f"  {'TICKER':<8}{'COURS':>9}{'P(UP)':>8}{'STOP':>10}  REGIME")
        print(f"  {'-'*50}")
        for r in buys:
            stop = compute_stop_loss(r["close"], r["atr"])
            print(f"  {r['ticker']:<8}{r['close']:>9,.0f}"
                  f"{r['probas'][ref]['p_up']*100:>7.0f}%{stop:>10,.0f}  {r['regime']}")
    else:
        print("  Aucun signal d'achat aujourd'hui (aucune conviction >= "
              f"{CONFIG['threshold_up']:.0%}).")

    print(f"\n  Signaux archives en base. Verifier :")
    print('  docker compose exec postgres psql -U brvm -d brvm -c '
          '"SELECT c.ticker, s.as_of_date, s.action, s.probability_up, s.stop_loss '
          'FROM signals s JOIN companies c ON c.id=s.company_id '
          "WHERE s.action='BUY' ORDER BY s.probability_up DESC;\"")

    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="Rejouer a une date donnee (YYYY-MM-DD)")
    args = parser.parse_args()
    d = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else None
    asyncio.run(main(d))