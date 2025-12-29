# core/mse.py
from __future__ import annotations

from typing import Any
import numpy as np

import pandas as pd

from core.features import (
    compression_score,
    impulse_score,
    structure_bias,
    volume_confirmation,
)
from core.scoring import MSEFeatures, confidence_from_feats
from core.states import MarketState

# Optional: psychology layer
try:
    from core.psychology import (
        PsychologyResult,
        PsychologyState,
        evaluate_psychology,
    )
except Exception:  # pragma: no cover
    evaluate_psychology = None  # type: ignore
    PsychologyState = None  # type: ignore
    PsychologyResult = None  # type: ignore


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


def _ret_close_from_df(df: pd.DataFrame) -> float:
    try:
        if not _has_cols(df, ("close",)) or _safe_len(df) < 2:
            return 0.0
        c1 = float(df["close"].iloc[-2])
        c2 = float(df["close"].iloc[-1])
        if c1 == 0:
            return 0.0
        return (c2 - c1) / c1
    except Exception:
        return 0.0


def _neutral_psy():
    if PsychologyResult is None or PsychologyState is None:
        return None
    try:
        return PsychologyResult(PsychologyState.NEUTRAL, 0, False, [])
    except Exception:
        return None


def _apply_psychology_confidence(
    *,
    conf_base: int,
    bias: int,
    htf: pd.DataFrame,
    ltf: pd.DataFrame,
    deriv: Any,
) -> tuple[int, Any, Any, bool]:
    if evaluate_psychology is None or deriv is None:
        neutral = _neutral_psy()
        return int(conf_base), neutral, neutral, False

    price_ret_htf = _ret_close_from_df(htf)
    price_ret_ltf = _ret_close_from_df(ltf)

    psy_htf = evaluate_psychology(
        price_return=price_ret_htf,
        oi_change=getattr(deriv, "oi_change", 0.0),
        funding_now=getattr(deriv, "funding_now", 0.0),
        oi_z=getattr(deriv, "oi_z", 0.0),
        funding_z=getattr(deriv, "funding_z", 0.0),
        bias=bias,
    )
    psy_ltf = evaluate_psychology(
        price_return=price_ret_ltf,
        oi_change=getattr(deriv, "oi_change", 0.0),
        funding_now=getattr(deriv, "funding_now", 0.0),
        oi_z=getattr(deriv, "oi_z", 0.0),
        funding_z=getattr(deriv, "funding_z", 0.0),
        bias=bias,
    )

    conf = int(conf_base) + int(getattr(psy_htf, "score", 0))
    conf += int(int(getattr(psy_ltf, "score", 0)) * 0.5)
    conf = max(0, min(100, conf))

    psy_squeeze = False
    if PsychologyState is not None:
        psy_squeeze = (
            getattr(psy_htf, "state", None) == PsychologyState.SQUEEZE_RISK
            or getattr(psy_ltf, "state", None) == PsychologyState.SQUEEZE_RISK
        )

    return int(conf), psy_htf, psy_ltf, bool(psy_squeeze)


def _compute_feats(df: pd.DataFrame) -> tuple[MSEFeatures, int]:
    if df is None or _safe_len(df) < 60 or not _has_cols(df, ("open", "high", "low", "close", "volume")):
        feat = MSEFeatures(0, 0.0, 0.0, 1.0)
        conf = int(confidence_from_feats(feat))
        return feat, conf

    b = structure_bias(df)
    i = impulse_score(df, 20)
    v = volume_confirmation(df, 20)
    c = compression_score(df, 50)
    feat = MSEFeatures(b, i, v, c)
    conf = int(confidence_from_feats(feat))
    return feat, conf


def _normalized_slope(df: pd.DataFrame, window: int = 120) -> float:
    try:
        if df is None or len(df) < window:
            return 0.0
        c = df["close"].iloc[-window:].to_numpy()
        if len(c) < window:
            return 0.0
        x = np.arange(len(c))
        slope, _ = np.polyfit(x, c, 1)
        ref = float(c[-1]) if float(c[-1]) != 0 else 1.0
        return float(slope / ref)
    except Exception:
        return 0.0


def classify_state(
    htf: pd.DataFrame,
    ltf: pd.DataFrame,
    deriv: Any = None,
) -> tuple[MarketState, int, int, MSEFeatures, MSEFeatures]:
    hfeat, hconf = _compute_feats(htf)
    lfeat, lconf = _compute_feats(ltf)

    hb = int(getattr(hfeat, "bias", 0))
    lb = int(getattr(lfeat, "bias", 0))
    hi = float(getattr(hfeat, "impulse", 0.0))
    hv = float(getattr(hfeat, "vol_conf", 0.0))
    hc = float(getattr(hfeat, "compression", 1.0))
    li = float(getattr(lfeat, "impulse", 0.0))
    slope_abs_local = abs(_normalized_slope(htf, 60))
    slope_abs_short = abs(_normalized_slope(htf, 120))
    slope_abs_mid = abs(_normalized_slope(htf, 240))
    slope_abs_long = abs(_normalized_slope(htf, 360))
    recent_move_60 = 0.0
    recent_move_120 = 0.0
    try:
        if _has_cols(htf, ("close",)) and _safe_len(htf) >= 120:
            c = htf["close"]
            recent_move_120 = abs(float(c.iloc[-1]) - float(c.iloc[-120])) / max(float(c.iloc[-120]), 1e-9)
            if _safe_len(htf) >= 60:
                recent_move_60 = abs(float(c.iloc[-1]) - float(c.iloc[-60])) / max(float(c.iloc[-60]), 1e-9)
    except Exception:
        recent_move_60 = 0.0
        recent_move_120 = 0.0

    hi_prev = hi
    li_prev = li
    try:
        if _safe_len(htf) >= 240:
            prev_slice_htf = htf.iloc[-240:-120]
            hi_prev = float(impulse_score(prev_slice_htf, 20))
        if _safe_len(ltf) >= 240:
            prev_slice_ltf = ltf.iloc[-240:-120]
            li_prev = float(impulse_score(prev_slice_ltf, 20))
    except Exception:
        hi_prev = hi
        li_prev = li

    state: MarketState = MarketState.TRANSITION
    conf_base = int(hconf)

    # Regime scores for fallback heuristics
    trend_score = max(0.0, hi) + 0.5 * abs(hb) + max(0.0, hv - 1.0) + max(0.0, li) * 0.25
    range_score = max(0.0, 1.2 - abs(hb)) + max(0.0, 1.0 - hi) + max(0.0, (1.05 - hc) * 2.0)
    range_score_adj = range_score
    range_score_adj += max(0.0, (0.004 - slope_abs_short)) * 500.0
    range_score_adj += max(0.0, (0.004 - slope_abs_mid)) * 300.0
    range_score_adj += max(0.0, (0.003 - slope_abs_local)) * 200.0

    # RANGE rules (A/B)
    range_rule_a = (slope_abs_short < 0.0015 and slope_abs_mid < 0.0015) and (
        (hi < 1.0) or (hc < 1.0 and hv <= 1.0)
    )
    range_rule_b = (hc < 0.9) and (hv <= 1.1) and (slope_abs_short < 0.0020) and (slope_abs_long < 0.0020)
    range_rule_c = (slope_abs_short < 0.0025 and slope_abs_mid < 0.0025) and (range_score >= trend_score)
    range_rule_d = (recent_move_120 < 0.05) and (slope_abs_short < 0.0035) and (hi < 1.3 or hc < 1.05)
    range_rule_flat = (slope_abs_short < 0.0025 and slope_abs_mid < 0.0035 and recent_move_120 < 0.15)
    range_rule_flat = range_rule_flat or (slope_abs_short < 0.0015 and recent_move_60 < 0.05)
    range_rule_flat = range_rule_flat or (slope_abs_local < 0.0012 and recent_move_60 < 0.04)

    transition_rule = (
        ((hi_prev > 1.5 and hi < 1.0) or (li_prev > 1.5 and li < 0.8) or (hb != 0 and lb != 0 and hb != lb))
        and (slope_abs_short < 0.0020 or slope_abs_mid < 0.0020 or hc < 1.0)
    )
    transition_rule = transition_rule or (
        (slope_abs_long > 0.0035 and slope_abs_short < 0.0018)
        and (hi < 1.2 or hc < 1.0 or recent_move_60 < 0.03)
    )
    transition_rule = transition_rule or (
        (slope_abs_local < 0.0012 and slope_abs_short > 0.0025 and recent_move_60 < 0.04)
    )

    if range_rule_a or range_rule_b or range_rule_c or range_rule_d or range_rule_flat:
        state = MarketState.RANGE
        conf_base = int(min(hconf, lconf))

    elif transition_rule:
        state = MarketState.TRANSITION
        conf_base = int(min(hconf, lconf))

    elif hb == +1 and lb == -1 and li > 0.8:
        state = MarketState.PULLBACK_UP
        conf_base = int(min(hconf, lconf))

    elif hb == -1 and lb == +1 and li > 0.8:
        state = MarketState.PULLBACK_DOWN
        conf_base = int(min(hconf, lconf))

    elif hb != 0 and lb != 0 and hb != lb:
        state = MarketState.TRANSITION
        conf_base = int(min(hconf, lconf))

    elif hb == 0 and hi < 1.2 and hc < 0.95:
        state = MarketState.RANGE
        conf_base = int(hconf)

    elif hb == +1:
        if lb == -1 and li > 1.0 and lconf >= 45:
            state = MarketState.PULLBACK_UP
            conf_base = int(min(hconf, lconf))
        else:
            state = MarketState.TREND_UP
            conf_base = int(hconf)

    elif hb == -1:
        if lb == +1 and li > 1.0 and lconf >= 45:
            state = MarketState.PULLBACK_DOWN
            conf_base = int(min(hconf, lconf))
        else:
            state = MarketState.TREND_DOWN
            conf_base = int(hconf)

    elif hi >= 1.3 and hconf < 55 and hv > 1.15:
        last_move = 0.0
        try:
            if _has_cols(htf, ("close",)) and _safe_len(htf) >= 11:
                last_move = float(htf["close"].iloc[-1]) - float(htf["close"].iloc[-10])
        except Exception:
            last_move = 0.0
        state = MarketState.DISTRIBUTION if last_move > 0 else MarketState.ACCUMULATION
        conf_base = int(hconf)

    # If slope is flat-ish and range score outweighs trend score, downgrade to RANGE.
    if state in {
        MarketState.TREND_UP,
        MarketState.TREND_DOWN,
        MarketState.PULLBACK_UP,
        MarketState.PULLBACK_DOWN,
    }:
        if (range_score_adj > trend_score) and (slope_abs_short < 0.0045 or recent_move_120 < 0.25):
            state = MarketState.RANGE
            conf_base = int(min(hconf, lconf))

    conf_final, _, _, _ = _apply_psychology_confidence(
        conf_base=int(conf_base),
        bias=int(hb),
        htf=htf,
        ltf=ltf,
        deriv=deriv,
    )

    return state, int(conf_final), int(conf_base), hfeat, lfeat


def classify_state_debug(
    htf: pd.DataFrame,
    ltf: pd.DataFrame,
    deriv: Any = None,
) -> dict[str, Any]:
    state, _, conf_base, hfeat, lfeat = classify_state(htf, ltf, deriv=deriv)

    hb = int(getattr(hfeat, "bias", 0))

    conf_final, psy_htf, psy_ltf, psy_squeeze = _apply_psychology_confidence(
        conf_base=int(conf_base),
        bias=hb,
        htf=htf,
        ltf=ltf,
        deriv=deriv,
    )

    return {
        "state": state,
        "confidence_base": int(conf_base),
        "confidence": int(conf_final),
        "htf_feats": hfeat,
        "ltf_feats": lfeat,
        "psy_htf": getattr(getattr(psy_htf, "state", None), "value", None) if psy_htf else None,
        "psy_ltf": getattr(getattr(psy_ltf, "state", None), "value", None) if psy_ltf else None,
        "psy_htf_score": getattr(psy_htf, "score", None) if psy_htf else None,
        "psy_ltf_score": getattr(psy_ltf, "score", None) if psy_ltf else None,
        "psy_squeeze": bool(psy_squeeze),
    }
