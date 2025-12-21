# core/features.py  (ЗАМЕНИ ЦЕЛИКОМ)

import numpy as np
import pandas as pd


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    # SAFE GUARD: short/empty df
    if df is None or len(df) < period + 2:
        return 0.0

    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    c = df["close"].to_numpy()

    if len(c) < period + 2:
        return 0.0

    # prev close (no c[0] access)
    prev_c = c[:-1]
    h1 = h[1:]
    l1 = l[1:]

    tr = np.maximum(h1 - l1, np.maximum(np.abs(h1 - prev_c), np.abs(l1 - prev_c)))
    if len(tr) < period:
        return 0.0

    atr = pd.Series(tr).rolling(period).mean().iloc[-1]
    if np.isfinite(atr):
        return float(atr)

    m = float(pd.Series(tr).mean())
    return m if np.isfinite(m) else 0.0


def _swing_points(close: np.ndarray, lookback: int = 3):
    highs, lows = [], []
    for i in range(lookback, len(close) - lookback):
        window = close[i - lookback : i + lookback + 1]
        if close[i] == window.max():
            highs.append(i)
        if close[i] == window.min():
            lows.append(i)
    return highs, lows


def structure_bias(df: pd.DataFrame) -> int:
    """
    +1: HH/HL (up), -1: LL/LH (down), 0: unclear
    """
    if df is None or len(df) < 20:
        return 0

    c = df["close"].to_numpy()
    highs, lows = _swing_points(c, lookback=3)
    if len(highs) < 2 or len(lows) < 2:
        return 0

    h1, h2 = c[highs[-2]], c[highs[-1]]
    l1, l2 = c[lows[-2]], c[lows[-1]]

    up = (h2 > h1) and (l2 > l1)
    down = (h2 < h1) and (l2 < l1)

    if up and not down:
        return +1
    if down and not up:
        return -1
    return 0


def impulse_score(df: pd.DataFrame, period: int = 20) -> float:
    """
    impulse = abs(close_now - close_period_ago) / ATR
    """
    if df is None or len(df) < period + 2:
        return 0.0

    atr = _atr(df, 14)
    if atr <= 0:
        return 0.0

    last = float(df["close"].iloc[-1])
    prev = float(df["close"].iloc[-period])
    move = abs(last - prev)
    return float(move / atr)


def volume_confirmation(df: pd.DataFrame, period: int = 20) -> float:
    """
    >1: volume above avg, <1: below avg
    """
    if df is None or len(df) < period + 1:
        return 1.0

    v = df["volume"]
    avg = v.rolling(period).mean().iloc[-2]
    cur = v.iloc[-1]
    if avg == 0 or not np.isfinite(avg):
        return 1.0
    return float(cur / avg)


def compression_score(df: pd.DataFrame, window: int = 50) -> float:
    """
    compression = ATR_now / ATR_prev  (<1 compression, >1 expansion)
    """
    # SAFE GUARD: need enough history for both windows
    if df is None or len(df) < window + 20:
        return 1.0

    # these slices must not be empty
    if len(df) < 200:
        return 1.0

    atr_now = _atr(df.iloc[-80:], 14)
    atr_prev = _atr(df.iloc[-160:-80], 14)
    if atr_prev <= 0:
        return 1.0
    return float(atr_now / atr_prev)
