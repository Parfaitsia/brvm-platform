"""Mesure si les strategies se ressemblent ou se completent.

POURQUOI CETTE ETAPE D'ABORD
---------------------------
Combiner des strategies n'a d'interet que si elles gagnent a des moments
DIFFERENTS. Si elles achetent les memes titres aux memes dates, leur
melange ne fait que reproduire l'une d'elles avec des frais en plus.

Trois mesures :

1. RECOUVREMENT DES POSITIONS
   Part des trades communs (meme ticker, entrees a moins de 20 seances).
   Un recouvrement eleve signale des strategies redondantes.

2. CORRELATION DES RENDEMENTS PAR PERIODE
   Les strategies gagnent-elles les memes annees ? C'est la mesure qui
   compte pour la regularite d'un portefeuille combine.

3. GAIN DE DIVERSIFICATION
   Ecart-type d'un melange equipondere, compare a la moyenne des
   ecarts-types individuels. En dessous de 1, la combinaison lisse
   reellement les resultats.

Usage :
    python scripts/analyze_correlation.py
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from app.ml.backtest import (
    BacktestParams,
    generate_oos_predictions,
    simulate_portfolio,
)
from app.ml.dataset import FEATURE_COLUMNS
from app.ml.strategy import CONFIG
from app.services.alt_strategies import STRATEGIES

DATASET = Path("data/ml_dataset.parquet")
OVERLAP_WINDOW = 20      # seances : deux entrees plus rapprochees sont
                         # considerees comme la meme decision


def trades_to_frame(trades, name: str) -> pd.DataFrame:
    return pd.DataFrame([{
        "strategy": name,
        "ticker": t.ticker,
        "entry_date": t.entry_date,
        "exit_date": t.exit_date,
        "net_return": t.net_return,
    } for t in trades])


def overlap_ratio(a: pd.DataFrame, b: pd.DataFrame) -> float:
    """Part des trades de A ayant un equivalent proche dans B."""
    if a.empty or b.empty:
        return 0.0
    common = 0
    for row in a.itertuples():
        same = b[b["ticker"] == row.ticker]
        if same.empty:
            continue
        delta = (same["entry_date"] - row.entry_date).abs().dt.days
        if (delta <= OVERLAP_WINDOW * 1.5).any():
            common += 1
    return common / len(a)


def yearly_returns(trades: pd.DataFrame) -> pd.Series:
    """Rendement moyen par annee de sortie."""
    if trades.empty:
        return pd.Series(dtype=float)
    t = trades.copy()
    t["year"] = pd.to_datetime(t["exit_date"]).dt.year
    return t.groupby("year")["net_return"].mean()


def main(folds: int) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    prices = full[["ticker", "trade_date", "close"]].copy()
    volumes = full[["ticker", "trade_date", "volume"]].copy() \
        if "volume" in full.columns else None
    atr = full[["ticker", "trade_date", "atr_14"]].copy() \
        if "atr_14" in full.columns else None

    base = dict(
        holding_days=CONFIG["holding_days"], fee_rate=CONFIG["fee_rate"],
        max_positions=CONFIG["max_positions"], stop_mode="trailing",
        stop_atr_mult=CONFIG["stop_atr_mult"],
        min_stop_pct=CONFIG["min_stop_pct"],
        cooldown_days=CONFIG["cooldown_days"],
        exit_mode=CONFIG.get("exit_mode", "ratchet"),
    )

    all_trades: dict[str, pd.DataFrame] = {}

    # --- ML ---
    print("\n  Generation des predictions out-of-sample (~3 min)...")
    mask = (full["label_90d"] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    sub = full[mask]
    oos = generate_oos_predictions(
        sub[FEATURE_COLUMNS].astype("float32"),
        sub["label_90d"].astype("int8"),
        sub[["ticker", "trade_date"]], horizon="90d", n_folds=folds,
    )
    p_ml = BacktestParams(threshold_up=CONFIG["threshold_up"], **base)
    trades, _, _ = simulate_portfolio(oos, prices, p_ml, atr=atr)
    all_trades["ML"] = trades_to_frame(trades, "ML")
    print(f"    ML : {len(trades)} trades")

    # --- Alternatives ---
    p_alt = BacktestParams(threshold_up=0.0, **base)
    for key, conf in STRATEGIES.items():
        kwargs = {"volumes": volumes} if key == "aveugle" else {}
        cand = conf["builder"](prices, **kwargs)
        trades, _, _ = simulate_portfolio(cand, prices, p_alt, atr=atr)
        all_trades[key] = trades_to_frame(trades, key)
        print(f"    {key} : {len(trades)} trades")

    names = list(all_trades)

    # --- 1. Recouvrement ---
    print(f"\n{'='*74}")
    print(f"  1. RECOUVREMENT DES POSITIONS")
    print(f"{'='*74}")
    print(f"  Part des trades de la LIGNE presents aussi dans la COLONNE")
    print(f"  (meme titre, entrees a moins de {int(OVERLAP_WINDOW*1.5)} jours)\n")
    print(f"  {'':<12}" + "".join(f"{n:>12}" for n in names))
    for a in names:
        cells = "".join(
            f"{'—':>12}" if a == b
            else f"{overlap_ratio(all_trades[a], all_trades[b])*100:>11.0f}%"
            for b in names
        )
        print(f"  {a:<12}{cells}")

    # --- 2. Correlation des rendements annuels ---
    print(f"\n{'='*74}")
    print(f"  2. GAGNENT-ELLES LES MEMES ANNEES ?")
    print(f"{'='*74}")
    yearly = pd.DataFrame({n: yearly_returns(all_trades[n]) for n in names})
    yearly = yearly.dropna(how="all")

    print(f"  Rendement moyen par trade, selon l'annee de sortie\n")
    print(f"  {'ANNEE':<8}" + "".join(f"{n:>12}" for n in names))
    for year, row in yearly.iterrows():
        cells = "".join(
            f"{'—':>12}" if pd.isna(v) else f"{v*100:>+11.1f}%"
            for v in row
        )
        print(f"  {int(year):<8}{cells}")

    corr = yearly.corr()
    print(f"\n  Correlation des rendements annuels")
    print(f"  {'':<12}" + "".join(f"{n:>12}" for n in names))
    for a in names:
        cells = "".join(
            f"{'—':>12}" if a == b
            else f"{corr.loc[a,b]:>12.2f}" if not pd.isna(corr.loc[a, b])
            else f"{'n/a':>12}"
            for b in names
        )
        print(f"  {a:<12}{cells}")

    # --- 3. Gain de diversification ---
    print(f"\n{'='*74}")
    print(f"  3. GAIN DE DIVERSIFICATION")
    print(f"{'='*74}")
    usable = yearly.dropna(axis=1, thresh=3)
    if usable.shape[1] < 2:
        print("  Trop peu d'annees communes pour conclure.")
    else:
        blend = usable.mean(axis=1)
        indiv_std = usable.std().mean()
        blend_std = blend.std()
        ratio = blend_std / indiv_std if indiv_std else 1.0
        print(f"  Ecart-type moyen d'une strategie seule : {indiv_std*100:.1f} pts")
        print(f"  Ecart-type du melange equipondere      : {blend_std*100:.1f} pts")
        print(f"  Rapport                                : {ratio:.2f}")
        print()
        if ratio < 0.85:
            print(f"  Le melange est NETTEMENT plus regulier que les strategies")
            print(f"  prises isolement : la combinaison a un interet reel.")
        elif ratio < 0.95:
            print(f"  Le melange lisse legerement les resultats.")
        else:
            print(f"  Aucun gain de regularite : les strategies se comportent")
            print(f"  de facon trop semblable pour que les melanger apporte")
            print(f"  quelque chose.")
        print(f"\n  Rendement moyen du melange : {blend.mean()*100:+.1f}% par trade")
        for n in usable.columns:
            print(f"    {n:<12}{usable[n].mean()*100:>+7.1f}% "
                  f"(ecart-type {usable[n].std()*100:.1f})")

    print(f"\n  LECTURE")
    print(f"  {'-'*70}")
    print(f"  Une correlation FAIBLE entre deux strategies signifie qu'elles")
    print(f"  gagnent a des moments differents : les combiner reduit les")
    print(f"  periodes creuses, ce qui est la premiere cause d'abandon.")
    print(f"  Une correlation ELEVEE signifie qu'elles font la meme chose :")
    print(f"  les melanger ajoute des frais sans rien apporter.")
    print(f"\n  Attention : le rendement d'un melange est la MOYENNE des")
    print(f"  rendements, jamais leur somme. On combine pour la regularite,")
    print(f"  pas pour la performance.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args.folds)
