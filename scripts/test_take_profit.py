"""Le take-profit aide-t-il les strategies alternatives ?

Il avait ete teste sur le modele ML : -83,7 points d'alpha, parce qu'il
tronquait les tres gros gagnants dont depend toute la performance (un seul
trade portait 40 % du resultat).

Rien ne dit qu'il se comporte pareil ailleurs. Le swing, par exemple,
gagne 68 % de ses trades avec des mouvements plus moderes : il ne depend
pas d'une poignee de trades exceptionnels, donc plafonner les gains lui
couterait peut-etre moins cher.

On mesure, strategie par strategie, plusieurs niveaux d'objectif.

Usage :
    python scripts/test_take_profit.py
    python scripts/test_take_profit.py --targets 0.20,0.30,0.50
"""

import argparse
from pathlib import Path

import pandas as pd

from app.ml.backtest import (
    BacktestParams,
    compute_metrics,
    simulate_portfolio,
)
from app.ml.strategy import CONFIG
from app.services.alt_strategies import STRATEGIES

DATASET = Path("data/ml_dataset.parquet")


def base_params(**over) -> BacktestParams:
    p = dict(
        threshold_up=0.0,
        holding_days=CONFIG["holding_days"],
        fee_rate=CONFIG["fee_rate"],
        max_positions=CONFIG["max_positions"],
        stop_mode="trailing",
        stop_atr_mult=CONFIG["stop_atr_mult"],
        min_stop_pct=CONFIG["min_stop_pct"],
        cooldown_days=CONFIG["cooldown_days"],
        exit_mode="ratchet",
    )
    p.update(over)
    return BacktestParams(**p)


def run(candidates, prices, atr, params) -> dict | None:
    if candidates.empty:
        return None
    trades, equity, _ = simulate_portfolio(candidates, prices, params, atr=atr)
    if not trades:
        return None
    m = compute_metrics(
        trades, equity, params, prices,
        min(t.entry_date for t in trades),
        max(t.exit_date for t in trades),
    )
    m["n_targets"] = sum(1 for t in trades if t.exit_reason == "target")
    m["best"] = max(t.net_return for t in trades)
    return m


def main(targets: list[float]) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    prices = full[["ticker", "trade_date", "close"]].copy()
    volumes = full[["ticker", "trade_date", "volume"]].copy() \
        if "volume" in full.columns else None
    atr = full[["ticker", "trade_date", "atr_14"]].copy() \
        if "atr_14" in full.columns else None

    print(f"\n  Objectifs testes : "
          + ", ".join(f"+{t:.0%}" for t in targets))
    print(f"  Reference : stop a cliquet seul, sans objectif de vente\n")

    for key, conf in STRATEGIES.items():
        kwargs = {"volumes": volumes} if key == "aveugle" else {}
        candidates = conf["builder"](prices, **kwargs)
        if candidates.empty:
            continue

        print(f"\n{'='*76}")
        print(f"  {conf['label']}")
        print(f"{'='*76}")
        print(f"  {'SORTIE':<22}{'CAGR':>8}{'ECART':>8}{'TRADES':>8}"
              f"{'REUSSITE':>10}{'MEILLEUR':>10}{'OBJ.':>7}")
        print(f"  {'-'*72}")

        ref = run(candidates, prices, atr, base_params())
        if ref is None:
            print("  aucun trade")
            continue
        print(f"  {'cliquet seul':<22}{ref['cagr']*100:>7.1f}%{'  ref':>8}"
              f"{ref['n_trades']:>8}{ref['win_rate']*100:>9.1f}%"
              f"{ref['best']*100:>9.0f}%{'—':>7}")

        best_variant, best_cagr = None, ref["cagr"]
        for target in targets:
            m = run(candidates, prices, atr,
                    base_params(exit_mode="takeprofit", take_profit=target))
            if m is None:
                continue
            gap = (m["cagr"] - ref["cagr"]) * 100
            print(f"  {f'objectif +{target:.0%}':<22}{m['cagr']*100:>7.1f}%"
                  f"{gap:>+8.1f}{m['n_trades']:>8}{m['win_rate']*100:>9.1f}%"
                  f"{m['best']*100:>9.0f}%{m['n_targets']:>7}")
            if m["cagr"] > best_cagr:
                best_cagr, best_variant = m["cagr"], target

        if best_variant is None:
            print(f"\n  Aucun objectif ne fait mieux que le cliquet seul.")
            print(f"  Meilleur trade sans objectif : {ref['best']*100:.0f}%. "
                  f"Plafonner les gains le tronquerait.")
        else:
            gain = (best_cagr - ref["cagr"]) * 100
            print(f"\n  L'objectif +{best_variant:.0%} gagne {gain:+.1f} points.")
            if gain < 1.0:
                print(f"  Ecart faible : ne pas ajouter une regle pour si peu.")

    print(f"\n{'='*76}")
    print(f"  LECTURE")
    print(f"{'='*76}")
    print(f"  La colonne MEILLEUR donne le gain du meilleur trade. Quand elle")
    print(f"  s'effondre avec l'objectif, c'est que celui-ci a tronque le")
    print(f"  trade qui portait la performance.")
    print(f"\n  La colonne OBJ. compte les sorties declenchees par l'objectif.")
    print(f"  Un nombre eleve signifie que la regle mord souvent.")
    print(f"\n  {len(targets)} objectifs x {len(STRATEGIES)} strategies ont ete")
    print(f"  essayes. Plus on teste, plus le meilleur score doit au hasard :")
    print(f"  un ecart inferieur a 2 points n'est pas significatif.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--targets", default="0.15,0.25,0.40,0.60")
    args = parser.parse_args()
    targets = [float(t) for t in args.targets.split(",")]
    main(targets)
