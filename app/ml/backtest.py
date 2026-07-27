"""Backtest honnete des signaux ML — avec risk management ATR.

REGLES ANTI-TRICHE :
1. Predictions OUT-OF-SAMPLE (walk-forward rejoue)
2. Execution a J+1
3. Frais a l'achat ET a la vente
4. Benchmark buy & hold

RISK MANAGEMENT (Phase 5) :
- Stop ATR trailing : stop = plus_haut_close_depuis_entree - k * ATR(entree)
  Le stop monte avec le prix (verrouille les gains), jamais ne descend.
- Mode 'fixed' : stop = prix_entree - k * ATR(entree) (statique)
- Mode 'none' : pas de stop (comportement Phase 4)
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.ml.training import train_xgb, walk_forward_splits
from app.ml.dataset import HORIZONS


# ============================================================================
# 1. Predictions out-of-sample
# ============================================================================
def generate_oos_predictions(
    X: pd.DataFrame,
    y: pd.Series,
    meta: pd.DataFrame,
    horizon: str = "90d",
    n_folds: int = 5,
) -> pd.DataFrame:
    """Rejoue le walk-forward et collecte les predictions de test."""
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
# 1bis. Market breadth — % de l'univers en regime BEAR chaque jour
# ============================================================================
def compute_market_breadth(full: pd.DataFrame) -> pd.Series:
    """Calcule, pour chaque date, la fraction de tickers en regime BEAR.

    Causal : regime_trend de chaque ticker au jour t n'utilise que <= t,
    donc l'agregation au jour t l'est aussi.

    Returns:
        Serie indexee par trade_date, valeurs dans [0, 1].
    """
    df = full[["trade_date", "regime_trend"]].copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df.dropna(subset=["regime_trend"])
    if df.empty:
        return pd.Series(dtype="float64")

    df["is_bear"] = (df["regime_trend"].astype(str) == "BEAR").astype(float)
    breadth = df.groupby("trade_date")["is_bear"].mean()
    return breadth.sort_index()


# ============================================================================
# 2. Simulation avec stops ATR + filtre de regime
# ============================================================================
@dataclass
class BacktestParams:
    threshold_up: float = 0.70
    holding_days: int = 180
    fee_rate: float = 0.01
    max_positions: int = 8
    capital: float = 10_000_000
    stop_mode: str = "trailing"    # 'trailing' | 'fixed' | 'none'
    stop_atr_mult: float = 3.0     # k : distance du stop en multiples d'ATR
    min_stop_pct: float = 0.15     # plancher : jamais de stop plus serre que -15%
                                   # (l'ATR BRVM est ecrase par les jours sans
                                   # transaction -> 3xATR seul = stop trop serre)
    cooldown_days: int = 60        # apres un stop, pas de re-entree sur le
                                   # ticker pendant N seances (anti-churning)
    max_bear_ratio: float = 1.0    # filtre de regime : pas d'achat si la
                                   # fraction de l'univers en BEAR depasse ce
                                   # seuil. 1.0 = filtre desactive.
    exit_mode: str = "trailing"    # 'trailing' | 'ratchet' | 'takeprofit'
    take_profit: float = 0.50      # objectif de vente en mode 'takeprofit'



def ratchet_stop_pct(gain_from_entry: float, base_pct: float) -> float:
    """Distance du stop resserree a mesure que le gain latent grandit.

    Principe : laisser respirer une position jeune, proteger une position
    qui a beaucoup donne. Contrairement a un take-profit, le potentiel
    reste illimite — c'est ce qui permet de garder les tres gros gagnants
    (STBC +803% dans le backtest) tout en verrouillant l'acquis.
    """
    if gain_from_entry >= 1.00:
        return min(base_pct, 0.15)
    if gain_from_entry >= 0.60:
        return min(base_pct, 0.20)
    if gain_from_entry >= 0.30:
        return min(base_pct, 0.25)
    return base_pct


@dataclass
class Trade:
    ticker: str
    signal_date: pd.Timestamp
    entry_date: pd.Timestamp
    entry_price: float
    exit_date: pd.Timestamp
    exit_price: float
    p_up: float
    net_return: float
    exit_reason: str  # 'stop' | 'horizon' | 'end_of_data'
    days_held: int


def simulate_portfolio(
    oos: pd.DataFrame,
    prices: pd.DataFrame,
    params: BacktestParams,
    atr: pd.DataFrame | None = None,
    breadth: pd.Series | None = None,
) -> tuple[list[Trade], pd.DataFrame, dict]:
    """Simule la strategie avec stops ATR optionnels.

    Args:
        oos: predictions out-of-sample
        prices: (ticker, trade_date, close) — tout l'historique
        params: parametres strategie + risk
        atr: (ticker, trade_date, atr_14) — requis si stop_mode != 'none'
    """
    prices = prices.copy()
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])

    by_ticker: dict[str, pd.DataFrame] = {
        t: g.sort_values("trade_date").reset_index(drop=True)
        for t, g in prices.groupby("ticker")
    }

    # Index ATR : (ticker, date) -> atr_14
    atr_lookup: dict[tuple, float] = {}
    if atr is not None and params.stop_mode != "none":
        a = atr.copy()
        a["trade_date"] = pd.to_datetime(a["trade_date"])
        atr_lookup = {
            (r.ticker, r.trade_date): float(r.atr_14)
            for r in a.itertuples()
            if not pd.isna(r.atr_14)
        }

    candidates = (
        oos[(oos["pred"] == 2) & (oos["p_up"] >= params.threshold_up)]
        .sort_values("trade_date")
        .reset_index(drop=True)
    )

    open_positions: list[dict] = []
    trades: list[Trade] = []
    cooldown_until: dict[str, int] = {}  # ticker -> index series avant lequel on ne re-entre pas
    stats = {"blocked_by_regime": 0, "blocked_by_slots": 0, "candidates": len(candidates)}

    for _, sig in candidates.iterrows():
        ticker = sig["ticker"]
        sig_date = sig["trade_date"]

        series = by_ticker.get(ticker)
        if series is None:
            continue

        # --- FILTRE DE REGIME : pas d'achat en marche globalement baissier ---
        if breadth is not None and params.max_bear_ratio < 1.0:
            # Valeur du breadth a la date du signal (ou derniere connue avant)
            idx = breadth.index.searchsorted(sig_date, side="right") - 1
            if idx >= 0 and float(breadth.iloc[idx]) > params.max_bear_ratio:
                stats["blocked_by_regime"] += 1
                continue

        open_positions = [p for p in open_positions if p["exit_date"] > sig_date]
        if any(p["ticker"] == ticker for p in open_positions):
            continue
        if len(open_positions) >= params.max_positions:
            stats["blocked_by_slots"] += 1
            continue

        idx_entry = series["trade_date"].searchsorted(sig_date, side="right")
        # Cooldown apres stop : evite le churning (re-entree immediate = frais)
        if idx_entry < cooldown_until.get(ticker, -1):
            continue
        if idx_entry >= len(series):
            continue
        idx_max_exit = min(idx_entry + params.holding_days, len(series) - 1)
        if idx_max_exit <= idx_entry:
            continue

        entry_price = float(series["close"].iloc[idx_entry])
        entry_date = series["trade_date"].iloc[idx_entry]

        # ATR a l'entree (au jour du SIGNAL, connu au moment de la decision)
        atr_entry = atr_lookup.get((ticker, sig_date))

        # --- Parcours jour par jour pour detecter le stop ---
        exit_idx = idx_max_exit
        exit_reason = "horizon"

        if params.stop_mode != "none":
            # Distance de stop en % : max(k x ATR relatif, plancher).
            # Le plancher protege contre l'ATR ecrase des titres BRVM
            # illiquides (jours high=low=close -> ATR quasi nul).
            atr_rel = (
                (params.stop_atr_mult * atr_entry / entry_price)
                if (atr_entry is not None and atr_entry > 0)
                else 0.0
            )
            base_pct = max(atr_rel, params.min_stop_pct)
            highest = entry_price

            for i in range(idx_entry + 1, idx_max_exit + 1):
                px = float(series["close"].iloc[i])

                # Objectif de vente atteint -> sortie immediate
                if params.exit_mode == "takeprofit":
                    if px >= entry_price * (1 + params.take_profit):
                        exit_idx = i
                        exit_reason = "target"
                        break

                if params.stop_mode == "trailing":
                    highest = max(highest, px)
                    # Le cliquet resserre la distance selon le gain acquis
                    stop_pct = (
                        ratchet_stop_pct(highest / entry_price - 1, base_pct)
                        if params.exit_mode == "ratchet"
                        else base_pct
                    )
                    stop_level = highest * (1 - stop_pct)
                else:  # fixed
                    stop_level = entry_price * (1 - base_pct)

                if px < stop_level:
                    exit_idx = i
                    exit_reason = "stop"
                    break

        if exit_idx == len(series) - 1 and exit_reason == "horizon":
            # Sortie a la derniere donnee dispo (position encore ouverte en vrai)
            if idx_entry + params.holding_days > len(series) - 1:
                exit_reason = "end_of_data"

        exit_price = float(series["close"].iloc[exit_idx])
        exit_date = series["trade_date"].iloc[exit_idx]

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
                exit_reason=exit_reason,
                days_held=int(exit_idx - idx_entry),
            )
        )
        open_positions.append({"ticker": ticker, "exit_date": exit_date})
        if exit_reason == "stop":
            cooldown_until[ticker] = exit_idx + params.cooldown_days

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

    stats["executed"] = len(trades)
    return trades, equity_df, stats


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
    if not trades:
        return {"error": "aucun trade genere"}

    rets = np.array([t.net_return for t in trades])
    total_pnl = float(equity["equity"].iloc[-1] - params.capital)
    total_return = total_pnl / params.capital

    years = max((period_end - period_start).days / 365.25, 0.1)
    cagr = (1 + total_return) ** (1 / years) - 1

    eq = equity["equity"].values
    peak = np.maximum.accumulate(eq)
    dd = (eq - peak) / peak
    max_dd = float(dd.min()) if len(dd) else 0.0

    bench_rets = []
    prices = prices.copy()
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    for t, g in prices.groupby("ticker"):
        g = g[(g["trade_date"] >= period_start) & (g["trade_date"] <= period_end)]
        g = g.sort_values("trade_date")
        if len(g) > 20:
            bench_rets.append(float(g["close"].iloc[-1] / g["close"].iloc[0]) - 1)
    bench_total = float(np.mean(bench_rets)) if bench_rets else 0.0
    bench_total = (1 + bench_total) * (1 - params.fee_rate) / (1 + params.fee_rate) - 1
    bench_cagr = (1 + bench_total) ** (1 / years) - 1

    n_stops = sum(1 for t in trades if t.exit_reason == "stop")
    n_targets = sum(1 for t in trades if t.exit_reason == "target")

    return {
        "period": f"{period_start.date()} -> {period_end.date()} ({years:.1f} ans)",
        "n_trades": len(trades),
        "n_stopped": n_stops,
        "n_targets": n_targets,
        "stop_rate": n_stops / len(trades),
        "win_rate": float((rets > 0).mean()),
        "avg_trade_return": float(rets.mean()),
        "avg_days_held": float(np.mean([t.days_held for t in trades])),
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