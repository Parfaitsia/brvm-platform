"""Backtest complet de la strategie sur predictions out-of-sample.

Usage :
    python scripts/run_backtest.py
    python scripts/run_backtest.py --horizon 90d --threshold 0.65 --hold 90
    python scripts/run_backtest.py --fee 0.012 --max-pos 5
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
from app.ml.dataset import FEATURE_COLUMNS, HORIZONS

DATASET = Path("data/ml_dataset.parquet")


def main(args) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    print(f"\nDataset : {len(full):,} lignes, {full['ticker'].nunique()} tickers")

    horizon = args.horizon
    label_col = f"label_{horizon}"
    mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    subset = full[mask]

    X = subset[FEATURE_COLUMNS].astype("float32")
    y = subset[label_col].astype("int8")
    meta = subset[["ticker", "trade_date", f"future_return_{horizon}"]].copy()

    print(f"Generation des predictions out-of-sample ({args.folds} folds)...")
    print("(rejoue le walk-forward : ~2-4 min)\n")
    oos = generate_oos_predictions(X, y, meta, horizon=horizon, n_folds=args.folds)
    print(f"  {len(oos):,} predictions OOS de {oos['trade_date'].min().date()} "
          f"a {oos['trade_date'].max().date()}")

    n_signals = int(((oos["pred"] == 2) & (oos["p_up"] >= args.threshold)).sum())
    print(f"  Signaux UP >= {args.threshold:.0%} : {n_signals}")

    params = BacktestParams(
        threshold_up=args.threshold,
        holding_days=args.hold,
        fee_rate=args.fee,
        max_positions=args.max_pos,
        capital=args.capital,
    )

    prices = full[["ticker", "trade_date", "close"]]
    trades, equity = simulate_portfolio(oos, prices, params)

    if not trades:
        print("\nAucun trade execute (seuil trop haut ?)")
        return

    m = compute_metrics(
        trades, equity, params, prices,
        oos["trade_date"].min(), oos["trade_date"].max(),
    )

    print(f"\n{'='*70}")
    print(f"  BACKTEST — horizon {horizon}, seuil {args.threshold:.0%}, "
          f"detention {args.hold}j, frais {args.fee:.1%}/transaction")
    print(f"{'='*70}")
    print(f"  Periode              : {m['period']}")
    print(f"  Trades executes      : {m['n_trades']}")
    print(f"  Win rate             : {m['win_rate']*100:.1f}%")
    print(f"  Rendement moyen/trade: {m['avg_trade_return']*100:+.2f}%")
    print(f"  Meilleur / pire      : {m['best_trade']*100:+.1f}% / {m['worst_trade']*100:+.1f}%")
    print(f"  {'-'*66}")
    print(f"  P&L TOTAL            : {m['total_pnl_fcfa']:>+15,.0f} FCFA")
    print(f"  Rendement total      : {m['total_return']*100:+.1f}%")
    print(f"  CAGR (annualise)     : {m['cagr']*100:+.1f}%/an")
    print(f"  Max drawdown         : {m['max_drawdown']*100:.1f}%")
    print(f"  {'-'*66}")
    print(f"  Benchmark buy&hold   : {m['benchmark_total_return']*100:+.1f}% "
          f"({m['benchmark_cagr']*100:+.1f}%/an)")
    print(f"  ALPHA vs benchmark   : {m['alpha_vs_benchmark']*100:+.1f} points")

    # Top/flop trades
    st = sorted(trades, key=lambda t: t.net_return, reverse=True)
    print(f"\n  TOP 5 trades :")
    for t in st[:5]:
        print(f"    {t.ticker:6s} {t.entry_date.date()} -> {t.exit_date.date()} : "
              f"{t.net_return*100:+.1f}% (conviction {t.p_up:.0%})")
    print(f"  FLOP 5 trades :")
    for t in st[-5:]:
        print(f"    {t.ticker:6s} {t.entry_date.date()} -> {t.exit_date.date()} : "
              f"{t.net_return*100:+.1f}% (conviction {t.p_up:.0%})")

    # Sauvegarde des trades
    out = Path("data/backtest_trades.csv")
    pd.DataFrame([vars(t) for t in trades]).to_csv(out, index=False)
    print(f"\n  Trades sauvegardes : {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", default="90d", choices=list(HORIZONS.keys()))
    parser.add_argument("--threshold", type=float, default=0.60)
    parser.add_argument("--hold", type=int, default=90)
    parser.add_argument("--fee", type=float, default=0.01)
    parser.add_argument("--max-pos", type=int, default=8)
    parser.add_argument("--capital", type=float, default=10_000_000)
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args)
