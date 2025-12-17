from __future__ import annotations
from dataclasses import dataclass
import math
import time
import requests


@dataclass
class DerivFeatures:
    funding_now: float
    funding_z: float
    oi_now: float
    oi_change: float      # pct change vs prev point
    oi_z: float


def _zscore(series: list[float], window: int) -> float:
    if not series:
        return 0.0
    w = series[-window:] if len(series) >= window else series[:]
    if len(w) < 5:
        return 0.0
    mean = sum(w) / len(w)
    var = sum((x - mean) ** 2 for x in w) / (len(w) - 1)
    std = math.sqrt(var) if var > 0 else 0.0
    if std == 0.0:
        return 0.0
    return (w[-1] - mean) / std


def _auto_symbol_to_binance(symbol: str) -> str:
    # "BTC/USDT" -> "BTCUSDT"
    s = symbol.replace(":", "/")
    base, quote = s.split("/")
    return f"{base}{quote}"


def fetch_binance_usdm_funding_history(symbol: str, limit: int = 200) -> list[float]:
    # https://fapi.binance.com/fapi/v1/fundingRate
    url = "https://fapi.binance.com/fapi/v1/fundingRate"
    params = {"symbol": symbol, "limit": min(int(limit), 1000)}
    r = requests.get(url, params=params, timeout=10)
    r.raise_for_status()
    data = r.json()
    # fundingRate comes as string
    return [float(x["fundingRate"]) for x in data if "fundingRate" in x]


def fetch_binance_usdm_oi_history(symbol: str, period: str = "5m", limit: int = 200) -> list[float]:
    # https://fapi.binance.com/futures/data/openInterestHist
    url = "https://fapi.binance.com/futures/data/openInterestHist"
    params = {
        "symbol": symbol,
        "period": period,
        "limit": min(int(limit), 500),
    }
    r = requests.get(url, params=params, timeout=10)
    r.raise_for_status()
    data = r.json()
    # sumOpenInterest comes as string
    return [float(x["sumOpenInterest"]) for x in data if "sumOpenInterest" in x]


def compute_deriv_features(
    symbol_tv: str,
    oi_period: str = "5m",
    oi_limit: int = 200,
    funding_limit: int = 200,
    z_window: int = 120
) -> DerivFeatures:
    sym = _auto_symbol_to_binance(symbol_tv)

    funding = fetch_binance_usdm_funding_history(sym, funding_limit)
    oi = fetch_binance_usdm_oi_history(sym, oi_period, oi_limit)

    funding_now = funding[-1] if funding else 0.0
    funding_z = _zscore(funding, z_window)

    oi_now = oi[-1] if oi else 0.0
    if len(oi) >= 2 and oi[-2] != 0:
        oi_change = (oi[-1] - oi[-2]) / oi[-2]
    else:
        oi_change = 0.0
    oi_z = _zscore(oi, z_window)

    return DerivFeatures(
        funding_now=funding_now,
        funding_z=funding_z,
        oi_now=oi_now,
        oi_change=oi_change,
        oi_z=oi_z,
    )
