"""Strategies alternatives, evaluees dans le meme simulateur.

OBJET
-----
Comparer la strategie ML a des approches d'origine differente, avec des
regles d'execution IDENTIQUES : memes frais, meme execution a J+1, meme
simulateur de portefeuille. Seule la SELECTION des titres change.

Chaque strategie produit un flux de candidats au format attendu par
simulate_portfolio() : (ticker, trade_date, p_up, pred). Le champ p_up
sert de score de priorite quand plusieurs candidats se presentent le meme
jour ; il n'a pas de sens probabiliste ici.

LES TROIS STRATEGIES
--------------------
1. MOMENTUM CROISE (Jegadeesh & Titman, 1993)
   Classer les titres par performance passee, acheter les meilleurs.
   Justification pour ce marche : les etudes sur 8 bourses africaines
   (375 valeurs, 23 ans) montrent que les modeles Fama-French a 6 facteurs,
   qui incluent le momentum, ont le meilleur pouvoir explicatif. Une etude
   sur 8 marches africains dont la BRVM (2002-2015) etablit par ailleurs un
   comportement moutonnier marque, plus fort sur les petites valeurs :
   un mecanisme qui auto-entretient les tendances.

2. TORTUES (Richard Dennis & William Eckhardt, 1983)
   Cassure du plus haut sur N jours (canal de Donchian), sortie sur le plus
   bas sur M jours, taille de position normalisee par la volatilite.
   Les 13 novices formes en deux semaines ont gagne 80 %/an sur 4 ans.
   Regles publiees gratuitement par Curtis Faith, Tortue originale.

   ADAPTATIONS ASSUMEES pour la BRVM :
   - systeme 2 (55 jours) plutot que systeme 1 (20 jours) : avec 2 % de
     frais par aller-retour, les entrees courtes seraient ruineuses ;
   - pas de vente a decouvert : la BRVM ne la permet pas ;
   - pas de pyramidage par 1/2 N : avec 100 000 FCFA par ligne et des
     actions a 27 000 FCFA, on achete 3 titres, impossible de fractionner ;
   - stop a 2N remplace par le stop a cliquet du projet : l'ATR de la BRVM
     est ecrase par les seances sans transaction, un stop a 2N serait
     declenche en permanence.

3. SWING TRADING SUR TENDANCE (analyse technique classique)
   Identifier une tendance haussiere, puis entrer sur un REPLI plutot qu'a
   la cassure. C'est l'inverse des filtres de confirmation testes en aout
   2026, qui degradaient tous la performance en achetant apres la hausse.

   Regles retenues, toutes canoniques :
   - tendance : cours au-dessus de la moyenne mobile 50 seances, et
     moyenne 50 au-dessus de la moyenne 200 (configuration haussiere) ;
   - repli : RSI(14) redescendu sous 45 sans passer sous 30 (un RSI tres
     bas signale une cassure de tendance, pas un repli) ;
   - declencheur : le RSI remonte au-dessus de 45, signe que le repli
     s'acheve.

   Aucun de ces seuils n'a ete ajuste sur ces donnees : 50/200 et 45 sont
   les valeurs usuelles de la litterature technique.

4. AVEUGLE (temoin)
   Les titres les plus liquides, sans aucune prediction, avec la meme regle
   de sortie. Sert a mesurer ce que le modele apporte reellement : une
   entree prise au hasard avec le stop a cliquet rapporte deja +13,4 % par
   position (mesure par scripts/compare_labels.py).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Parametres, avec leur origine
# ---------------------------------------------------------------------------
# Momentum : 6 mois de formation, revision trimestrielle. Ce sont les
# valeurs canoniques de Jegadeesh & Titman, non optimisees sur ces donnees.
MOMENTUM_LOOKBACK_DAYS = 126     # ~6 mois de seances
MOMENTUM_SKIP_DAYS = 21          # ~1 mois ignore : evite le retournement
                                 # court terme documente par Jegadeesh (1990)
MOMENTUM_REBALANCE_DAYS = 63     # ~1 trimestre
MOMENTUM_TOP_N = 8               # nombre de titres retenus par revision

# Tortues : systeme 2 des regles originales
TURTLE_ENTRY_DAYS = 55           # cassure du plus haut sur 55 jours
TURTLE_EXIT_DAYS = 20            # sortie sur le plus bas sur 20 jours

# Swing trading : parametres canoniques, non optimises
SWING_FAST_SMA = 50          # moyenne de tendance
SWING_SLOW_SMA = 200         # moyenne de fond
SWING_RSI_PERIOD = 14
SWING_PULLBACK_RSI = 45      # seuil sous lequel on considere un repli
SWING_BREAKDOWN_RSI = 30     # en dessous, ce n'est plus un repli mais une
                             # cassure : on n'achete pas
SWING_MAX_PULLBACK_AGE = 15  # seances : au-dela, le repli est trop ancien

# Aveugle : revision trimestrielle, memes dates que le momentum pour que
# la comparaison porte sur la selection et non sur le calendrier.
BLIND_REBALANCE_DAYS = 63
BLIND_TOP_N = 8
BLIND_LIQUIDITY_WINDOW = 63      # fenetre de mesure de la liquidite


def _pivot_close(prices: pd.DataFrame) -> pd.DataFrame:
    """Table date x ticker des cloture, pour les calculs vectorises."""
    p = prices.copy()
    p["trade_date"] = pd.to_datetime(p["trade_date"])
    return p.pivot_table(
        index="trade_date", columns="ticker", values="close", aggfunc="last"
    ).sort_index()


def _as_candidates(rows: list[dict]) -> pd.DataFrame:
    """Met les candidats au format attendu par simulate_portfolio()."""
    if not rows:
        return pd.DataFrame(
            columns=["ticker", "trade_date", "p_up", "p_flat", "p_down", "pred"]
        )
    df = pd.DataFrame(rows)
    df["pred"] = 2                     # classe UP : le simulateur ne prend
                                       # que les candidats de classe 2
    df["p_flat"] = 0.0
    df["p_down"] = 0.0
    # Tri deterministe : a date egale, le score decroissant puis le ticker.
    # Sans cela l'ordre depend du parcours des donnees, ce qui rend les
    # resultats non reproductibles quand plusieurs candidats se presentent
    # le meme jour.
    return (
        df.sort_values(["trade_date", "p_up", "ticker"],
                       ascending=[True, False, True])
        .reset_index(drop=True)
    )


# ===========================================================================
# 1. Momentum croise
# ===========================================================================
def momentum_candidates(
    prices: pd.DataFrame,
    start: pd.Timestamp | None = None,
    lookback: int = MOMENTUM_LOOKBACK_DAYS,
    skip: int = MOMENTUM_SKIP_DAYS,
    rebalance: int = MOMENTUM_REBALANCE_DAYS,
    top_n: int = MOMENTUM_TOP_N,
) -> pd.DataFrame:
    """Classe les titres par performance passee et retient les meilleurs.

    Le rendement de formation va de t-lookback-skip a t-skip : le dernier
    mois est volontairement ignore, car Jegadeesh (1990) documente un
    retournement a tres court terme qui brouille le signal de momentum.

    Strictement causal : au jour t, seules les donnees jusqu'a t sont lues.
    """
    close = _pivot_close(prices)
    dates = close.index
    first = lookback + skip
    if len(dates) <= first:
        return _as_candidates([])

    rows: list[dict] = []
    for i in range(first, len(dates), rebalance):
        d = dates[i]
        if start is not None and d < start:
            continue

        past = close.iloc[i - lookback - skip]
        recent = close.iloc[i - skip]
        perf = (recent / past - 1).replace([np.inf, -np.inf], np.nan).dropna()
        # Un titre fige (rendement nul) n'a pas de momentum : on l'ecarte
        perf = perf[perf != 0]
        if perf.empty:
            continue

        winners = perf.sort_values(ascending=False).head(top_n)
        # Score decroissant selon le rang, borne dans [0,1] pour rester
        # compatible avec le seuil du simulateur.
        for rank, (ticker, value) in enumerate(winners.items()):
            rows.append({
                "ticker": ticker,
                "trade_date": d,
                "p_up": 0.99 - rank * 0.01,
                "momentum": float(value),
            })
    return _as_candidates(rows)


# ===========================================================================
# 2. Tortues
# ===========================================================================
def turtle_candidates(
    prices: pd.DataFrame,
    start: pd.Timestamp | None = None,
    entry_days: int = TURTLE_ENTRY_DAYS,
) -> pd.DataFrame:
    """Cassure du plus haut sur N jours (canal de Donchian superieur).

    Un signal est emis le jour ou la cloture depasse le plus haut des
    `entry_days` seances PRECEDENTES. Le maximum est decale d'un jour pour
    ne jamais inclure la seance courante — sans quoi la condition serait
    trivialement vraie et le test fuirait.
    """
    close = _pivot_close(prices)
    # shift(1) : le canal se calcule sur les seances anterieures uniquement
    channel = close.rolling(window=entry_days, min_periods=entry_days).max().shift(1)
    breakout = close > channel

    rows: list[dict] = []
    for ticker in close.columns:
        signals = breakout[ticker]
        signals = signals[signals.fillna(False)]
        for d in signals.index:
            if start is not None and d < start:
                continue
            px = close.loc[d, ticker]
            ref = channel.loc[d, ticker]
            if pd.isna(px) or pd.isna(ref) or ref <= 0:
                continue
            # Ampleur de la cassure : sert a departager les candidats du
            # meme jour. Les Tortues achetaient le marche le plus fort.
            strength = float(px / ref - 1)
            rows.append({
                "ticker": ticker,
                "trade_date": d,
                "p_up": float(min(0.99, 0.80 + min(strength, 0.19))),
                "breakout_strength": strength,
            })
    return _as_candidates(rows)


def turtle_exit_dates(
    prices: pd.DataFrame,
    exit_days: int = TURTLE_EXIT_DAYS,
) -> pd.DataFrame:
    """Plus bas sur M jours : niveau de sortie des Tortues.

    Fourni pour information et pour un usage futur. Le simulateur du projet
    applique son propre stop a cliquet ; utiliser les deux reviendrait a
    empiler deux regles de sortie.
    """
    close = _pivot_close(prices)
    floor = close.rolling(window=exit_days, min_periods=exit_days).min().shift(1)
    out = floor.stack().reset_index()
    out.columns = ["trade_date", "ticker", "turtle_exit_level"]
    return out


# ===========================================================================
# 3. Swing trading sur tendance
# ===========================================================================
def _rsi(close: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """RSI de Wilder, calcule colonne par colonne.

    Strictement causal : la moyenne exponentielle ne regarde que le passe.
    """
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def swing_candidates(
    prices: pd.DataFrame,
    start: pd.Timestamp | None = None,
    fast: int = SWING_FAST_SMA,
    slow: int = SWING_SLOW_SMA,
    rsi_period: int = SWING_RSI_PERIOD,
    pullback: float = SWING_PULLBACK_RSI,
    breakdown: float = SWING_BREAKDOWN_RSI,
    max_age: int = SWING_MAX_PULLBACK_AGE,
) -> pd.DataFrame:
    """Entree sur repli dans une tendance haussiere.

    Trois conditions simultanees au jour t :
      1. tendance haussiere : close > SMA(fast) et SMA(fast) > SMA(slow) ;
      2. un repli a eu lieu recemment : le RSI est passe sous `pullback`
         dans les SWING_MAX_PULLBACK_AGE seances precedentes, sans jamais
         descendre sous `breakdown` ;
      3. le repli s'acheve : le RSI vient de repasser au-dessus de
         `pullback`.

    La condition 2 distingue un repli d'une cassure : un RSI a 20 dans une
    tendance haussiere signale generalement que la tendance se retourne,
    pas une occasion d'achat.
    """
    close = _pivot_close(prices)
    sma_fast = close.rolling(fast, min_periods=fast).mean()
    sma_slow = close.rolling(slow, min_periods=slow).mean()
    rsi = _rsi(close, rsi_period)

    uptrend = (close > sma_fast) & (sma_fast > sma_slow)
    below = rsi < pullback
    # Repli recent, sans effondrement
    had_pullback = below.rolling(max_age, min_periods=1).max().astype(bool)
    crashed = (
        (rsi < breakdown).rolling(max_age, min_periods=1).max().astype(bool)
    )
    # Le RSI vient de repasser au-dessus du seuil
    crossing = (rsi >= pullback) & (rsi.shift(1) < pullback)

    signal = uptrend & had_pullback & crossing & ~crashed

    rows: list[dict] = []
    for ticker in close.columns:
        hits = signal[ticker]
        hits = hits[hits.fillna(False)]
        for d in hits.index:
            if start is not None and d < start:
                continue
            r = rsi.loc[d, ticker]
            px = close.loc[d, ticker]
            ref = sma_fast.loc[d, ticker]
            if pd.isna(px) or pd.isna(ref) or ref <= 0:
                continue
            # Priorite : plus le repli a ete profond, plus l'entree est
            # avantageuse. Le RSI le plus bas des seances precedentes sert
            # de mesure.
            depth = float(
                rsi[ticker].iloc[
                    max(0, rsi.index.get_loc(d) - max_age) :
                    rsi.index.get_loc(d)
                ].min()
            )
            rows.append({
                "ticker": ticker,
                "trade_date": d,
                "p_up": float(min(0.99, 0.70 + (pullback - depth) / 100)),
                "rsi": float(r),
                "pullback_depth": depth,
            })
    return _as_candidates(rows)


# ===========================================================================
# 4. Aveugle (temoin)
# ===========================================================================
def blind_candidates(
    prices: pd.DataFrame,
    volumes: pd.DataFrame | None = None,
    start: pd.Timestamp | None = None,
    rebalance: int = BLIND_REBALANCE_DAYS,
    top_n: int = BLIND_TOP_N,
    window: int = BLIND_LIQUIDITY_WINDOW,
) -> pd.DataFrame:
    """Les titres les plus echanges, sans aucune prediction.

    Temoin de reference : si cette strategie fait jeu egal avec les autres,
    c'est que la performance vient de la regle de SORTIE et non de la
    selection des entrees.

    La liquidite est mesuree par la mediane du montant echange sur la
    fenetre precedente — un critere que tout investisseur peut appliquer
    sans modele.
    """
    close = _pivot_close(prices)

    if volumes is not None and not volumes.empty:
        v = volumes.copy()
        v["trade_date"] = pd.to_datetime(v["trade_date"])
        vol = v.pivot_table(
            index="trade_date", columns="ticker", values="volume", aggfunc="last"
        ).reindex(close.index).fillna(0)
        traded_value = (close * vol).rolling(window, min_periods=20).median()
    else:
        # Sans volume, on retient les titres les plus regulierement cotes
        traded_value = close.notna().rolling(window, min_periods=20).sum()

    rows: list[dict] = []
    for i in range(window, len(close.index), rebalance):
        d = close.index[i]
        if start is not None and d < start:
            continue
        ranking = traded_value.iloc[i].dropna()
        ranking = ranking[ranking > 0]
        if ranking.empty:
            continue
        for rank, (ticker, _) in enumerate(
            ranking.sort_values(ascending=False).head(top_n).items()
        ):
            rows.append({
                "ticker": ticker,
                "trade_date": d,
                "p_up": 0.99 - rank * 0.01,
            })
    return _as_candidates(rows)


# ===========================================================================
STRATEGIES = {
    "momentum": {
        "label": "Momentum croise (6 mois, revision trimestrielle)",
        "source": "Jegadeesh & Titman 1993 ; valide sur 8 marches africains",
        "builder": momentum_candidates,
    },
    "tortues": {
        "label": "Tortues — cassure Donchian 55 jours",
        "source": "Richard Dennis & William Eckhardt, 1983",
        "builder": turtle_candidates,
    },
    "swing": {
        "label": "Swing — entree sur repli en tendance haussiere",
        "source": "analyse technique classique (SMA 50/200, RSI 14)",
        "builder": swing_candidates,
    },
    "aveugle": {
        "label": "Aveugle — les plus liquides, sans prediction",
        "source": "temoin de reference",
        "builder": blind_candidates,
    },
}