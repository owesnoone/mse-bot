from __future__ import annotations
import ccxt
import pandas as pd

def make_exchange(name: str, use_keys: bool, api_key: str, api_secret: str):
    ex_cls = getattr(ccxt, name)
    ex = ex_cls({
        "enableRateLimit": True,
    })
    if use_keys:
        ex.apiKey = api_key
        ex.secret = api_secret
    return ex

def fetch_ohlcv_df(ex, symbol: str, timeframe: str, limit: int = 300) -> pd.DataFrame:
    data = ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
    df = pd.DataFrame(data, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms")
    return df
