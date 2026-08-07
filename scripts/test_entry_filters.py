"""Mesure si retarder l'entree jusqu'a confirmation ameliore la strategie.

Le modele choisit les titres, un filtre technique decide du moment. Les
signaux ne sont pas rejetes : ils attendent une confirmation, dans la
limite d'un delai. Passe ce delai, l'occasion est perdue.

Toutes les variantes passent par le meme simulateur, avec les memes frais
et le meme stop. Seule la DATE d'entree change.

Usage :
    python scripts/test_entry_filters.py
    python scripts/test_entry_filters.py --max-wait 10,20,40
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
from app.services.entry_filters import CONFIRMATIONS, apply_entry_filter

DATASET = Path("data/ml_dataset.parquet")


def run(candidates, prices, atr, params, label: str) -> dict | None:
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
    m["label"] = label
    return m


def main(waits: list[int]) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    prices = full[["ticker", "trade_date", "close"]].copy()
    atr = full[["ticker", "trade_date", "atr_14"]].copy() \
        if "atr_14" in full.columns else None

    params = BacktestParams(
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

    print("\n  Generation des predictions out-of-sample (~3 min)...")
    mask = (full["label_90d"] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    sub = full[mask]
    oos = generate_oos_predictions(
        sub[FEATURE_COLUMNS].astype("float32"),
        sub["label_90d"].astype("int8"),
        sub[["ticker", "trade_date"]], horizon="90d",
    )
    signals = oos[(oos["pred"] == 2) & (oos["p_up"] >= params.threshold_up)]
    print(f"    {len(signals):,} signaux au-dessus du seuil\n")

    results = []
    base = run(oos, prices, atr, params, "SANS filtre (reference)")
    if base:
        base["stats"] = {"immediate": len(signals), "delayed": 0, "abandoned": 0}
        results.append(base)
        print(f"  [reference] {base['n_trades']} trades, "
              f"CAGR {base['cagr']*100:.1f}%\n")

    total = len(CONFIRMATIONS) * len(waits)
    done = 0
    for name, (fn, kwargs) in CONFIRMATIONS.items():
        confirmation = fn(prices, **kwargs)
        for wait in waits:
            done += 1
            print(f"  [{done}/{total}] {name}, attente max {wait} seances...")
            filtered, stats = apply_entry_filter(
                oos, prices, confirmation, max_wait=wait
            )
            r = run(filtered, prices, atr, params, f"{name} (max {wait}j)")
            if r:
                r["stats"] = stats
                results.append(r)

    if len(results) < 2:
        print("\n  Trop peu de resultats exploitables.")
        return

    ref = results[0]
    print(f"\n{'='*88}")
    print(f"  FILTRES DE CONFIRMATION — le modele choisit, le filtre temporise")
    print(f"{'='*88}")
    print(f"  {'VARIANTE':<28}{'CAGR':>8}{'ECART':>8}{'TRADES':>8}"
          f"{'REUSSITE':>10}{'MOY/TR':>9}{'PIRE':>8}{'ATTENTE':>9}")
    print(f"  {'-'*84}")
    for r in sorted(results, key=lambda x: x["cagr"], reverse=True):
        gap = (r["cagr"] - ref["cagr"]) * 100
        gap_txt = "  ref" if r is ref else f"{gap:+7.1f}"
        wait = r["stats"].get("avg_wait", 0)
        print(f"  {r['label']:<28}{r['cagr']*100:>7.1f}%{gap_txt:>8}"
              f"{r['n_trades']:>8}{r['win_rate']*100:>9.1f}%"
              f"{r['avg_trade_return']*100:>+8.1f}%"
              f"{r['worst_trade']*100:>7.1f}%{wait:>8.0f}j")

    print(f"\n  {'VARIANTE':<28}{'IMMEDIAT':>10}{'RETARDE':>9}{'PERDU':>8}"
          f"{'RETENU':>9}")
    print(f"  {'-'*84}")
    for r in results:
        s = r["stats"]
        ratio = s.get("retained_ratio", 1.0)
        print(f"  {r['label']:<28}{s.get('immediate',0):>10}"
              f"{s.get('delayed',0):>9}{s.get('abandoned',0):>8}"
              f"{ratio*100:>8.0f}%")

    best = max(results, key=lambda x: x["cagr"])
    gain = (best["cagr"] - ref["cagr"]) * 100

    print(f"\n  LECTURE")
    print(f"  {'-'*84}")
    if best is ref:
        print(f"  AUCUN filtre ne fait mieux que l'entree immediate.")
        print(f"  Attendre une confirmation coute plus cher en occasions")
        print(f"  manquees et en prix d'entree qu'il ne rapporte en evitant")
        print(f"  les mauvaises entrees.")
    elif gain < 1.0:
        print(f"  Le meilleur filtre gagne {gain:+.1f} point : trop peu pour")
        print(f"  justifier une complexite supplementaire.")
    else:
        print(f"  {best['label']} gagne {gain:+.1f} points de rendement annuel.")
        print(f"  Verifier avant d'adopter : le pire trade s'ameliore-t-il ?")
        print(f"  Combien d'occasions sont perdues ({best['stats'].get('abandoned',0)}) ?")

    print(f"\n  {len(results)-1} variantes testees. Plus on en essaie, plus la")
    print(f"  meilleure doit son score au hasard : un ecart inferieur a 2 points")
    print(f"  sur 65 trades n'est pas significatif.")
    print(f"\n  Ces filtres portent sur les MEMES titres que le modele aurait")
    print(f"  pris : la correlation entre strategies n'a aucune incidence ici.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-wait", default="10,20,40",
                        help="delais d'attente a tester, en seances")
    args = parser.parse_args()
    waits = [int(w) for w in args.max_wait.split(",")]
    main(waits)
