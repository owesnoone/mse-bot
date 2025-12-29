import ccxt
import pandas as pd


def make_exchange(name: str, use_keys: bool, api_key: str, api_secret: str):
    if not name:
        raise ValueError("exchange.name is required")
    if not hasattr(ccxt, name):
        raise ValueError(f"exchange '{name}' not found in ccxt")
    cls = getattr(ccxt, name)
    cfg = {"enableRateLimit": True}
    if use_keys:
        cfg["apiKey"] = api_key
        cfg["secret"] = api_secret
    return cls(cfg)


def fetch_ohlcv_df(exchange, symbol: str, timeframe: str, limit: int = 300):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        df = pd.DataFrame(ohlcv, columns=["ts", "open", "high", "low", "close", "volume"])
        df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
        df.set_index("ts", inplace=True)
        return df
    except Exception:
        return None
