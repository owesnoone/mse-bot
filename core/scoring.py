from __future__ import annotations
from dataclasses import dataclass

@dataclass
class MSEFeatures:
    bias: int                 # -1/0/+1
    impulse: float            # ~0..big
    vol_conf: float           # <1 low, >1 high
    compression: float        # <1 compress, >1 expand

def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))

def confidence_from_feats(f: MSEFeatures) -> int:
    conf = 0.0

    # Structure
    conf += 35.0 if f.bias != 0 else 10.0

    # Impulse (ATR-normalized)
    conf += clamp((f.impulse - 1.0) * 15.0, 0.0, 25.0)
    if f.impulse >= 2.0:
        conf += 8.0

    # Volume confirmation (robust)
    if f.vol_conf <= 0.05:
        # likely incomplete candle / bad volume -> don't over-penalize
        conf -= 6.0
    elif f.vol_conf > 1.2:
        conf += 12.0
    elif f.vol_conf < 0.6:
        conf -= 20.0
    elif f.vol_conf < 0.9:
        conf -= 8.0

    # Volatility regime penalties
    if f.bias == 0 and f.compression > 1.25:
        conf -= 20.0
    elif f.compression > 1.6:
        conf -= 10.0  # high-vol regime even with structure

    return int(clamp(conf, 0.0, 100.0))
