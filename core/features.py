from __future__ import annotations
import numpy as np
import pandas as pd

def _atr(df: pd.DataFrame, period: int = 14) -> float:
    h, l, c = df["high"].values, df["low"].values, df["close"].values
    prev_c = np.roll(c, 1)
    prev_c[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    atr = pd.Series(tr).rolling(period).mean().iloc[-1]
    return float(atr) if np.isfinite(atr) else float(pd.Series(tr).mean())

def _swing_points(close: np.ndarray, lookback: int = 3):
    # простой свинг-детектор: локальные экстремумы
    highs, lows = [], []
    for i in range(lookback, len(close) - lookback):
        window = close[i - lookback:i + lookback + 1]
        if close[i] == window.max():
            highs.append(i)
        if close[i] == window.min():
            lows.append(i)
    return highs, lows

def structure_bias(df: pd.DataFrame) -> int:
    """
    +1: скорее up-структура (HH/HL), -1: down (LL/LH), 0: неопределённо
    """
    c = df["close"].values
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
    Импульс: отношение последнего движения к ATR.
    """
    if len(df) < period + 2:
        return 0.0
    atr = _atr(df, 14)
    if atr <= 0:
        return 0.0
    last = df["close"].iloc[-1]
    prev = df["close"].iloc[-period]
    move = abs(last - prev)
    return float(move / atr)

def volume_confirmation(df: pd.DataFrame, period: int = 20) -> float:
    """
    >1: объём выше среднего, <1: ниже среднего
    """
    v = df["volume"]
    if len(v) < period + 1:
        return 1.0
    avg = v.rolling(period).mean().iloc[-2]
    cur = v.iloc[-1]
    if avg == 0 or not np.isfinite(avg):
        return 1.0
    return float(cur / avg)

def compression_score(df: pd.DataFrame, period: int = 50) -> float:
    """
    Сжатие: ATR сейчас / ATR раньше. <1 = сжатие, >1 = расширение
    """
    if len(df) < period + 30:
        return 1.0
    atr_now = _atr(df.iloc[-80:], 14)
    atr_prev = _atr(df.iloc[-160:-80], 14)
    if atr_prev <= 0:
        return 1.0
    return float(atr_now / atr_prev)
