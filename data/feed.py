# data/feed.py
from __future__ import annotations

import ccxt
import pandas as pd


def make_exchange(name: str, use_keys: bool, api_key: str, api_secret: str):
    ex_cls = getattr(ccxt, name)
    ex = ex_cls({"enableRateLimit": True})
    if use_keys:
        ex.apiKey = api_key
        ex.secret = api_secret
    return ex


def fetch_ohlcv_df(ex, symbol: str, timeframe: str, limit: int = 300) -> pd.DataFrame:
    """
    Returns df with:
      - columns: ts (datetime UTC), open, high, low, close, volume, timestamp (epoch seconds)
      - index: ts (datetime UTC)
    """
    data = ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
    df = pd.DataFrame(data, columns=["ts_ms", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts_ms"], unit="ms", utc=True)
    df["timestamp"] = (df["ts"].astype("int64") // 10**9).astype("int64")
    df = df.drop(columns=["ts_ms"])
    df = df.set_index("ts")
    return df
