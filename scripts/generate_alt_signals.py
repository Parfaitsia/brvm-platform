"""Genere les signaux quotidiens des strategies alternatives.

A lancer chaque jour APRES generate_signals.py, avant run_paper_portfolio.py.

POURQUOI
--------
Le backtest place le modele ML devant les alternatives (11,4 %/an contre
6,0 % pour les Tortues), mais il a ete optimise sur cette periode alors
qu'elles ne l'ont pas ete. Le paper trading tranche sans ce biais : a
partir d'aujourd'hui, aucune des quatre n'a d'avantage informationnel.

MECANIQUE
---------
Chaque strategie ecrit ses signaux dans la meme table `signals`, avec un
model_version qui l'identifie (ALT-momentum, ALT-tortues, ALT-aveugle).
Le portefeuille papier de chaque profil ne lit que les siens.

Usage :
    python scripts/generate_alt_signals.py
    python scripts/generate_alt_signals.py --report
"""

import argparse
import asyncio
import hashlib
import json
from datetime import date

import pandas as pd
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.ml.strategy import CONFIG, compute_stop_pct
from app.services.alt_strategies import STRATEGIES

configure_logging()
logger = get_logger("alt_signals")

VERSION_PREFIX = "ALT-"

# Duree de validite d'un signal, propre au rythme de chaque strategie.
#
# Les Tortues emettent des signaux en continu : une fenetre courte suffit.
# Le momentum et l'aveugle ne se prononcent qu'a chaque revision
# trimestrielle (63 seances). Avec une fenetre de 3 jours, leurs signaux
# seraient rates 95 % du temps et leurs portefeuilles resteraient vides,
# ce qui viderait la comparaison de son sens : leur derniere selection
# reste donc valide jusqu'a la revision suivante.
SIGNAL_VALIDITY_DAYS = {
    # Les Tortues signalent tres souvent (2 758 occurrences sur 8 ans dans
    # le backtest) : une fenetre courte suffit, il y aura toujours une
    # occasion le lendemain.
    "tortues": 7,
    # Le swing exige trois conditions simultanees (tendance haussiere,
    # repli recent, RSI qui remonte) : seulement 303 signaux sur 8 ans,
    # soit neuf fois moins. Avec 3 jours, un signal du vendredi expire
    # avant l'execution du mardi suivant — c'est arrive des le premier
    # essai. On lui laisse deux semaines.
    "swing": 14,
    # Revision trimestrielle : la selection reste valide jusqu'a la
    # suivante.
    "momentum": 95,
    "aveugle": 95,
}
DEFAULT_VALIDITY = 7


async def load_prices(session) -> pd.DataFrame:
    rows = (
        await session.execute(
            text("""
                SELECT c.ticker, p.trade_date, p.close_price, p.volume
                FROM prices p JOIN companies c ON c.id = p.company_id
                WHERE c.is_active IS TRUE
                ORDER BY p.trade_date
            """)
        )
    ).all()
    df = pd.DataFrame(rows, columns=["ticker", "trade_date", "close", "volume"])
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df["close"] = df["close"].astype(float)
    df["volume"] = df["volume"].fillna(0).astype(float)
    return df


def strategy_hash(key: str, conf: dict) -> str:
    """Empreinte des parametres d'une strategie.

    La colonne feature_hash trace normalement les features ayant produit un
    signal, ce qui permet de retrouver plus tard dans quelles conditions il
    a ete emis. Ces strategies n'utilisent pas de features : on y met
    l'empreinte de leurs parametres, qui joue le meme role — si les regles
    changent, le hash change et les anciens signaux restent identifiables.
    """
    payload = json.dumps(
        {"strategy": key, "label": conf["label"], "source": conf["source"]},
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def load_atr(session) -> dict[str, float]:
    """Dernier ATR connu par ticker, pour dimensionner le stop initial."""
    return {}   # l'ATR n'est pas persiste ; le plancher de 30 % s'applique


async def main(report_only: bool) -> None:
    async with db_session() as session:
        prices = await load_prices(session)

    if prices.empty:
        print("\n  Aucun prix en base.")
        await close_db()
        return

    last_date = prices["trade_date"].max()

    print(f"\n{'='*72}")
    print(f"  SIGNAUX DES STRATEGIES ALTERNATIVES — seance du {last_date.date()}")
    print(f"{'='*72}")

    prices_only = prices[["ticker", "trade_date", "close"]]
    volumes = prices[["ticker", "trade_date", "volume"]]

    total_written = 0
    for key, conf in STRATEGIES.items():
        kwargs = {"volumes": volumes} if key == "aveugle" else {}
        candidates = conf["builder"](prices_only, **kwargs)

        validity = SIGNAL_VALIDITY_DAYS.get(key, DEFAULT_VALIDITY)
        cutoff = last_date - pd.Timedelta(days=validity)
        fresh = candidates[candidates["trade_date"] >= cutoff]

        # Un titre peut casser son canal plusieurs jours de suite : on ne
        # garde que le signal le plus recent par titre, sans quoi le
        # portefeuille tenterait d'ouvrir plusieurs fois la meme position.
        if not fresh.empty:
            fresh = (
                fresh.sort_values("trade_date")
                .drop_duplicates(subset="ticker", keep="last")
                .sort_values("p_up", ascending=False)
            )

        # Le rythme decrit la frequence d'EMISSION, pas la duree de
        # validite : le swing emet en continu mais ses signaux restent
        # valides deux semaines, car il en produit neuf fois moins que
        # les Tortues.
        continu = key in ("tortues", "swing")
        rythme = (f"emission continue, validite {validity} j" if continu
                  else f"revision trimestrielle, validite {validity} j")
        print(f"\n  {conf['label']}  [{rythme}]")
        if fresh.empty:
            last_emission = (
                candidates["trade_date"].max().date()
                if not candidates.empty else "jamais"
            )
            print(f"    aucun signal valide (derniere emission : {last_emission})")
            continue

        print(f"    {len(fresh)} signal(aux) :")
        for row in fresh.itertuples():
            # Le prix de reference est celui de la DERNIERE seance, pas
            # celui du jour d'emission. Un signal trimestriel peut dater de
            # deux mois : l'enregistrer au cours de l'epoque ferait ouvrir
            # les positions a un prix qui n'existe plus.
            px_rows = prices[
                (prices["ticker"] == row.ticker)
                & (prices["trade_date"] == last_date)
            ]
            if px_rows.empty:
                # Titre non cote a la derniere seance : on l'ecarte plutot
                # que de retomber sur un cours perime.
                print(f"      {row.ticker:<7}   pas de cotation recente, ignore")
                continue
            close = float(px_rows["close"].iloc[0])
            stop = round(close * (1 - compute_stop_pct(close, None)), 2)

            age = (last_date - row.trade_date).days
            age_txt = f"  (signal du {row.trade_date.date()})" if age > 5 else ""
            print(f"      {row.ticker:<7}{close:>10,.0f}   "
                  f"stop {stop:>10,.0f}{age_txt}")

            if report_only:
                continue

            async with db_session() as session:
                cid = (
                    await session.execute(
                        text("SELECT id FROM companies WHERE ticker = :t"),
                        {"t": row.ticker},
                    )
                ).scalar()
                if cid is None:
                    continue
                await session.execute(
                    text("""
                        INSERT INTO signals
                            (company_id, as_of_date, action, horizon_days,
                             probability_up, confidence_score, entry_price,
                             stop_loss, position_size_pct, rationale,
                             feature_hash, model_version)
                        VALUES
                            (:cid, :d, 'BUY', :h, :p, :conf, :px, :stop,
                             :size, :why, :hash, :ver)
                        ON CONFLICT DO NOTHING
                    """),
                    {
                        "cid": cid,
                        # Date de la seance courante : c'est a ce cours que
                        # la position sera ouverte, a J+1.
                        "d": last_date.date(),
                        "h": CONFIG["horizon_days"],
                        # Les contraintes chk_signal_proba et
                        # chk_signal_confidence imposent [0, 1].
                        "p": max(0.0, min(1.0, float(row.p_up))),
                        # confidence_score est obligatoire. Ces strategies
                        # ne produisent pas de probabilite : on y reporte le
                        # score de priorite, qui n'a pas de sens
                        # probabiliste mais reste borne correctement.
                        "conf": max(0.0, min(1.0, float(row.p_up))),
                        "px": close,
                        "stop": stop,
                        "size": max(0.0, min(1.0, 1.0 / CONFIG["max_positions"])),
                        "why": (
                            f"{conf['label']}. Source : {conf['source']}. "
                            f"Selection du {row.trade_date.date()}, cours de "
                            f"reference du {last_date.date()}. "
                            f"Strategie de comparaison, sans modele predictif."
                        ),
                        "hash": strategy_hash(key, conf),
                        "ver": f"{VERSION_PREFIX}{key}",
                    },
                )
                total_written += 1

    print(f"\n  {'-'*68}")
    if report_only:
        print(f"  MODE RAPPORT : aucun signal enregistre.")
    else:
        print(f"  {total_written} signal(aux) archive(s).")
        print(f"  Lancer ensuite : python scripts/run_paper_portfolio.py --all")

    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", action="store_true",
                        help="Afficher sans enregistrer")
    args = parser.parse_args()
    asyncio.run(main(args.report))