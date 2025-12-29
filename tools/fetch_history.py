# tools/fetch_history.py - Fetch and cache OHLCV history for multiple symbols/TFs
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from typing import List

import ccxt
import pandas as pd

from data.cache_ohlcv import CacheCfg, save_cached


def _tf_ms(tf: str) -> int:
    tf = tf.lower().strip()
    if tf.endswith("m"):
        return int(tf[:-1]) * 60 * 1000
    if tf.endswith("h"):
        return int(tf[:-1]) * 3600 * 1000
    if tf.endswith("d"):
        return int(tf[:-1]) * 86400 * 1000
    raise ValueError(f"Unsupported timeframe: {tf}")


def fetch_ohlcv_range(
    exchange: ccxt.Exchange,
    symbol: str,
    tf: str,
    start: datetime,
    end: datetime,
    limit: int = 1000,
) -> pd.DataFrame:
    tf_ms = _tf_ms(tf)
    since = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)

    all_rows = []
    while since < end_ms:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=tf, since=since, limit=limit)
        if not ohlcv:
            break
        all_rows.extend(ohlcv)
        last_ts = ohlcv[-1][0]
        # Advance by one bar to avoid duplicates
        next_since = last_ts + tf_ms
        if next_since <= since:
            break
        since = next_since
    if not all_rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

    df = pd.DataFrame(all_rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.set_index("ts")
    df = df[df.index <= end]
    return df


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--tfs", nargs="+", required=True)
    parser.add_argument("--start", required=True, help="ISO or YYYY-MM-DD UTC")
    parser.add_argument("--end", required=True, help="ISO or YYYY-MM-DD UTC")
    parser.add_argument("--cache-root", default="data_cache/ohlcv")
    parser.add_argument("--exchange", default="binance")
    args = parser.parse_args()

    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc)

    ex_cls = getattr(ccxt, args.exchange)
    ex = ex_cls({"enableRateLimit": True})

    cache_cfg = CacheCfg(root=args.cache_root)

    for symbol in args.symbols:
        for tf in args.tfs:
            print(f"[FETCH] {symbol} {tf} {start.date()} -> {end.date()}")
            df = fetch_ohlcv_range(ex, symbol, tf, start, end)
            print(f"[FETCH] rows: {len(df)}")
            save_cached(cache_cfg, symbol, tf, df)


if __name__ == "__main__":
    main()
