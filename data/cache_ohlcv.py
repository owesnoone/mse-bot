from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

import pandas as pd


@dataclass
class CacheCfg:
    root: str = "data_cache/ohlcv"


def _safe_name(symbol: str) -> str:
    return symbol.replace("/", "_").replace(":", "_")


def cache_path(cfg: CacheCfg, symbol: str, tf: str) -> str:
    os.makedirs(cfg.root, exist_ok=True)
    return os.path.join(cfg.root, f"{_safe_name(symbol)}__{tf}.parquet")


def load_cached(cfg: CacheCfg, symbol: str, tf: str) -> Optional[pd.DataFrame]:
    path = cache_path(cfg, symbol, tf)
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_parquet(path)
        if "ts" in df.columns:
            df = df.set_index("ts")
            df.index = pd.to_datetime(df.index, utc=True)
        return df.sort_index()
    except Exception:
        return None


def save_cached(cfg: CacheCfg, symbol: str, tf: str, df: pd.DataFrame) -> None:
    path = cache_path(cfg, symbol, tf)
    d = df.copy()
    if d.index.name != "ts":
        d = d.copy()
        d.index.name = "ts"
    out = d.reset_index().rename(columns={d.index.name: "ts"})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    out.to_parquet(path, index=False)
