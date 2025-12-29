# core/scenario/impl_v1.py (UPDATED: adds safe invalidation debounce + "invalidate only from ACTIVE/WEAKENING")
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import pandas as pd

from core.features import structure_bias, impulse_score, volume_confirmation, compression_score
from core.scenario.types import (
    ScenarioContext,
    ScenarioSnapshot,
    ScenarioState,
    Side,
    InvalidationReason,
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _has_cols(df: pd.DataFrame, cols: tuple[str, ...]) -> bool:
    try:
        return all(c in df.columns for c in cols)
    except Exception:
        return False


def _safe_len(df: pd.DataFrame) -> int:
    try:
        return int(len(df))
    except Exception:
        return 0


def _prev_closes(df: pd.DataFrame, n: int = 3) -> list[float]:
    try:
        return [float(x) for x in df["close"].tail(n).tolist()]
    except Exception:
        return []


def _compute_feats(df: pd.DataFrame) -> dict[str, float]:
    if df is None or _safe_len(df) < 60 or not _has_cols(df, ("open", "high", "low", "close", "volume")):
        return {"bias": 0, "impulse": 0.0, "vol": 0.0, "compression": 1.0}

    b = float(structure_bias(df))
    i = float(impulse_score(df, 20))
    v = float(volume_confirmation(df, 20))
    c = float(compression_score(df, 50))
    return {"bias": b, "impulse": i, "vol": v, "compression": c}


def _side_from_bias(bias: float) -> Optional[Side]:
    if bias > 0:
        return "LONG"
    if bias < 0:
        return "SHORT"
    return None


def _key_levels(htf_df: pd.DataFrame, mtf_df: pd.DataFrame) -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        htf_cut = htf_df.tail(120)
        out["htf_high"] = float(htf_cut["high"].max())
        out["htf_low"] = float(htf_cut["low"].min())
    except Exception:
        pass

    try:
        mtf_cut = mtf_df.tail(80)
        out["mtf_range_high"] = float(mtf_cut["high"].max())
        out["mtf_range_low"] = float(mtf_cut["low"].min())
    except Exception:
        pass

    try:
        mtf_cut = mtf_df.tail(40)
        out["mtf_pivot"] = float(mtf_cut["close"].rolling(20).mean().iloc[-1])
    except Exception:
        pass

    return out


def _invalidated_reason(
    *,
    side: Side,
    htf_feats: dict[str, float],
    mtf_feats: dict[str, float],
    mtf_df: pd.DataFrame,
    key_levels: dict[str, float],
) -> tuple[bool, InvalidationReason, bool, str]:
    """
    Returns: (hit, reason_enum, is_hard, text)
    HARD meaning: "idea broken" (HTF+MTF bias flip against side).
    SOFT meaning: acceptance fail / local break.
    """
    closes = _prev_closes(mtf_df, 3)
    if len(closes) < 3:
        return False, InvalidationReason.UNKNOWN, False, ""

    mtf_bias = float(mtf_feats.get("bias", 0.0))
    htf_bias = float(htf_feats.get("bias", 0.0))
    lvl_low = key_levels.get("mtf_range_low")
    lvl_high = key_levels.get("mtf_range_high")

    # HARD: HTF+MTF bias flip against side
    if side == "LONG" and (htf_bias < 0 and mtf_bias < 0):
        return True, InvalidationReason.HARD_BIAS_FLIP, True, "HARD: HTF+MTF bias flip against LONG"
    if side == "SHORT" and (htf_bias > 0 and mtf_bias > 0):
        return True, InvalidationReason.HARD_BIAS_FLIP, True, "HARD: HTF+MTF bias flip against SHORT"

    # SOFT: acceptance (2 closes beyond range boundary + mtf bias against)
    if side == "LONG":
        if lvl_low is not None:
            if closes[-1] < float(lvl_low) and closes[-2] < float(lvl_low) and mtf_bias < 0:
                return True, InvalidationReason.ACCEPTANCE_FAIL, False, "SOFT: acceptance below range_low + mtf bias flip"
        return False, InvalidationReason.UNKNOWN, False, ""

    if side == "SHORT":
        if lvl_high is not None:
            if closes[-1] > float(lvl_high) and closes[-2] > float(lvl_high) and mtf_bias > 0:
                return True, InvalidationReason.ACCEPTANCE_FAIL, False, "SOFT: acceptance above range_high + mtf bias flip"
        return False, InvalidationReason.UNKNOWN, False, ""

    return False, InvalidationReason.UNKNOWN, False, ""


class ScenarioEngineV1:
    """
    Safe vNext upgrade:
      - INVALIDATED only from ACTIVE/WEAKENING
      - debounce: SOFT requires 2 hits, HARD invalidates immediately
      - keeps original entry/phase logic intact (no READY/OPEN changes)
    """

    def __init__(
        self,
        *,
        confirm_mtf_bars: int = 2,
        weaken_no_cont_bars: int = 6,
        soft_invalidation_hits: int = 2,
    ):
        self.confirm_mtf_bars = int(confirm_mtf_bars)
        self.weaken_no_cont_bars = int(weaken_no_cont_bars)
        self.soft_invalidation_hits = max(2, int(soft_invalidation_hits))

    def evaluate(
        self,
        *,
        ctx: ScenarioContext,
        htf_df: pd.DataFrame,
        mtf_df: pd.DataFrame,
        deriv: Any | None,
        prev: ScenarioSnapshot | None,
    ) -> ScenarioSnapshot:
        ts = _utc_iso()

        htf_feats = _compute_feats(htf_df)
        mtf_feats = _compute_feats(mtf_df)

        side = _side_from_bias(htf_feats.get("bias", 0.0))
        key_lvls = _key_levels(htf_df, mtf_df)

        reasons: list[str] = []
        reasons.append(
            f"HTF bias={int(htf_feats.get('bias', 0))} imp={htf_feats.get('impulse', 0.0):.2f} comp={htf_feats.get('compression', 1.0):.2f}"
        )
        reasons.append(
            f"MTF bias={int(mtf_feats.get('bias', 0))} imp={mtf_feats.get('impulse', 0.0):.2f} vol={mtf_feats.get('vol', 0.0):.2f}"
        )

        state = ScenarioState.NONE
        phase = "none"

        # memory counters
        bars_alive = (prev.bars_alive + 1) if prev else 0
        weak_bars = (prev.weak_bars) if prev else 0
        inv_hits = (prev.invalidation_hits) if prev else 0
        inv_reason = prev.invalidation_reason if prev else None
        inv_is_hard = bool(prev.invalidation_is_hard) if prev else False

        # BUILDING
        building = (mtf_feats.get("compression", 1.0) < 0.92) and (mtf_feats.get("impulse", 0.0) < 1.15)
        if building and side is not None:
            state = ScenarioState.BUILDING
            phase = "build"
            reasons.append("BUILDING: compression high, impulse muted")

        # CONFIRMED
        mtf_bias = int(mtf_feats.get("bias", 0))
        htf_bias = int(htf_feats.get("bias", 0))
        if side is not None and htf_bias != 0 and mtf_bias == htf_bias:
            pivot = key_lvls.get("mtf_pivot", None)
            closes = _prev_closes(mtf_df, 3)
            hold_ok = False
            if pivot is not None and len(closes) >= 3:
                if side == "LONG":
                    hold_ok = closes[-1] >= pivot and closes[-2] >= pivot
                else:
                    hold_ok = closes[-1] <= pivot and closes[-2] <= pivot
            if hold_ok:
                state = ScenarioState.CONFIRMED
                phase = "build"
                reasons.append("CONFIRMED: HTF/MTF aligned + hold around pivot")

        # ACTIVE
        if state in (ScenarioState.CONFIRMED, ScenarioState.BUILDING) and side is not None:
            exp = (mtf_feats.get("impulse", 0.0) >= 1.15) and (mtf_feats.get("vol", 0.0) >= 0.55)
            if exp:
                state = ScenarioState.ACTIVE
                phase = "release"
                reasons.append("ACTIVE: expansion (impulse+vol)")

        # WEAKENING
        if prev and prev.state in (ScenarioState.ACTIVE, ScenarioState.WEAKENING) and side is not None:
            weak = (mtf_feats.get("impulse", 0.0) < 1.05) or (mtf_feats.get("vol", 0.0) < 0.45)
            if weak:
                state = ScenarioState.WEAKENING
                phase = "exhaustion"
                weak_bars = (prev.weak_bars + 1)
                reasons.append("WEAKENING: momentum/volume fading")
            else:
                weak_bars = 0  # recovered

            # weak timeout -> invalidated (SOFT time-based)
            if weak_bars >= self.weaken_no_cont_bars:
                state = ScenarioState.INVALIDATED
                phase = "invalidated"
                inv_reason = InvalidationReason.TIME_EXPIRED
                inv_is_hard = False
                reasons.append("INVALIDATED: WEAKENING timeout (TIME_EXPIRED)")

        # INVALIDATION CHECK (ONLY from ACTIVE/WEAKENING)
        can_invalidate = prev is not None and prev.state in (ScenarioState.ACTIVE, ScenarioState.WEAKENING)
        if can_invalidate and side is not None and state != ScenarioState.INVALIDATED:
            hit, r_enum, is_hard, txt = _invalidated_reason(
                side=side,
                htf_feats=htf_feats,
                mtf_feats=mtf_feats,
                mtf_df=mtf_df,
                key_levels=key_lvls,
            )
            if hit:
                if is_hard:
                    state = ScenarioState.INVALIDATED
                    phase = "invalidated"
                    inv_hits = self.soft_invalidation_hits  # force final
                    inv_reason = r_enum
                    inv_is_hard = True
                    reasons.append(f"INVALIDATED: {txt}")
                else:
                    inv_hits = int(prev.invalidation_hits) + 1
                    inv_reason = r_enum
                    inv_is_hard = False
                    reasons.append(f"SOFT invalidation hit {inv_hits}/{self.soft_invalidation_hits}: {txt}")
                    if inv_hits >= self.soft_invalidation_hits:
                        state = ScenarioState.INVALIDATED
                        phase = "invalidated"
                        reasons.append("INVALIDATED: SOFT debounce threshold reached")
                    else:
                        # warning state stays WEAKENING (does not kill immediately)
                        state = ScenarioState.WEAKENING
                        phase = "exhaustion"

            else:
                inv_hits = 0
                inv_reason = None
                inv_is_hard = False

        if side is None and building:
            state = ScenarioState.BUILDING
            phase = "build"
            reasons.append("BUILDING (side=None): compression only")

        return ScenarioSnapshot(
            state=state,
            side=side,
            phase=phase,
            key_levels=key_lvls,
            reasons=reasons[:10],
            ts_utc=ts,
            bars_alive=int(bars_alive),
            weak_bars=int(weak_bars),
            invalidation_hits=int(inv_hits),
            invalidation_reason=inv_reason,
            invalidation_is_hard=bool(inv_is_hard),
        )
