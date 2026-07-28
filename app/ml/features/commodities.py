"""Features liees aux matieres premieres.

PRINCIPE : chaque societe est rattachee a la matiere dont son activite
depend mecaniquement. SOGB et SAPH vivent du caoutchouc, SUCRIVOIRE du
sucre, les distributeurs petroliers du Brent. Une banque n'a pas de
matiere premiere : elle recoit un indicateur explicite "sans objet"
plutot qu'une valeur arbitraire.

CAUSALITE : les series sont completees par report de la derniere valeur
connue (forward-fill), donc la valeur au jour t n'utilise jamais une
observation posterieure a t.

LIMITES ASSUMEES :
- L'huile de palme n'est plus alimentee depuis mars 2025 : PALMCI reste
  donc sans matiere, alors que c'etait le cas le plus evident.
- Cacao, cafe, coton et sucre ne commencent qu'en avril 2018 : les
  societes concernees n'auront pas de feature avant cette date.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# Rattachement societe -> matiere premiere
TICKER_COMMODITY: dict[str, str] = {
    "SOGC": "CAOUTCHOUC",   # SOGB : plantations d'hevea
    "SPHC": "CAOUTCHOUC",   # SAPH : plantations d'hevea
    "SCRC": "SUCRE",        # SUCRIVOIRE
    "FTSC": "COTON",        # FILTISAC : sacherie, coton en intrant
    "UNXC": "COTON",        # UNIWAX : tissus imprimes
    "TTLC": "BRENT",        # TotalEnergies CI
    "TTLS": "BRENT",        # TotalEnergies Senegal
    "SHEC": "BRENT",        # Vivo Energy
    # PALC (PALMCI) : serie PALM_OIL arretee en mars 2025, non exploitable
}

# Series exclues : historique interrompu ou trop court
UNUSABLE = {"PALM_OIL"}

# Horizons de variation, en jours calendaires. Volontairement longs :
# les series recentes ont des trous, une variation courte serait faussee.
RETURN_HORIZONS = (60, 90)
SMA_WINDOW = 200

# Au-dela de ce delai sans nouvelle observation, la serie est consideree
# comme muette : on renvoie NaN plutot qu'une valeur perimee qui se ferait
# passer pour actuelle. C'est le cas de l'huile de palme depuis mars 2025.
MAX_STALE_DAYS = 10

FEATURE_COLUMNS = [
    "comm_ret_60d",
    "comm_ret_90d",
    "comm_vs_sma200",
    "has_commodity",
    "brent_ret_90d",
]


def build_commodity_panel(series: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Calcule les indicateurs de chaque matiere sur un calendrier journalier.

    Args:
        series: {code: DataFrame(observation_date, value)}

    Returns:
        DataFrame indexe par date, colonnes <CODE>_ret_60d, <CODE>_ret_90d,
        <CODE>_vs_sma200.
    """
    panels = []

    for code, df in series.items():
        if code in UNUSABLE or df.empty:
            continue

        s = df.copy()
        s["observation_date"] = pd.to_datetime(s["observation_date"])
        s = s.sort_values("observation_date").set_index("observation_date")["value"]
        s = s[~s.index.duplicated(keep="last")].astype(float)

        # Calendrier journalier complet + report de la derniere valeur connue.
        # Strictement causal : on ne regarde jamais vers l'avant.
        daily = s.reindex(
            pd.date_range(s.index.min(), s.index.max(), freq="D")
        ).ffill()

        out = pd.DataFrame(index=daily.index)
        for h in RETURN_HORIZONS:
            out[f"{code}_ret_{h}d"] = daily.pct_change(periods=h)
        sma = daily.rolling(window=SMA_WINDOW, min_periods=SMA_WINDOW).mean()
        out[f"{code}_vs_sma200"] = daily / sma
        panels.append(out)

    if not panels:
        return pd.DataFrame()
    return pd.concat(panels, axis=1).sort_index()


def attach_commodity_features(
    df: pd.DataFrame,
    ticker: str,
    panel: pd.DataFrame,
) -> pd.DataFrame:
    """Ajoute a un DataFrame de prix les features de sa matiere premiere.

    Args:
        df: prix du titre, avec une colonne trade_date.
        ticker: symbole BRVM.
        panel: sortie de build_commodity_panel().

    Returns:
        Le DataFrame enrichi des colonnes de FEATURE_COLUMNS.
    """
    result = df.copy()
    dates = pd.to_datetime(result["trade_date"])

    def lookup(col: str) -> pd.Series:
        """Derniere valeur connue a la date demandee, si elle est fraiche.

        reindex(method="ffill") prend la derniere observation <= date :
        strictement causal. La tolerance evite de propager indefiniment
        une serie qui a cesse d'etre alimentee.
        """
        if panel.empty or col not in panel.columns:
            return pd.Series(np.nan, index=result.index)
        values = panel[col].reindex(
            dates,
            method="ffill",
            tolerance=pd.Timedelta(days=MAX_STALE_DAYS),
        )
        return pd.Series(values.to_numpy(), index=result.index)

    commodity = TICKER_COMMODITY.get(ticker)

    if commodity:
        result["comm_ret_60d"] = lookup(f"{commodity}_ret_60d")
        result["comm_ret_90d"] = lookup(f"{commodity}_ret_90d")
        result["comm_vs_sma200"] = lookup(f"{commodity}_vs_sma200")
        result["has_commodity"] = 1.0
    else:
        # Sans objet : on le declare explicitement plutot que de laisser
        # le modele interpreter un zero comme "matiere premiere stable".
        result["comm_ret_60d"] = 0.0
        result["comm_ret_90d"] = 0.0
        result["comm_vs_sma200"] = 1.0
        result["has_commodity"] = 0.0

    # Le petrole pese sur les couts de transport et d'energie de toutes
    # les entreprises de la zone : on l'ajoute pour l'ensemble de la cote.
    result["brent_ret_90d"] = lookup("BRENT_ret_90d")

    return result
