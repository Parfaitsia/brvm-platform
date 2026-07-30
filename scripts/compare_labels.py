"""Compare l'etiquetage a horizon fixe et l'etiquetage par simulation.

Question : le modele predit-il mieux quand on lui demande "cette entree
aurait-elle ete rentable ?" plutot que "le cours sera-t-il plus haut dans
90 jours ?" ?

Les deux jeux de labels sont evalues sur LES MEMES folds, avec les memes
variables et le meme modele. Seule la definition de la cible change.

Attention a la lecture : les deux taches ne sont pas identiques, donc
comparer les precisions brutes a peu de sens. Ce qui compte est l'avantage
sur la baseline propre a chaque tache, et surtout la precision sur la
classe GAGNANT — c'est elle qui declenche un achat.

Usage :
    python scripts/compare_labels.py
"""

import argparse
import asyncio
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging
from app.ml.dataset import FEATURE_COLUMNS, HORIZONS, build_ticker_dataset
from app.ml.triple_barrier import OUTCOME_THRESHOLD, add_triple_barrier_labels
from app.ml.training import train_xgb, walk_forward_splits

configure_logging()
DATASET = Path("data/ml_dataset.parquet")


async def load_ohlcv(session, ticker: str) -> pd.DataFrame:
    rows = (
        await session.execute(
            text("""
                SELECT p.trade_date, p.open_price, p.high_price,
                       p.low_price, p.close_price, p.volume
                FROM prices p JOIN companies c ON c.id = p.company_id
                WHERE c.ticker = :t ORDER BY p.trade_date
            """),
            {"t": ticker},
        )
    ).all()
    df = pd.DataFrame(rows, columns=["trade_date", "open", "high", "low",
                                     "close", "volume"])
    if df.empty:
        return df
    for col in ("open", "high", "low", "close"):
        df[col] = df[col].astype(float)
    df["volume"] = df["volume"].fillna(0).astype(float)
    return df


async def build() -> pd.DataFrame:
    async with db_session() as session:
        tickers = (
            await session.execute(
                text("SELECT ticker FROM companies WHERE is_active ORDER BY ticker")
            )
        ).scalars().all()

    datasets = []
    for ticker in tickers:
        async with db_session() as session:
            df = await load_ohlcv(session, ticker)
        if df.empty:
            continue
        ds, _ = build_ticker_dataset(df, ticker, with_garch=False)
        if ds is None:
            continue
        datasets.append(add_triple_barrier_labels(ds))

    await close_db()
    return pd.concat(datasets, ignore_index=True)


def evaluate(X, y, meta, embargo, folds, outcomes=None, threshold=0.70) -> dict:
    """Evalue un jeu de labels.

    Args:
        outcomes: rendement net reel de chaque position (Serie alignee sur X).
            Fourni, il permet de mesurer la VALEUR ECONOMIQUE de la selection
            plutot que la seule precision de classement.
        threshold: conviction minimale pour retenir une entree, comme en
            production.
    """
    accs, bases, up_prec = [], [], []
    sel_ret, all_ret, sel_count = [], [], []
    conv_ret, conv_count = [], []

    for _, train_mask, test_mask, _ in walk_forward_splits(
        meta["trade_date"], n_folds=folds, embargo_days=embargo
    ):
        X_tr, y_tr = X[train_mask], y[train_mask]
        X_te, y_te = X[test_mask], y[test_mask]

        model = train_xgb(X_tr, y_tr)
        pred = model.predict(X_te)
        proba = model.predict_proba(X_te)

        majority = int(y_tr.value_counts().idxmax())
        bases.append(float((y_te == majority).mean()))
        accs.append(float((pred == y_te).mean()))
        up = pred == 2
        up_prec.append(float((y_te[up] == 2).mean()) if up.any() else np.nan)

        if outcomes is not None:
            out_te = outcomes[test_mask].to_numpy()
            all_ret.append(float(np.nanmean(out_te)))
            if up.any():
                sel_ret.append(float(np.nanmean(out_te[up])))
                sel_count.append(int(up.sum()))
            # Selection a forte conviction, comme la strategie en production
            strong = proba[:, 2] >= threshold
            if strong.any():
                conv_ret.append(float(np.nanmean(out_te[strong])))
                conv_count.append(int(strong.sum()))

    res = {
        "accuracy": float(np.mean(accs)),
        "std": float(np.std(accs)),
        "baseline": float(np.mean(bases)),
        "edge": float(np.mean(accs) - np.mean(bases)),
        "up_precision": float(np.nanmean(up_prec)),
        "folds_won": sum(1 for a, b in zip(accs, bases) if a > b),
        "per_fold": accs,
    }
    if outcomes is not None:
        res.update({
            "return_all": float(np.mean(all_ret)) if all_ret else np.nan,
            "return_selected": float(np.mean(sel_ret)) if sel_ret else np.nan,
            "return_conviction": float(np.mean(conv_ret)) if conv_ret else np.nan,
            "n_selected": int(np.mean(sel_count)) if sel_count else 0,
            "n_conviction": int(np.mean(conv_count)) if conv_count else 0,
        })
    return res


def main(folds: int) -> None:
    print("\n  Construction du dataset avec simulation de la strategie...")
    print("  (une position rejouee par date d'entree, ~1-3 min)\n")
    full = asyncio.run(build())
    full["trade_date"] = pd.to_datetime(full["trade_date"])

    feat_ok = full[FEATURE_COLUMNS].notna().all(axis=1)

    # --- Jeu A : horizon fixe 90 jours ---
    mask_a = feat_ok & (full["label_90d"] >= 0)
    a = full[mask_a]
    # --- Jeu B : simulation de la strategie ---
    mask_b = feat_ok & (full["tb_label"] >= 0)
    b = full[mask_b]

    print(f"  Horizon fixe   : {len(a):,} lignes")
    print(f"  Simulation     : {len(b):,} lignes")

    dist_a = a["label_90d"].value_counts(normalize=True).sort_index()
    dist_b = b["tb_label"].value_counts(normalize=True).sort_index()
    noms = {0: "PERDANT", 1: "NEUTRE ", 2: "GAGNANT"}
    print(f"\n  {'CLASSE':<10}{'HORIZON FIXE':>15}{'SIMULATION':>14}")
    print(f"  {'-'*39}")
    for k in (0, 1, 2):
        print(f"  {noms[k]:<10}{dist_a.get(k,0)*100:>14.1f}%"
              f"{dist_b.get(k,0)*100:>13.1f}%")

    print(f"\n  Duree de detention simulee : "
          f"mediane {b['tb_hold_days'].median():.0f} seances, "
          f"ecart-type {b['tb_hold_days'].std():.0f}")
    reasons = b["tb_exit_reason"].value_counts(normalize=True)
    print(f"  Sorties : " + ", ".join(
        f"{k} {v*100:.0f}%" for k, v in reasons.items()))
    print(f"  Rendement net moyen : {b['tb_net_return'].mean()*100:+.2f}%")

    embargo = HORIZONS["90d"]["days"]
    print(f"\n  Evaluation walk-forward ({folds} folds x 2 jeux)...")

    # Le rendement reel de la position sert de juge commun aux deux
    # etiquetages : peu importe ce que chacun cherche a predire, seule
    # compte la rentabilite des entrees qu'il fait retenir.
    res_a = evaluate(a[FEATURE_COLUMNS].astype("float32"),
                     a["label_90d"].astype("int8"),
                     a[["ticker", "trade_date"]], embargo, folds,
                     outcomes=a["tb_net_return"])
    res_b = evaluate(b[FEATURE_COLUMNS].astype("float32"),
                     b["tb_label"].astype("int8"),
                     b[["ticker", "trade_date"]], embargo, folds,
                     outcomes=b["tb_net_return"])

    print(f"\n{'='*72}")
    print(f"  COMPARAISON DES ETIQUETAGES")
    print(f"{'='*72}")
    print(f"  {'':<22}{'HORIZON FIXE':>15}{'SIMULATION':>15}")
    print(f"  {'-'*52}")
    for label, key, fmt in [
        ("Precision", "accuracy", "{:.1f}%"),
        ("Baseline", "baseline", "{:.1f}%"),
        ("Avantage", "edge", "{:+.1f} pts"),
        ("Ecart-type", "std", "{:.1f}"),
        ("Precision GAGNANT", "up_precision", "{:.1f}%"),
    ]:
        va = res_a[key] * (100 if "%" in fmt or "pts" in fmt else 1)
        vb = res_b[key] * (100 if "%" in fmt or "pts" in fmt else 1)
        print(f"  {label:<22}{fmt.format(va):>15}{fmt.format(vb):>15}")
    print(f"  {'Folds gagnes':<22}{res_a['folds_won']:>13}/{folds}"
          f"{res_b['folds_won']:>13}/{folds}")

    print(f"\n{'='*72}")
    print(f"  VALEUR ECONOMIQUE DE LA SELECTION")
    print(f"{'='*72}")
    print(f"  Question : les entrees retenues rapportent-elles plus que")
    print(f"  n'importe quelle entree prise au hasard ?\n")
    print(f"  {'':<34}{'HORIZON FIXE':>13}{'SIMULATION':>13}")
    print(f"  {'-'*60}")
    print(f"  {'Rendement moyen, toutes entrees':<34}"
          f"{res_a['return_all']*100:>12.2f}%{res_b['return_all']*100:>12.2f}%")
    print(f"  {'Entrees classees GAGNANT':<34}"
          f"{res_a['return_selected']*100:>12.2f}%"
          f"{res_b['return_selected']*100:>12.2f}%")
    print(f"  {'Entrees a conviction >= 70 %':<34}"
          f"{res_a['return_conviction']*100:>12.2f}%"
          f"{res_b['return_conviction']*100:>12.2f}%")
    print(f"  {'  (nombre par fold)':<34}"
          f"{res_a['n_conviction']:>13,}{res_b['n_conviction']:>13,}")

    gain_a = (res_a["return_conviction"] - res_a["return_all"]) * 100
    gain_b = (res_b["return_conviction"] - res_b["return_all"]) * 100
    print(f"  {'-'*60}")
    print(f"  {'APPORT DU MODELE':<34}{gain_a:>+12.2f}%{gain_b:>+12.2f}%")

    print(f"\n  LECTURE :")
    print(f"  La precision de classement importe peu. Ce qui compte est")
    print(f"  l'ecart entre le rendement des entrees selectionnees et celui")
    print(f"  d'une entree prise au hasard : c'est la valeur ajoutee reelle")
    print(f"  du modele, la regle de sortie faisant le reste du travail.")

    best_gain = max(gain_a, gain_b)
    if best_gain <= 0:
        print(f"\n  AUCUN des deux etiquetages ne fait mieux que le hasard.")
        print(f"  Toute la performance viendrait alors de la regle de sortie")
        print(f"  (stop a cliquet), pas de la prediction. Ce serait un")
        print(f"  resultat important : il faudrait alors chercher a ameliorer")
        print(f"  la sortie plutot que le modele.")
    elif best_gain < 1.0:
        print(f"\n  L'apport du modele est inferieur a 1 point de rendement :")
        print(f"  reel mais modeste. La regle de sortie fait l'essentiel.")
    else:
        meilleur = "simulation" if gain_b > gain_a else "horizon fixe"
        print(f"\n  Le modele apporte {best_gain:+.2f} points de rendement par")
        print(f"  position ({meilleur}). C'est la mesure a suivre dans le temps.")

    print(f"\n  Rappel : ces chiffres sont des moyennes par position, pas des")
    print(f"  rendements annuels. Une position dure environ "
          f"{b['tb_hold_days'].median():.0f} seances.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args.folds)