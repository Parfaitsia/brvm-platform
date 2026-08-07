"""Compare la strategie ML a trois approches alternatives.

Toutes passent par LE MEME simulateur : memes frais, meme execution a J+1,
meme stop a cliquet, meme nombre de lignes. Seule la selection des titres
change. C'est la seule facon de savoir ce que la prediction apporte
reellement.

Usage :
    python scripts/compare_strategies.py
    python scripts/compare_strategies.py --only momentum,aveugle
"""

import argparse
from pathlib import Path

import pandas as pd

from app.ml.backtest import (
    BacktestParams,
    compute_metrics,
    generate_oos_predictions,
    simulate_portfolio,
)
from app.ml.dataset import FEATURE_COLUMNS
from app.ml.strategy import CONFIG
from app.services.alt_strategies import STRATEGIES

DATASET = Path("data/ml_dataset.parquet")


def build_params() -> BacktestParams:
    """Parametres identiques pour toutes les strategies."""
    return BacktestParams(
        threshold_up=CONFIG["threshold_up"],
        holding_days=CONFIG["holding_days"],
        fee_rate=CONFIG["fee_rate"],
        max_positions=CONFIG["max_positions"],
        stop_mode="trailing",
        stop_atr_mult=CONFIG["stop_atr_mult"],
        min_stop_pct=CONFIG["min_stop_pct"],
        cooldown_days=CONFIG["cooldown_days"],
        exit_mode=CONFIG.get("exit_mode", "ratchet"),
    )


def run_one(name: str, candidates: pd.DataFrame, prices, atr, params) -> dict:
    """Simule une strategie et calcule ses metriques.

    simulate_portfolio() renvoie les statistiques d'EXECUTION (candidats
    retenus, bloques faute de place...) ; les metriques de PERFORMANCE se
    calculent ensuite avec compute_metrics().
    """
    if candidates.empty:
        return {"name": name, "error": "aucun candidat"}

    trades, equity, exec_stats = simulate_portfolio(
        candidates, prices, params, atr=atr
    )
    if not trades:
        return {"name": name, "error": "aucun trade execute"}

    start = min(t.entry_date for t in trades)
    end = max(t.exit_date for t in trades)
    metrics = compute_metrics(trades, equity, params, prices, start, end)
    metrics["name"] = name
    metrics["blocked_by_slots"] = exec_stats.get("blocked_by_slots", 0)
    metrics["candidates"] = exec_stats.get("candidates", len(candidates))
    return metrics


def main(only: list[str] | None) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])

    prices = full[["ticker", "trade_date", "close"]].copy()
    volumes = (
        full[["ticker", "trade_date", "volume"]].copy()
        if "volume" in full.columns else None
    )
    atr = (
        full[["ticker", "trade_date", "atr_14"]].copy()
        if "atr_14" in full.columns else None
    )
    params = build_params()

    print(f"\n  {len(full):,} lignes, {full['ticker'].nunique()} tickers")
    print(f"  Parametres communs : stop {params.exit_mode} "
          f"(plancher {params.min_stop_pct:.0%}), detention "
          f"{params.holding_days} seances, frais {params.fee_rate:.0%}, "
          f"{params.max_positions} lignes\n")

    results = []

    # --- Strategie ML de reference ---
    if not only or "ml" in only:
        print("  [ML] generation des predictions out-of-sample (~3 min)...")
        label_col = "label_90d"
        mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
        subset = full[mask]
        oos = generate_oos_predictions(
            subset[FEATURE_COLUMNS].astype("float32"),
            subset[label_col].astype("int8"),
            subset[["ticker", "trade_date"]],
            horizon="90d",
        )
        r = run_one("ML (modele actuel)", oos, prices, atr, params)
        r["source"] = f"XGBoost, seuil {params.threshold_up:.0%}"
        results.append(r)
        print(f"       {r.get('n_trades', 0)} trades\n")

    # --- Strategies alternatives ---
    # Le seuil est neutralise : ces strategies ne produisent pas de
    # probabilites, leur score sert seulement a departager les candidats
    # d'une meme journee.
    alt_params = build_params()
    alt_params.threshold_up = 0.0

    for key, conf in STRATEGIES.items():
        if only and key not in only:
            continue
        print(f"  [{key}] {conf['label']}...")
        kwargs = {"volumes": volumes} if key == "aveugle" else {}
        candidates = conf["builder"](prices, **kwargs)
        r = run_one(conf["label"], candidates, prices, atr, alt_params)
        r["source"] = conf["source"]
        results.append(r)
        print(f"       {len(candidates)} signaux -> {r.get('n_trades', 0)} trades\n")

    # --- Rapport ---
    valid = [r for r in results if "error" not in r]
    if not valid:
        print("  Aucune strategie n'a produit de trade.")
        return

    print(f"{'='*84}")
    print(f"  COMPARAISON DES STRATEGIES")
    print(f"{'='*84}")
    print(f"  {'STRATEGIE':<34}{'CAGR':>8}{'ALPHA':>9}{'TRADES':>8}"
          f"{'REUSSITE':>10}{'MOY/TR':>9}{'PIRE':>8}")
    print(f"  {'-'*80}")
    for r in sorted(valid, key=lambda x: x.get("cagr", -99), reverse=True):
        print(f"  {r['name'][:33]:<34}"
              f"{r['cagr']*100:>7.1f}%"
              f"{r['alpha_vs_benchmark']*100:>+8.1f}"
              f"{r['n_trades']:>8}"
              f"{r['win_rate']*100:>9.1f}%"
              f"{r['avg_trade_return']*100:>+8.1f}%"
              f"{r['worst_trade']*100:>7.1f}%")
    bench = valid[0].get("benchmark_cagr")
    if bench is not None:
        print(f"  {'buy & hold (reference)':<34}{bench*100:>7.1f}%")

    print(f"\n  {'STRATEGIE':<34}{'SIGNAUX':>9}{'RETENUS':>9}"
          f"{'ECARTES (place)':>17}")
    print(f"  {'-'*80}")
    for r in valid:
        print(f"  {r['name'][:33]:<34}{r.get('candidates', 0):>9}"
              f"{r['n_trades']:>9}{r.get('blocked_by_slots', 0):>17}")

    print(f"\n  ORIGINE DE CHAQUE APPROCHE")
    print(f"  {'-'*80}")
    for r in valid:
        print(f"  {r['name'][:33]:<34}{r.get('source', '')}")

    # --- Lecture ---
    ml = next((r for r in valid if r["name"].startswith("ML")), None)
    blind = next((r for r in valid if "Aveugle" in r["name"]), None)

    print(f"\n  LECTURE")
    print(f"  {'-'*80}")
    if ml and blind:
        gap = (ml["cagr"] - blind["cagr"]) * 100
        print(f"  Le modele contre la selection aveugle : {gap:+.1f} point(s)")
        print(f"  de rendement annuel.")
        if gap < 1.0:
            print(f"  L'ecart est faible : la performance vient surtout de la")
            print(f"  regle de SORTIE, pas de la prediction. Il serait plus")
            print(f"  rentable de travailler la sortie que le modele.")
        else:
            print(f"  Le modele apporte une selection meilleure que le hasard.")
    print(f"\n  Toutes ces strategies partagent le meme simulateur et les memes")
    print(f"  regles d'execution : l'ecart mesure la SELECTION, rien d'autre.")
    print(f"\n  RESERVE : ces resultats portent sur la meme periode que celle")
    print(f"  ayant servi a mettre au point la strategie ML. Le biais de")
    print(f"  selection joue en sa faveur. Les strategies alternatives, elles,")
    print(f"  n'ont ete ajustees sur rien : leurs parametres sont ceux publies")
    print(f"  par leurs auteurs.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="ml,momentum,tortues,aveugle")
    args = parser.parse_args()
    only = [s.strip() for s in args.only.split(",")] if args.only else None
    main(only)
