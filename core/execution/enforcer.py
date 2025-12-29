# core/execution/enforcer.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class EnforceResult:
    exit_price: float
    reason: str


def r_multiple(side: str, entry: float, sl: float, exit_price: float) -> float:
    risk = abs(float(entry) - float(sl))
    if risk <= 1e-12:
        return 0.0
    s = str(side).upper()
    if s == "LONG":
        return (float(exit_price) - float(entry)) / risk
    if s == "SHORT":
        return (float(entry) - float(exit_price)) / risk
    return 0.0


def price_at_r(side: str, entry: float, sl: float, target_r: float) -> Optional[float]:
    risk = abs(float(entry) - float(sl))
    if risk <= 1e-12:
        return None
    s = str(side).upper()
    if s == "LONG":
        return float(entry) + float(target_r) * risk
    if s == "SHORT":
        return float(entry) - float(target_r) * risk
    return None


def enforce_min_exit_r(side: str, entry: float, sl: float, desired_exit: float, min_exit_r: float) -> float:
    risk = abs(float(entry) - float(sl))
    if risk <= 1e-12:
        return float(desired_exit)
    r_floor = max(float(min_exit_r or 0.0), 0.0)
    s = str(side).upper()
    if s == "LONG":
        floor_px = float(entry) + r_floor * risk
        return max(float(desired_exit), floor_px)
    if s == "SHORT":
        ceil_px = float(entry) - r_floor * risk
        return min(float(desired_exit), ceil_px)
    return float(desired_exit)


def enforce_exit_with_meta(
    *,
    side: str,
    entry: float,
    sl: float,
    desired_exit: float,
    meta: Dict[str, Any] | None,
) -> EnforceResult:
    """
    Applies meta-driven constraints to an exit price:
      - early_cut_r: force exact exit at target R (usually negative)
      - min_exit_r / be_buffer_r: floor the exit at >= +R (for LONG) / <= -R (for SHORT)
    """
    meta = meta or {}

    # 1) Early hard cut has highest priority
    if "early_cut_r" in meta and meta["early_cut_r"] is not None:
        px = price_at_r(side, entry, sl, float(meta["early_cut_r"]))
        if px is not None:
            return EnforceResult(exit_price=float(px), reason=f"enforce_early_cut_r={float(meta['early_cut_r']):.3f}")

    # 2) Floor at min_exit_r / be_buffer_r
    min_r = float(meta.get("min_exit_r") or 0.0)
    be_buf = float(meta.get("be_buffer_r") or 0.0)
    floor_r = max(min_r, be_buf, 0.0)
    if floor_r > 0:
        px = enforce_min_exit_r(side, entry, sl, float(desired_exit), floor_r)
        if abs(px - float(desired_exit)) > 1e-12:
            return EnforceResult(exit_price=float(px), reason=f"enforce_min_exit_r={floor_r:.3f}")

    return EnforceResult(exit_price=float(desired_exit), reason="enforce_none")
