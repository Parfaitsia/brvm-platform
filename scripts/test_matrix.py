"""Demo : construire la matrice de features complete sur donnees synthetiques."""
import numpy as np
import pandas as pd
from app.ml.features.matrix import build_feature_matrix

np.random.seed(1)
n = 250
close = 1000 * np.exp(np.cumsum(np.random.normal(0.0005, 0.02, n)))
high = close * (1 + np.abs(np.random.normal(0, 0.008, n)))
low = close * (1 - np.abs(np.random.normal(0, 0.008, n)))
volume = np.random.randint(500, 20000, n)
df = pd.DataFrame({"close": close, "high": high, "low": low, "volume": volume})

result = build_feature_matrix(df, with_garch=True)

feature_cols = [c for c in result.columns if c not in ("close", "high", "low", "volume")]
print(f"\n{len(feature_cols)} features generees :\n")
for c in feature_cols:
    print(f"  - {c}")

print("\nDernieres lignes (extrait) :")
cols = ["close", "rsi_14", "macd", "atr_14", "garch_vol", "regime_trend", "regime_vol"]
print(result[cols].tail(5).to_string())