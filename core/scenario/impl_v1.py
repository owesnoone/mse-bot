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
    InvalidationSeverity,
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
        return {"bias": 0, "impulse": 0.0, "vol": 1.0, "compression": 1.0}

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


def _invalidation_signal(
    *,
    side: Side,
    htf_feats: dict[str, float],
    mtf_feats: dict[str, float],
    mtf_df: pd.DataFrame,
    key_levels: dict[str, float],
) -> tuple[bool, InvalidationSeverity, InvalidationReason, str]:
    closes = _prev_closes(mtf_df, 3)
    if len(closes) < 3:
        return False, InvalidationSeverity.SOFT, InvalidationReason.NONE, ""

    htf_bias = float(htf_feats.get("bias", 0.0))
    mtf_bias = float(mtf_feats.get("bias", 0.0))

    lvl_low = key_levels.get("mtf_range_low")
    lvl_high = key_levels.get("mtf_range_high")

    # HARD flip
    if side == "LONG" and htf_bias < 0 and mtf_bias < 0:
        return True, InvalidationSeverity.HARD, InvalidationReason.HARD_BIAS_FLIP, "HTF+MTF bias flip vs LONG"
    if side == "SHORT" and htf_bias > 0 and mtf_bias > 0:
        return True, InvalidationSeverity.HARD, InvalidationReason.HARD_BIAS_FLIP, "HTF+MTF bias flip vs SHORT"

    # SOFT acceptance
    if side == "LONG" and lvl_low is not None:
        if closes[-1] < float(lvl_low) and closes[-2] < float(lvl_low) and mtf_bias < 0:
            return True, InvalidationSeverity.SOFT, InvalidationReason.SOFT_ACCEPTANCE_FAIL, "Acceptance below range_low + local flip"

    if side == "SHORT" and lvl_high is not None:
        if closes[-1] > float(lvl_high) and closes[-2] > float(lvl_high) and mtf_bias > 0:
            return True, InvalidationSeverity.SOFT, InvalidationReason.SOFT_ACCEPTANCE_FAIL, "Acceptance above range_high + local flip"

    return False, InvalidationSeverity.SOFT, InvalidationReason.NONE, ""


class ScenarioEngineV1:
    """
    Contract:
      - INVALIDATED only from ACTIVE/WEAKENING
      - HARD => immediate
      - SOFT => debounced hits (>= soft_invalidation_hits)
      - WEAKENING exhaustion => INVALIDATED
    """

    def __init__(
        self,
        *,
        weaken_no_cont_bars: int = 6,
        soft_invalidation_hits: int = 2,
    ):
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

        reasons: list[str] = [
            f"HTF bias={int(htf_feats.get('bias', 0))} imp={htf_feats.get('impulse', 0.0):.2f} comp={htf_feats.get('compression', 1.0):.2f}",
            f"MTF bias={int(mtf_feats.get('bias', 0))} imp={mtf_feats.get('impulse', 0.0):.2f} vol={mtf_feats.get('vol', 1.0):.2f}",
        ]

        prev_side = prev.side if prev else None
        same_side = (prev_side is not None and side is not None and prev_side == side)

        bars_alive = int(prev.bars_alive) if (prev and same_side) else 0
        weak_bars = int(prev.weak_bars) if (prev and same_side) else 0
        inv_hits = int(prev.invalidation_hits) if (prev and same_side) else 0

        state = ScenarioState.NONE
        phase = "none"

        # BUILDING
        building = (mtf_feats.get("compression", 1.0) < 0.92) and (mtf_feats.get("impulse", 0.0) < 1.15)
        if building and side is not None:
            state = ScenarioState.BUILDING
            phase = "build"
            reasons.append("BUILDING: compression + muted impulse")

        # CONFIRMED: alignment + pivot hold
        mtf_bias = int(mtf_feats.get("bias", 0))
        htf_bias = int(htf_feats.get("bias", 0))
        if side is not None and htf_bias != 0 and mtf_bias == htf_bias:
            pivot = key_lvls.get("mtf_pivot")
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
                reasons.append("CONFIRMED: aligned + pivot hold")

        # ACTIVE: expansion
        if state in (ScenarioState.CONFIRMED, ScenarioState.BUILDING) and side is not None:
            exp = (mtf_feats.get("impulse", 0.0) >= 1.15) and (mtf_feats.get("vol", 1.0) >= 0.55)
            if exp:
                state = ScenarioState.ACTIVE
                phase = "release"
                reasons.append("ACTIVE: impulse+vol expansion")

        # WEAKENING: only after ACTIVE
        if prev and prev.state == ScenarioState.ACTIVE and side is not None and same_side:
            weak_now = (mtf_feats.get("impulse", 0.0) < 1.05) or (mtf_feats.get("vol", 1.0) < 0.45)
            if weak_now:
                state = ScenarioState.WEAKENING
                phase = "exhaustion"
                reasons.append("WEAKENING: momentum/vol fading")

        # Contract: invalidate only from ACTIVE/WEAKENING
        can_invalidate = bool(prev and prev.state in (ScenarioState.ACTIVE, ScenarioState.WEAKENING) and side is not None and same_side)

        inv_reason = InvalidationReason.NONE
        inv_sev = InvalidationSeverity.SOFT
        inv_detail = ""

        if can_invalidate:
            hit, sev, reason, detail = _invalidation_signal(
                side=side, htf_feats=htf_feats, mtf_feats=mtf_feats, mtf_df=mtf_df, key_levels=key_lvls
            )
            if hit:
                inv_reason, inv_sev, inv_detail = reason, sev, detail
                if sev == InvalidationSeverity.HARD:
                    state = ScenarioState.INVALIDATED
                    phase = "invalidated"
                    reasons.append(f"INVALIDATED(HARD): {detail}")
                else:
                    inv_hits += 1
                    reasons.append(f"INV_HIT {inv_hits}/{self.soft_invalidation_hits}: {detail}")
                    if inv_hits >= self.soft_invalidation_hits:
                        state = ScenarioState.INVALIDATED
                        phase = "invalidated"
                        reasons.append("INVALIDATED(SOFT): debounced hits reached")
                    else:
                        state = ScenarioState.WEAKENING
                        phase = "exhaustion"
                        reasons.append("WEAKENING: soft warning (debounce)")
            else:
                inv_hits = 0

        # WEAKENING exhaustion
        if prev and prev.state == ScenarioState.WEAKENING and side is not None and same_side:
            if state == ScenarioState.WEAKENING:
                weak_bars += 1
            else:
                weak_bars = 0

            if weak_bars >= self.weaken_no_cont_bars and state != ScenarioState.INVALIDATED:
                state = ScenarioState.INVALIDATED
                phase = "invalidated"
                inv_reason = InvalidationReason.SOFT_WEAK_EXHAUSTION
                inv_sev = InvalidationSeverity.SOFT
                inv_detail = f"WEAK too long ({weak_bars} bars)"
                reasons.append(f"INVALIDATED(SOFT): {inv_detail}")

        # bookkeeping
        if state != ScenarioState.NONE:
            bars_alive += 1
        else:
            bars_alive = 0
            weak_bars = 0
            inv_hits = 0

        return ScenarioSnapshot(
            state=state,
            side=side,
            phase=phase,
            key_levels=key_lvls,
            reasons=reasons[:12],
            ts_utc=ts,
            bars_alive=bars_alive,
            weak_bars=weak_bars if state == ScenarioState.WEAKENING else 0,
            invalidation_hits=inv_hits,
            invalidation_reason=inv_reason,
            invalidation_severity=inv_sev,
            invalidation_detail=inv_detail,
        )
