from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Literal, Dict, Any, Tuple

import numpy as np
import pandas as pd

try:
    from core.states import MarketState
except Exception:  # pragma: no cover
    MarketState = Any


Side = Literal["LONG", "SHORT"]


@dataclass
class Level:
    kind: Literal["R", "S"]
    price: float
    source: Literal["LTF", "HTF"]
    label: str = ""


@dataclass
class StopIdea:
    price: float
    reason: str


@dataclass
class Target:
    price: float
    reason: str


@dataclass
class TMLResult:
    side: Optional[Side] = None
    entry_price: Optional[float] = None

    levels: List[Level] = field(default_factory=list)

    sl: Optional[StopIdea] = None
    targets: List[Target] = field(default_factory=list)
    rr: List[float] = field(default_factory=list)

    scenarios: List[str] = field(default_factory=list)
    costs: Dict[str, Any] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)

    # NEW: validity / blocker for hard-gating OPEN
    is_valid: bool = True
    invalid_reason: str = ""


# ----------------------------
# Helpers
# ----------------------------

def _get_cols(df: pd.DataFrame) -> Tuple[str, str, str, str]:
    cols = {c.lower(): c for c in df.columns}
    for k in ("open", "high", "low", "close"):
        if k not in cols:
            raise ValueError(f"OHLCV df must have '{k}' column (case-insensitive). Found: {list(df.columns)}")
    return cols["open"], cols["high"], cols["low"], cols["close"]


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    o, h, l, c = _get_cols(df)
    high = df[h].astype(float)
    low = df[l].astype(float)
    close = df[c].astype(float)

    prev_close = close.shift(1)
    tr = np.maximum(high - low, np.maximum((high - prev_close).abs(), (low - prev_close).abs()))
    atr = tr.rolling(period, min_periods=max(2, period // 2)).mean()
    v = float(atr.iloc[-1]) if len(atr) else float("nan")
    if np.isnan(v) or v <= 0:
        v = float((high - low).rolling(5, min_periods=2).mean().iloc[-1])
    return max(v, 1e-9)


def _last_price(df: pd.DataFrame) -> float:
    _, _, _, c = _get_cols(df)
    return float(df[c].iloc[-1])


def _detect_swings(df: pd.DataFrame, left: int = 2, right: int = 2) -> Tuple[List[float], List[float]]:
    _, h, l, _ = _get_cols(df)
    high = df[h].astype(float).to_numpy()
    low = df[l].astype(float).to_numpy()
    n = len(df)

    swing_highs: List[float] = []
    swing_lows: List[float] = []

    for i in range(left, n - right):
        hh_left = high[i - left:i]
        hh_right = high[i + 1:i + 1 + right]
        ll_left = low[i - left:i]
        ll_right = low[i + 1:i + 1 + right]

        if high[i] > np.max(hh_left) and high[i] >= np.max(hh_right):
            swing_highs.append(float(high[i]))
        if low[i] < np.min(ll_left) and low[i] <= np.min(ll_right):
            swing_lows.append(float(low[i]))

    return swing_highs, swing_lows


def _merge_levels(levels: List[Level], tol: float) -> List[Level]:
    if not levels:
        return []

    levels = sorted(levels, key=lambda x: x.price)
    merged: List[Level] = []

    def better(a: Level, b: Level) -> Level:
        if a.source == "HTF" and b.source == "LTF":
            return a
        if a.source == "LTF" and b.source == "HTF":
            return b
        return a

    cur = levels[0]
    for nxt in levels[1:]:
        if abs(nxt.price - cur.price) <= tol:
            cur = better(cur, nxt)
            cur.price = (cur.price + nxt.price) / 2.0
        else:
            merged.append(cur)
            cur = nxt
    merged.append(cur)
    return merged


def _pick_levels_around(price: float, levels: List[Level], max_r: int = 2, max_s: int = 2) -> List[Level]:
    above = [lv for lv in levels if lv.price > price]
    below = [lv for lv in levels if lv.price < price]

    above = sorted(above, key=lambda x: x.price)[:max_r]
    below = sorted(below, key=lambda x: x.price, reverse=True)[:max_s]
    return above + below


def _infer_side_from_state(state: Any) -> Optional[Side]:
    try:
        name = state.name if hasattr(state, "name") else str(state)
    except Exception:
        name = str(state)

    if any(t in name.upper() for t in ("UP", "BULL", "LONG")):
        return "LONG"
    if any(t in name.upper() for t in ("DOWN", "BEAR", "SHORT")):
        return "SHORT"
    return None


def _rr(entry: float, sl: float, target: float) -> float:
    risk = abs(entry - sl)
    if risk <= 1e-12:
        return 0.0
    return abs(target - entry) / risk


def _guard_min_distance(price: float, atr: float) -> float:
    # minimum separation to avoid equals / inversion due to rounding
    return max(float(atr) * 0.10, float(price) * 0.0002)  # ~2 bps or 0.1 ATR


def _validate_invariants(side: Side, entry: float, sl: float, tp1: float, tp2: float) -> Tuple[bool, str]:
    if side == "LONG":
        if not (sl < entry):
            return False, f"LONG invariant violated: sl({sl}) !< entry({entry})"
        if tp1 and not (entry < tp1):
            return False, f"LONG invariant violated: tp1({tp1}) !> entry({entry})"
        if tp2 and not (tp1 <= tp2):
            return False, f"LONG invariant violated: tp1({tp1}) !<= tp2({tp2})"
        return True, ""
    if side == "SHORT":
        if not (entry < sl):
            return False, f"SHORT invariant violated: entry({entry}) !< sl({sl})"
        if tp1 and not (tp1 < entry):
            return False, f"SHORT invariant violated: tp1({tp1}) !< entry({entry})"
        if tp2 and not (tp2 <= tp1):
            return False, f"SHORT invariant violated: tp2({tp2}) !<= tp1({tp1})"
        return True, ""
    return False, "unknown side"


def _repair_levels_if_possible(
    side: Side,
    entry: float,
    sl: float,
    tp1: Optional[float],
    tp2: Optional[float],
    *,
    atr: float,
) -> Tuple[float, Optional[float], Optional[float], List[str]]:
    """
    "Repair-first" policy:
    - Force SL to correct side of entry (structure-based may fail in weird slices).
    - Force TP(s) to correct side. If a TP is wrong-side -> drop it.
    - Ensure ordering (tp1<=tp2 for LONG, tp2<=tp1 for SHORT). If inverted -> swap.
    """
    notes: List[str] = []
    min_d = _guard_min_distance(entry, atr)

    sl2 = float(sl)
    tp1_2 = float(tp1) if tp1 is not None else None
    tp2_2 = float(tp2) if tp2 is not None else None

    if side == "LONG":
        if not (sl2 < entry - min_d):
            sl2 = float(entry - min_d)
            notes.append("TML: SL repaired below entry (min distance)")
        if tp1_2 is not None and not (tp1_2 > entry + min_d):
            tp1_2 = None
            notes.append("TML: TP1 dropped (wrong side)")
        if tp2_2 is not None and not (tp2_2 > entry + min_d):
            tp2_2 = None
            notes.append("TML: TP2 dropped (wrong side)")
        if tp1_2 is not None and tp2_2 is not None and tp1_2 > tp2_2:
            tp1_2, tp2_2 = tp2_2, tp1_2
            notes.append("TML: TP order repaired (swap)")
        return sl2, tp1_2, tp2_2, notes

    # SHORT
    if not (entry + min_d < sl2):
        sl2 = float(entry + min_d)
        notes.append("TML: SL repaired above entry (min distance)")
    if tp1_2 is not None and not (tp1_2 < entry - min_d):
        tp1_2 = None
        notes.append("TML: TP1 dropped (wrong side)")
    if tp2_2 is not None and not (tp2_2 < entry - min_d):
        tp2_2 = None
        notes.append("TML: TP2 dropped (wrong side)")
    if tp1_2 is not None and tp2_2 is not None and tp2_2 > tp1_2:
        # for SHORT we want tp2 <= tp1 (tp2 further away, lower)
        tp1_2, tp2_2 = tp2_2, tp1_2
        notes.append("TML: TP order repaired (swap)")
    return sl2, tp1_2, tp2_2, notes


# ----------------------------
# Public API
# ----------------------------

def build_tml(
    htf_df: pd.DataFrame,
    ltf_df: pd.DataFrame,
    state: Any,
    entry: Optional[Dict[str, Any]] = None,
    conf_final: Optional[float] = None,
    deriv: Optional[Any] = None,
    psy: Optional[Any] = None,
    *,
    ltf_swing_left: int = 2,
    ltf_swing_right: int = 2,
    htf_lookback: int = 120,
    ltf_lookback: int = 240,
    merge_tol_mult_atr: float = 0.35,
    sl_buffer_atr_mult: float = 0.20,
) -> TMLResult:
    res = TMLResult()

    price = _last_price(ltf_df)

    side: Optional[Side] = None
    entry_price: Optional[float] = None

    if entry and entry.get("action") == "READY":
        side = entry.get("side") or _infer_side_from_state(state)
        entry_price = float(entry.get("price") or price)
    else:
        side = entry.get("side") if entry else _infer_side_from_state(state)
        entry_price = None

    res.side = side
    res.entry_price = entry_price

    atr_ltf = _atr(ltf_df, 14)
    tol = max(atr_ltf * merge_tol_mult_atr, price * 0.0005)

    # ----------------------------
    # LEVELS
    # ----------------------------
    ltf_cut = ltf_df.tail(ltf_lookback).copy()
    htf_cut = htf_df.tail(htf_lookback).copy()

    swing_highs, swing_lows = _detect_swings(ltf_cut, left=ltf_swing_left, right=ltf_swing_right)

    levels: List[Level] = []
    for p in swing_highs[-8:]:
        levels.append(Level(kind="R", price=float(p), source="LTF", label="LTF swing high"))
    for p in swing_lows[-8:]:
        levels.append(Level(kind="S", price=float(p), source="LTF", label="LTF swing low"))

    _, h, l, _ = _get_cols(htf_cut)
    if len(htf_cut) >= 10:
        htf_hi = float(htf_cut[h].astype(float).max())
        htf_lo = float(htf_cut[l].astype(float).min())
        levels.append(Level(kind="R", price=htf_hi, source="HTF", label=f"HTF high ({htf_lookback} bars)"))
        levels.append(Level(kind="S", price=htf_lo, source="HTF", label=f"HTF low ({htf_lookback} bars)"))

    levels = _merge_levels(levels, tol=tol)
    res.levels = _pick_levels_around(price, levels, max_r=2, max_s=2)

    # No active entry => info-only
    if not (entry and entry.get("action") == "READY" and side and entry_price is not None):
        res.notes.append("TML: no active entry (READY) — showing key levels only.")
        return res

    # ----------------------------
    # SL (structure-based)
    # ----------------------------
    if side == "LONG":
        last_swing = swing_lows[-1] if swing_lows else float(ltf_cut[_get_cols(ltf_cut)[2]].astype(float).min())
        sl_price = float(last_swing) - (atr_ltf * sl_buffer_atr_mult)
        res.sl = StopIdea(price=float(sl_price), reason="Below last LTF swing low (+ATR buffer)")
    else:
        last_swing = swing_highs[-1] if swing_highs else float(ltf_cut[_get_cols(ltf_cut)[1]].astype(float).max())
        sl_price = float(last_swing) + (atr_ltf * sl_buffer_atr_mult)
        res.sl = StopIdea(price=float(sl_price), reason="Above last LTF swing high (+ATR buffer)")

    # ----------------------------
    # TARGETS (T1/T2 from structure)
    # ----------------------------
    if side == "LONG":
        candidates = sorted([lv.price for lv in levels if lv.price > entry_price])
    else:
        candidates = sorted([lv.price for lv in levels if lv.price < entry_price], reverse=True)

    targets: List[Target] = []
    if len(candidates) >= 1:
        targets.append(Target(price=float(candidates[0]), reason="T1: nearest structure level"))
    if len(candidates) >= 2:
        targets.append(Target(price=float(candidates[1]), reason="T2: next structure level"))

    # Fallback: 1R
    if not targets:
        risk = abs(entry_price - res.sl.price)
        if risk <= 1e-12:
            risk = _guard_min_distance(entry_price, atr_ltf)
        if side == "LONG":
            targets.append(Target(price=float(entry_price + risk), reason="T1: fallback 1R"))
        else:
            targets.append(Target(price=float(entry_price - risk), reason="T1: fallback 1R"))

    # ----------------------------
    # INVARIANTS: repair or invalidate
    # ----------------------------
    if res.sl is None:
        res.is_valid = False
        res.invalid_reason = "TML missing SL"
        res.notes.append("TML INVALID: missing SL")
        return res

    tp1 = float(targets[0].price) if len(targets) >= 1 else None
    tp2 = float(targets[1].price) if len(targets) >= 2 else None

    sl_fixed, tp1_fixed, tp2_fixed, fix_notes = _repair_levels_if_possible(
        side=side,
        entry=float(entry_price),
        sl=float(res.sl.price),
        tp1=tp1,
        tp2=tp2,
        atr=atr_ltf,
    )
    for n in fix_notes:
        res.notes.append(n)

    res.sl = StopIdea(price=float(sl_fixed), reason=res.sl.reason)

    # rebuild targets from fixed values
    fixed_targets: List[Target] = []
    if tp1_fixed is not None:
        fixed_targets.append(Target(price=float(tp1_fixed), reason=targets[0].reason))
    if tp2_fixed is not None:
        fixed_targets.append(Target(price=float(tp2_fixed), reason=(targets[1].reason if len(targets) > 1 else "T2")))
    if not fixed_targets:
        # if both TPs dropped, enforce at least 1R fallback in correct direction using fixed SL
        risk = abs(float(entry_price) - float(res.sl.price))
        if risk <= 1e-12:
            risk = _guard_min_distance(entry_price, atr_ltf)
        if side == "LONG":
            fixed_targets.append(Target(price=float(entry_price + risk), reason="T1: fallback 1R (post-fix)"))
        else:
            fixed_targets.append(Target(price=float(entry_price - risk), reason="T1: fallback 1R (post-fix)"))

    res.targets = fixed_targets

    # Final validation
    tp1_v = float(res.targets[0].price) if len(res.targets) >= 1 else 0.0
    tp2_v = float(res.targets[1].price) if len(res.targets) >= 2 else tp1_v
    ok, why = _validate_invariants(side, float(entry_price), float(res.sl.price), tp1_v, tp2_v)
    if not ok:
        res.is_valid = False
        res.invalid_reason = why
        res.notes.append(f"TML INVALID: {why}")

    # RR
    res.rr = [_rr(float(entry_price), float(res.sl.price), float(t.price)) for t in res.targets]

    # Scenarios
    t1 = float(res.targets[0].price)
    if side == "LONG":
        res.scenarios = [
            f"A) If rejection at T1 ({t1:,.2f}) → consider partial close / tighten SL.",
            f"B) If break & hold above T1 ({t1:,.2f}) → aim for T2 (if present).",
            "C) If momentum fades / return into range → consider time-based exit.",
        ]
    else:
        res.scenarios = [
            f"A) If bounce at T1 ({t1:,.2f}) → consider partial close / tighten SL.",
            f"B) If break & hold below T1 ({t1:,.2f}) → aim for T2 (if present).",
            "C) If momentum fades / return into range → consider time-based exit.",
        ]

    res.costs = {
        "fee_note": "Set your exchange fee in config if needed",
        "slippage_note": "Assume 0.5–2 bps on liquid pairs (rough)",
    }

    if conf_final is not None:
        res.notes.append(f"Confidence(final): {float(conf_final):.0f}")

    return res
