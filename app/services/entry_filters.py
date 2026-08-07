"""Filtres de confirmation : retarder l'entree jusqu'a un signal technique.

PRINCIPE
--------
Le modele repond a "QUOI acheter", le filtre a "QUAND entrer". Le signal
n'est pas rejete : il est mis en attente jusqu'a ce que le titre confirme
techniquement, dans la limite d'un delai.

Sans filtre, le systeme achete des qu'une conviction depasse le seuil,
meme si le titre est encore en pleine chute. Le filtre attend un signe de
reprise.

CE QUE CELA PEUT COUTER
-----------------------
Attendre une confirmation, c'est acheter plus haut. Et un signal qui ne
confirme jamais dans le delai est perdu — potentiellement un tres gros
gagnant. Le backtest doit trancher entre ces deux effets.

Ces filtres ne diversifient rien : ils portent sur les MEMES titres que le
modele aurait pris. La correlation elevee entre strategies (0,94 mesuree)
n'a donc aucune incidence ici.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT_MAX_WAIT = 20        # seances d'attente maximale d'une confirmation
DONCHIAN_DAYS = 55           # canal des Tortues, systeme 2
SMA_DAYS = 50                # moyenne mobile de reference
MOMENTUM_LOOKBACK = 126      # ~6 mois


def _pivot(prices: pd.DataFrame, column: str = "close") -> pd.DataFrame:
    p = prices.copy()
    p["trade_date"] = pd.to_datetime(p["trade_date"])
    return p.pivot_table(
        index="trade_date", columns="ticker", values=column, aggfunc="last"
    ).sort_index()


# ---------------------------------------------------------------------------
# Conditions de confirmation
#
# Chacune retourne une table booleenne date x ticker : True quand le titre
# est confirme ce jour-la. Toutes sont causales : le jour t n'utilise que
# des donnees <= t.
# ---------------------------------------------------------------------------
def confirm_donchian(prices: pd.DataFrame, days: int = DONCHIAN_DAYS) -> pd.DataFrame:
    """Le cours franchit son plus haut des `days` seances precedentes.

    shift(1) : le canal exclut la seance courante, sans quoi la condition
    serait trivialement vraie.
    """
    close = _pivot(prices)
    channel = close.rolling(days, min_periods=days).max().shift(1)
    return close > channel


def confirm_above_sma(prices: pd.DataFrame, days: int = SMA_DAYS) -> pd.DataFrame:
    """Le cours est au-dessus de sa moyenne mobile : condition plus souple."""
    close = _pivot(prices)
    sma = close.rolling(days, min_periods=days).mean()
    return close > sma


def confirm_momentum_rank(
    prices: pd.DataFrame,
    lookback: int = MOMENTUM_LOOKBACK,
    top_fraction: float = 0.5,
) -> pd.DataFrame:
    """Le titre figure dans la moitie haute du classement de performance."""
    close = _pivot(prices)
    perf = close / close.shift(lookback) - 1
    # rank(pct=True) : 1.0 = meilleur du jour
    ranks = perf.rank(axis=1, pct=True, ascending=True)
    return ranks >= (1 - top_fraction)


def confirm_rebound(prices: pd.DataFrame, days: int = 5) -> pd.DataFrame:
    """Le cours a progresse sur les `days` dernieres seances.

    La condition la plus legere : on attend simplement que la chute
    s'interrompe, sans exiger une cassure franche.
    """
    close = _pivot(prices)
    return close > close.shift(days)


CONFIRMATIONS = {
    "donchian_55": (confirm_donchian, {"days": 55}),
    "donchian_20": (confirm_donchian, {"days": 20}),
    "sma_50": (confirm_above_sma, {"days": 50}),
    "sma_20": (confirm_above_sma, {"days": 20}),
    "momentum_top50": (confirm_momentum_rank, {"top_fraction": 0.5}),
    "rebond_5j": (confirm_rebound, {"days": 5}),
}


# ---------------------------------------------------------------------------
def apply_entry_filter(
    candidates: pd.DataFrame,
    prices: pd.DataFrame,
    confirmation: pd.DataFrame,
    max_wait: int = DEFAULT_MAX_WAIT,
) -> tuple[pd.DataFrame, dict]:
    """Retarde chaque signal jusqu'a sa confirmation.

    Args:
        candidates: signaux du modele (ticker, trade_date, p_up, pred...)
        prices: historique, pour connaitre le calendrier des seances
        confirmation: table booleenne date x ticker
        max_wait: nombre de seances d'attente avant abandon

    Returns:
        (candidats retardes, statistiques)

    Un signal deja confirme le jour meme n'est pas retarde. Un signal qui
    ne confirme jamais dans le delai est abandonne — et compte comme une
    occasion manquee, ce que les statistiques rapportent.
    """
    if candidates.empty:
        return candidates, {"immediate": 0, "delayed": 0, "abandoned": 0}

    cand = candidates.copy()
    cand["trade_date"] = pd.to_datetime(cand["trade_date"])
    dates = confirmation.index
    date_pos = {d: i for i, d in enumerate(dates)}

    rows = []
    immediate = delayed = abandoned = 0
    waits = []

    for row in cand.itertuples():
        ticker = row.ticker
        if ticker not in confirmation.columns:
            # Sans donnee de confirmation, on laisse passer le signal tel
            # quel plutot que de le perdre.
            rows.append(row._asdict())
            immediate += 1
            continue

        start = date_pos.get(row.trade_date)
        if start is None:
            # Date du signal absente du calendrier : on prend la seance
            # suivante disponible.
            later = dates[dates >= row.trade_date]
            if len(later) == 0:
                abandoned += 1
                continue
            start = date_pos[later[0]]

        window = confirmation[ticker].iloc[start : start + max_wait + 1]
        hits = window[window.fillna(False)]
        if len(hits) == 0:
            abandoned += 1
            continue

        confirm_date = hits.index[0]
        wait = date_pos[confirm_date] - start
        waits.append(wait)
        if wait == 0:
            immediate += 1
        else:
            delayed += 1

        item = row._asdict()
        item["trade_date"] = confirm_date
        item["signal_date"] = row.trade_date
        item["wait_days"] = wait
        rows.append(item)

    if not rows:
        return candidates.iloc[0:0], {
            "immediate": 0, "delayed": 0, "abandoned": abandoned,
            "avg_wait": 0.0,
        }

    out = pd.DataFrame(rows)
    out = out.drop(columns=[c for c in ("Index",) if c in out.columns])
    out = out.sort_values(
        ["trade_date", "p_up", "ticker"], ascending=[True, False, True]
    ).reset_index(drop=True)

    stats = {
        "immediate": immediate,
        "delayed": delayed,
        "abandoned": abandoned,
        "avg_wait": float(np.mean(waits)) if waits else 0.0,
        "retained_ratio": len(out) / len(cand),
    }
    return out, stats
