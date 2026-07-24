"""Backtest honnete des signaux ML.

REGLES ANTI-TRICHE :
1. Predictions OUT-OF-SAMPLE : on rejoue le walk-forward, chaque prediction
   vient d'un modele qui n'a jamais vu la periode predite.
2. Execution a J+1 : le signal du soir s'execute au close du lendemain.
3. Frais de courtage appliques a l'achat ET a la vente.
4. Benchmark buy & hold pour comparaison.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.ml.training import train_xgb, walk_forward_splits
from app.ml.dataset import HORIZONS


# ============================================================================
# 1. Generation des predictions out-of-sample (rejoue le walk-forward)
# ============================================================================
def generate_oos_predictions(
    X: pd.DataFrame,
    y: pd.Series,
    meta: pd.DataFrame,
    horizon: str = "90d",
    n_folds: int = 5,
) -> pd.DataFrame:
    """Rejoue le walk-forward et collecte les predictions de test.

    Returns:
        DataFrame : ticker, trade_date, p_down, p_flat, p_up, pred (0/1/2)
        UNIQUEMENT sur les periodes de test (jamais vues par le modele).
    """
    embargo = HORIZONS[horizon]["days"]
    frames = []

    for k, train_mask, test_mask, info in walk_forward_splits(
        meta["trade_date"], n_folds=n_folds, embargo_days=embargo
    ):
        model = train_xgb(X[train_mask], y[train_mask])
        probas = model.predict_proba(X[test_mask])

        chunk = meta[test_mask][["ticker", "trade_date"]].copy()
        chunk["p_down"] = probas[:, 0]
        chunk["p_flat"] = probas[:, 1]
        chunk["p_up"] = probas[:, 2]
        chunk["pred"] = probas.argmax(axis=1)
        chunk["fold"] = k
        frames.append(chunk)

    oos = pd.concat(frames, ignore_index=True)
    oos["trade_date"] = pd.to_datetime(oos["trade_date"])
    return oos


# ============================================================================
# 2. Simulation de portefeuille
# ============================================================================
@dataclass
class BacktestParams:
    threshold_up: float = 0.60     # conviction minimale pour acheter
    holding_days: int = 90         # duree de detention (jours ouvres ticker)
    fee_rate: float = 0.01         # frais par transaction (1% BRVM typique)
    max_positions: int = 8         # positions simultanees max
    capital: float = 10_000_000    # capital initial FCFA (10M)


@dataclass
class Trade:
    ticker: str
    signal_date: pd.Timestamp
    entry_date: pd.Timestamp
    entry_price: float
    exit_date: pd.Timestamp
    exit_price: float
    p_up: float
    net_return: float  # apres frais


def simulate_portfolio(
    oos: pd.DataFrame,
    prices: pd.DataFrame,
    params: BacktestParams,
) -> tuple[list[Trade], pd.DataFrame]:
    """Simule la strategie : acheter les UP a forte conviction, garder N jours.

    Args:
        oos: predictions out-of-sample (ticker, trade_date, p_up, ...)
        prices: DataFrame (ticker, trade_date, close) — tout l'historique
        params: parametres de la strategie

    Returns:
        (liste des trades executes, courbe d'equite par date)
    """
    prices = prices.copy()
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])

    # Index rapide : pour chaque ticker, la serie triee de (date -> close)
    by_ticker: dict[str, pd.DataFrame] = {
        t: g.sort_values("trade_date").reset_index(drop=True)
        for t, g in prices.groupby("ticker")
    }

    # Candidats : signaux UP au-dessus du seuil, tries chronologiquement
    candidates = (
        oos[(oos["pred"] == 2) & (oos["p_up"] >= params.threshold_up)]
        .sort_values("trade_date")
        .reset_index(drop=True)
    )

    open_positions: list[dict] = []   # {ticker, exit_date}
    trades: list[Trade] = []

    for _, sig in candidates.iterrows():
        ticker = sig["ticker"]
        sig_date = sig["trade_date"]

        series = by_ticker.get(ticker)
        if series is None:
            continue

        # Purge des positions arrivees a echeance avant ce signal
        open_positions = [p for p in open_positions if p["exit_date"] > sig_date]

        # Deja en position sur ce ticker ? -> skip
        if any(p["ticker"] == ticker for p in open_positions):
            continue
        # Plus de slot libre ? -> skip
        if len(open_positions) >= params.max_positions:
            continue

        # Entree = premiere seance STRICTEMENT apres le signal (J+1)
        idx_entry = series["trade_date"].searchsorted(sig_date, side="right")
        if idx_entry >= len(series):
            continue
        # Sortie = holding_days seances apres l'entree (ou derniere dispo)
        idx_exit = min(idx_entry + params.holding_days, len(series) - 1)
        if idx_exit <= idx_entry:
            continue

        entry_price = float(series["close"].iloc[idx_entry])
        exit_price = float(series["close"].iloc[idx_exit])
        entry_date = series["trade_date"].iloc[idx_entry]
        exit_date = series["trade_date"].iloc[idx_exit]

        # Rendement net : frais a l'achat ET a la vente
        gross = exit_price / entry_price
        net = gross * (1 - params.fee_rate) / (1 + params.fee_rate) - 1

        trades.append(
            Trade(
                ticker=ticker,
                signal_date=sig_date,
                entry_date=entry_date,
                entry_price=entry_price,
                exit_date=exit_date,
                exit_price=exit_price,
                p_up=float(sig["p_up"]),
                net_return=net,
            )
        )
        open_positions.append({"ticker": ticker, "exit_date": exit_date})

    # Courbe d'equite : notional fixe par trade = capital / max_positions
    per_trade_notional = params.capital / params.max_positions
    if trades:
        pnl = pd.DataFrame(
            {
                "date": [t.exit_date for t in trades],
                "pnl": [t.net_return * per_trade_notional for t in trades],
            }
        ).sort_values("date")
        equity = pnl.groupby("date")["pnl"].sum().cumsum() + params.capital
        equity_df = equity.reset_index().rename(columns={"pnl": "equity"})
    else:
        equity_df = pd.DataFrame(columns=["date", "equity"])

    return trades, equity_df


# ============================================================================
# 3. Metriques + benchmark
# ============================================================================
def compute_metrics(
    trades: list[Trade],
    equity: pd.DataFrame,
    params: BacktestParams,
    prices: pd.DataFrame,
    period_start: pd.Timestamp,
    period_end: pd.Timestamp,
) -> dict:
    """Calcule les metriques de performance + benchmark buy & hold."""
    if not trades:
        return {"error": "aucun trade genere"}

    rets = np.array([t.net_return for t in trades])
    total_pnl = float(equity["equity"].iloc[-1] - params.capital)
    total_return = total_pnl / params.capital

    years = max((period_end - period_start).days / 365.25, 0.1)
    cagr = (1 + total_return) ** (1 / years) - 1

    # Max drawdown sur la courbe d'equite
    eq = equity["equity"].values
    peak = np.maximum.accumulate(eq)
    dd = (eq - peak) / peak
    max_dd = float(dd.min()) if len(dd) else 0.0

    # Benchmark : buy & hold equipondere de l'univers sur la meme periode
    bench_rets = []
    prices = prices.copy()
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    for t, g in prices.groupby("ticker"):
        g = g[(g["trade_date"] >= period_start) & (g["trade_date"] <= period_end)]
        g = g.sort_values("trade_date")
        if len(g) > 20:
            r = float(g["close"].iloc[-1] / g["close"].iloc[0]) - 1
            bench_rets.append(r)
    bench_total = float(np.mean(bench_rets)) if bench_rets else 0.0
    # Le benchmark paie aussi les frais une fois (achat + vente finale)
    bench_total = (1 + bench_total) * (1 - params.fee_rate) / (1 + params.fee_rate) - 1
    bench_cagr = (1 + bench_total) ** (1 / years) - 1

    return {
        "period": f"{period_start.date()} -> {period_end.date()} ({years:.1f} ans)",
        "n_trades": len(trades),
        "win_rate": float((rets > 0).mean()),
        "avg_trade_return": float(rets.mean()),
        "best_trade": float(rets.max()),
        "worst_trade": float(rets.min()),
        "total_pnl_fcfa": total_pnl,
        "total_return": total_return,
        "cagr": cagr,
        "max_drawdown": max_dd,
        "benchmark_total_return": bench_total,
        "benchmark_cagr": bench_cagr,
        "alpha_vs_benchmark": total_return - bench_total,
    }
