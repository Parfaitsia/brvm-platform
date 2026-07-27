"""Backtest complet avec risk management ATR.

Usage :
    python scripts/run_backtest.py                            # config gagnante + trailing stop
    python scripts/run_backtest.py --stop-mode none           # sans stop (comparaison)
    python scripts/run_backtest.py --stop-mult 2.5            # stop plus serre
    python scripts/run_backtest.py --threshold 0.6 --hold 90  # autre config
"""

import argparse
from pathlib import Path

import pandas as pd

from app.ml.backtest import (
    BacktestParams,
    compute_market_breadth,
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

    print(f"Generation des predictions out-of-sample ({args.folds} folds, ~2-4 min)...")
    oos = generate_oos_predictions(X, y, meta, horizon=horizon, n_folds=args.folds)
    print(f"  {len(oos):,} predictions OOS")

    params = BacktestParams(
        threshold_up=args.threshold,
        holding_days=args.hold,
        fee_rate=args.fee,
        max_positions=args.max_pos,
        capital=args.capital,
        stop_mode=args.stop_mode,
        stop_atr_mult=args.stop_mult,
        min_stop_pct=args.min_stop,
        cooldown_days=args.cooldown,
        max_bear_ratio=args.max_bear,
        exit_mode=args.exit_mode,
        take_profit=args.take_profit,
    )

    prices = full[["ticker", "trade_date", "close"]]
    atr = full[["ticker", "trade_date", "atr_14"]]

    breadth = compute_market_breadth(full)
    trades, equity, stats = simulate_portfolio(
        oos, prices, params, atr=atr, breadth=breadth
    )
    if not trades:
        print("\nAucun trade execute")
        return

    m = compute_metrics(
        trades, equity, params, prices,
        oos["trade_date"].min(), oos["trade_date"].max(),
    )

    if params.stop_mode == "none":
        stop_desc = "SANS stop"
    elif params.exit_mode == "ratchet":
        stop_desc = f"stop cliquet (base {params.min_stop_pct:.0%}, resserre sur gains)"
    elif params.exit_mode == "takeprofit":
        stop_desc = (f"stop {params.min_stop_pct:.0%} + objectif "
                     f"+{params.take_profit:.0%}")
    else:
        stop_desc = f"stop trailing max({params.stop_atr_mult}xATR, {params.min_stop_pct:.0%})"
    print(f"\n{'='*70}")
    print(f"  BACKTEST — {horizon}, seuil {args.threshold:.0%}, "
          f"detention {args.hold}j, {stop_desc}")
    print(f"{'='*70}")
    print(f"  Periode              : {m['period']}")
    if params.max_bear_ratio < 1.0:
        print(f"  Filtre regime        : pas d'achat si > {params.max_bear_ratio:.0%} "
              f"de l'univers en BEAR")
        print(f"  Signaux bloques      : {stats['blocked_by_regime']} "
              f"sur {stats['candidates']} candidats")
    tgt = f", {m['n_targets']} objectifs" if m.get('n_targets') else ""
    print(f"  Trades executes      : {m['n_trades']} "
          f"(dont {m['n_stopped']} stoppes = {m['stop_rate']*100:.0f}%{tgt})")
    print(f"  Duree moyenne        : {m['avg_days_held']:.0f} seances")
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

    st = sorted(trades, key=lambda t: t.net_return, reverse=True)
    print(f"\n  TOP 5 trades :")
    for t in st[:5]:
        print(f"    {t.ticker:6s} {t.entry_date.date()} -> {t.exit_date.date()} : "
              f"{t.net_return*100:+.1f}% ({t.exit_reason}, {t.days_held}j)")
    print(f"  FLOP 5 trades :")
    for t in st[-5:]:
        print(f"    {t.ticker:6s} {t.entry_date.date()} -> {t.exit_date.date()} : "
              f"{t.net_return*100:+.1f}% ({t.exit_reason}, {t.days_held}j)")

    out = Path("data/backtest_trades.csv")
    pd.DataFrame([vars(t) for t in trades]).to_csv(out, index=False)
    print(f"\n  Trades sauvegardes : {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", default="90d", choices=list(HORIZONS.keys()))
    parser.add_argument("--threshold", type=float, default=0.70)
    parser.add_argument("--hold", type=int, default=180)
    parser.add_argument("--fee", type=float, default=0.01)
    parser.add_argument("--max-pos", type=int, default=8)
    parser.add_argument("--capital", type=float, default=10_000_000)
    parser.add_argument("--folds", type=int, default=5)
    parser.add_argument("--stop-mode", default="trailing", choices=["trailing", "fixed", "none"])
    parser.add_argument("--stop-mult", type=float, default=3.0)
    parser.add_argument("--min-stop", type=float, default=0.15,
                        help="plancher du stop en fraction (0.15 = jamais plus serre que -15%%)")
    parser.add_argument("--cooldown", type=int, default=60,
                        help="seances d'interdiction de re-entree apres un stop")
    parser.add_argument("--exit-mode", default="trailing",
                        choices=["trailing", "ratchet", "takeprofit"],
                        help="trailing = stop fixe en pct ; ratchet = stop "
                             "resserre a mesure des gains ; takeprofit = "
                             "objectif de vente")
    parser.add_argument("--take-profit", type=float, default=0.50,
                        help="objectif de vente en mode takeprofit (0.50 = +50%%)")
    parser.add_argument("--max-bear", type=float, default=1.0,
                        help="filtre regime : pas d'achat si la fraction de "
                             "l'univers en BEAR depasse ce seuil (1.0 = desactive)")
    args = parser.parse_args()
    main(args)