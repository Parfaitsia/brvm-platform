"""Labels par simulation de la strategie (triple-barrier adapte).

PRINCIPE
--------
L'etiquetage a horizon fixe repond a "le cours sera-t-il plus haut dans
90 jours ?". Or la strategie execute autre chose : elle achete, applique un
stop a cliquet, et tient au maximum 180 seances. Le modele apprend donc une
question differente de celle qu'on lui pose en production.

Ici, le label repond exactement a la question utile :
    "si j'avais achete ce jour-la et applique ma regle, aurais-je gagne ?"

On rejoue le chemin des prix pour chaque date d'entree possible :
  - stop a cliquet : distance resserrée a mesure du gain acquis,
    calculee sur le plus haut atteint depuis l'entree ;
  - sortie a l'echeance si le stop n'est jamais touche ;
  - frais preleves a l'achat ET a la vente.

Le resultat net donne le label :
    2 (GAGNANT) si rendement net > seuil
    0 (PERDANT) si rendement net < -seuil
    1 (NEUTRE)  entre les deux

CE QUE CETTE METHODE APPORTE
----------------------------
- Le label correspond exactement a la regle executee : stop a cliquet,
  echeance a 180 seances, frais des deux cotes. Le modele apprend a
  reconnaitre les entrees rentables, pas les hausses de cours.
- Les frais et le stop sont integres au label : une hausse de 4 % suivie
  d'une rechute n'est plus comptee comme un succes.

CE QU'ELLE N'APPORTE PAS
------------------------
Les durees de sortie varient (ecart-type d'environ 30 seances), mais la
dispersion de l'unicite reste comparable a celle d'un horizon fixe :
mesuree a 37 % contre 41 % sur donnees synthetiques. La ponderation par
unicite reste donc methodologiquement correcte mais son effet est faible.
Elle est calculee et fournie, sans qu'il faille en attendre un gain
sensible.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.ml.strategy import CONFIG, RATCHET_LEVELS

# Seuil de classement du resultat net, apres frais.
# 5 % correspond a l'ancien seuil de l'horizon 90 jours.
OUTCOME_THRESHOLD = 0.05

FEE = CONFIG["fee_rate"]
MAX_HOLD = CONFIG["holding_days"]
BASE_STOP = CONFIG["min_stop_pct"]


def _ratchet_pct(gain: float, base: float) -> float:
    """Distance du stop selon le gain latent deja atteint."""
    for threshold, tightened in RATCHET_LEVELS:
        if gain >= threshold:
            return min(base, tightened)
    return base


def simulate_trade(
    closes: np.ndarray,
    entry_idx: int,
    max_hold: int = MAX_HOLD,
    base_stop: float = BASE_STOP,
    fee: float = FEE,
) -> tuple[float, int, str]:
    """Rejoue une position ouverte a entry_idx.

    Returns:
        (rendement net, indice de sortie, motif de sortie)
        motif : 'stop' | 'horizon' | 'fin_serie'
    """
    n = len(closes)
    entry = closes[entry_idx]
    if entry <= 0 or entry_idx >= n - 1:
        return 0.0, entry_idx, "fin_serie"

    last = min(entry_idx + max_hold, n - 1)
    highest = entry

    for i in range(entry_idx + 1, last + 1):
        px = closes[i]
        if px > highest:
            highest = px
        stop_pct = _ratchet_pct(highest / entry - 1.0, base_stop)
        if px < highest * (1.0 - stop_pct):
            net = px / entry * (1 - fee) / (1 + fee) - 1
            return net, i, "stop"

    exit_px = closes[last]
    net = exit_px / entry * (1 - fee) / (1 + fee) - 1
    reason = "horizon" if last == entry_idx + max_hold else "fin_serie"
    return net, last, reason


def label_ticker(
    closes: np.ndarray,
    threshold: float = OUTCOME_THRESHOLD,
    max_hold: int = MAX_HOLD,
) -> pd.DataFrame:
    """Etiquette toutes les dates d'entree possibles d'une serie.

    Returns:
        DataFrame : net_return, exit_idx, hold_days, exit_reason, label
        label = -1 quand la position ne peut pas etre menee a son terme
        (fin de serie), pour etre exclue comme un label inconnu.
    """
    n = len(closes)
    nets = np.full(n, np.nan)
    exits = np.zeros(n, dtype=np.int32)
    holds = np.zeros(n, dtype=np.int32)
    reasons = np.empty(n, dtype=object)
    labels = np.full(n, -1, dtype=np.int8)

    for i in range(n):
        net, exit_idx, reason = simulate_trade(closes, i, max_hold)
        nets[i] = net
        exits[i] = exit_idx
        holds[i] = exit_idx - i
        reasons[i] = reason
        # Une position tronquee par la fin des donnees ne dit rien du
        # resultat qu'elle aurait eu : on la marque inconnue.
        if reason == "fin_serie":
            labels[i] = -1
        elif net > threshold:
            labels[i] = 2
        elif net < -threshold:
            labels[i] = 0
        else:
            labels[i] = 1

    return pd.DataFrame({
        "tb_net_return": nets,
        "tb_exit_idx": exits,
        "tb_hold_days": holds,
        "tb_exit_reason": reasons,
        "tb_label": labels,
    })


def compute_uniqueness(exit_idx: np.ndarray) -> np.ndarray:
    """Unicite moyenne de chaque observation, selon sa duree reelle.

    Deux positions qui se chevauchent partagent la meme information de
    marche. L'unicite mesure la part de sa fenetre qu'une observation ne
    partage avec aucune autre.

    Note : mesuree sur ces donnees, la dispersion de l'unicite reste
    proche de celle obtenue avec un horizon fixe. La ponderation est
    correcte sur le principe, mais son effet pratique est limite.
    """
    n = len(exit_idx)
    starts = np.arange(n)
    ends = np.minimum(exit_idx, n - 1)

    delta = np.zeros(n + 1)
    np.add.at(delta, starts, 1)
    np.add.at(delta, ends + 1, -1)
    concurrency = np.maximum(np.cumsum(delta)[:n], 1.0)

    inv = 1.0 / concurrency
    cum = np.concatenate([[0.0], np.cumsum(inv)])
    span = np.maximum(ends - starts + 1, 1)
    return (cum[ends + 1] - cum[starts]) / span


def add_triple_barrier_labels(
    df: pd.DataFrame,
    threshold: float = OUTCOME_THRESHOLD,
    max_hold: int = MAX_HOLD,
) -> pd.DataFrame:
    """Ajoute les colonnes de label et le poids d'echantillon.

    Args:
        df: DataFrame trie par date croissante, colonne 'close'.
    """
    if "close" not in df.columns:
        raise ValueError("Le DataFrame doit contenir une colonne 'close'")

    closes = df["close"].to_numpy(dtype=float)
    labels = label_ticker(closes, threshold, max_hold)

    result = df.reset_index(drop=True).copy()
    for col in labels.columns:
        result[col] = labels[col].to_numpy()

    result["tb_uniqueness"] = compute_uniqueness(labels["tb_exit_idx"].to_numpy())
    return result
