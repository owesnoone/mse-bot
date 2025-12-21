# core/breakout.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Literal, Tuple
import numpy as np
import pandas as pd

Side = Literal["UP", "DOWN"]


@dataclass
class BreakoutEvent:
    direction: Side
    level: float
    close: float
    strength: float  # 0..1
    reason: str


def _get_cols(df: pd.DataFrame) -> Tuple[str, str, str, str]:
    cols = {c.lower(): c for c in df.columns}
    for k in ("open", "high", "low", "close"):
        if k not in cols:
            raise ValueError(f"df must have OHLC columns: {list(df.columns)}")
    return cols["open"], cols["high"], cols["low"], cols["close"]


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    o, h, l, c = _get_cols(df)
    high = df[h].astype(float)
    low = df[l].astype(float)
    close = df[c].astype(float)
    prev_close = close.shift(1)
    tr = np.maximum(high - low, np.maximum((high - prev_close).abs(), (low - prev_close).abs()))
    atr = tr.rolling(period, min_periods=max(2, period // 2)).mean().iloc[-1]
    if not np.isfinite(atr) or atr <= 0:
        atr = float((high - low).rolling(5, min_periods=2).mean().iloc[-1])
    return max(float(atr), 1e-9)


def detect_breakout(
    htf_df: pd.DataFrame,
    *,
    lookback: int = 80,
    atr_mult: float = 0.35,
    impulse_atr_mult: float = 0.9,
) -> Optional[BreakoutEvent]:
    """
    Breakout вверх: close > max(high[lookback]) + atr*atr_mult и последний бар импульсный
    Breakout вниз: close < min(low[lookback]) - atr*atr_mult и последний бар импульсный
    """
    if len(htf_df) < lookback + 5:
        return None

    o, h, l, c = _get_cols(htf_df)
    cut = htf_df.tail(lookback + 1).copy()

    range_hi = float(cut[h].astype(float).iloc[:-1].max())
    range_lo = float(cut[l].astype(float).iloc[:-1].min())

    close = float(cut[c].astype(float).iloc[-1])
    open_ = float(cut[o].astype(float).iloc[-1])
    high_ = float(cut[h].astype(float).iloc[-1])
    low_ = float(cut[l].astype(float).iloc[-1])

    atr = _atr(htf_df, 14)
    buffer_ = atr * atr_mult

    candle_range = max(high_ - low_, 1e-9)
    body = abs(close - open_)
    impulse_ok = (candle_range >= atr * impulse_atr_mult) or (body >= atr * impulse_atr_mult)

    if close > (range_hi + buffer_) and impulse_ok:
        strength = min(1.0, (close - (range_hi + buffer_)) / (atr * 2.0))
        return BreakoutEvent(
            direction="UP",
            level=range_hi,
            close=close,
            strength=float(strength),
            reason="HTF range breakout + impulse candle",
        )

    if close < (range_lo - buffer_) and impulse_ok:
        strength = min(1.0, ((range_lo - buffer_) - close) / (atr * 2.0))
        return BreakoutEvent(
            direction="DOWN",
            level=range_lo,
            close=close,
            strength=float(strength),
            reason="HTF range breakout + impulse candle",
        )

    return None
