from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hashlib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, Optional, Tuple, Callable

import yaml

import pandas as pd

from core.replay_audit import audit_replay_performance
from core.edge_decay import EdgeDecay
from core.features import structure_bias
from core.log_headers import DECISION_LOG_HEADER, EVENTS_UNIFIED_HEADER, EXECUTION_LOG_HEADER, OUTCOME_LOG_HEADER
from core.mse import classify_state

from data.feed import make_exchange, fetch_ohlcv_df
from data.cache_ohlcv import CacheCfg, load_cached
import policy_matrix


# =========================
# Utils
# =========================

def _calc_position_size(
    balance: float,
    risk_pct: float,
    entry: float,
    sl: float,
    *,
    min_qty: float = 0.0,
    min_notional: float = 0.0,
    lot_step: float = 0.0,
    compressed: bool = False,
    margin_available: float = 0.0,
    margin_required_pct: float = 0.0,
) -> tuple[bool, float, float, str | None]:
    """
    Returns (ok, size_units, risk_amount_usd, reason)
    risk_pct is in percent, e.g. 1.0 = 1%
    """
    b = float(balance)
    rp = max(0.0, float(risk_pct)) / 100.0
    e = float(entry)
    s = float(sl)
    dist = abs(e - s)
    if b <= 0 or rp <= 0 or dist <= 0:
        return False, 0.0, 0.0, "SIZE_ZERO"
    risk_amount = b * rp
    size_units = risk_amount / dist
    notional = size_units * e

    # Margin check (optional; only if both values provided)
    if margin_available > 0 and margin_required_pct > 0:
        required_margin = notional * margin_required_pct
        if required_margin > margin_available:
            return False, float(size_units), float(risk_amount), "INSUFFICIENT_MARGIN"

    # Lot step check (do not change size, only classify)
    if lot_step and lot_step > 0:
        # if not multiple of lot_step -> reject as LOT_STEP
        if (size_units / lot_step) % 1 != 0:
            return False, float(size_units), float(risk_amount), "LOT_STEP"

    if compressed and ((min_qty and size_units < min_qty) or (min_notional and notional < min_notional)):
        return False, float(size_units), float(risk_amount), "RISK_COMPRESSED_TOO_SMALL"

    if min_qty and size_units < min_qty:
        return False, float(size_units), float(risk_amount), "MIN_QTY"
    if min_notional and notional < min_notional:
        return False, float(size_units), float(risk_amount), "MIN_NOTIONAL"

    return True, float(size_units), float(risk_amount), None

def _conf_from_edge(edge_value: str) -> int:
    e = str(edge_value or "").upper().strip()
    if e == "STRONG":
        return 75
    if e == "VALID":
        return 60
    if e == "WEAK":
        return 45
    return 0

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def _ensure_dir(path: str) -> None:
    if path:
        os.makedirs(path, exist_ok=True)


def _safe_float(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except Exception:
        return default


def _read_yaml(path: str) -> Dict[str, Any]:
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _append_csv(path: str, header: list[str], row: dict[str, Any]) -> None:
    _ensure_dir(os.path.dirname(path))
    exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if not exists:
            w.writeheader()
        out = {k: row.get(k, "") for k in header}
        w.writerow(out)

def _append_jsonl(path: str, rows: list[dict[str, object]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False))
            f.write("\n")

def _call_confirm_detector(
    ctx: dict[str, Any], *, component_trace: bool = False, probe_meta: dict[str, Any] | None = None
) -> tuple[bool, dict[str, Any]]:
    """
    Replay-only shim: invokes confirmation detector if present.
    Currently best-effort stub that returns no signal but records call.
    When component_trace=True, emits lightweight component hit/miss stats for reachability mapping.
    """
    _ = ctx  # placeholder for future wiring
    probe_meta = probe_meta or {}
    components_eval: dict[str, bool] = {}

    def _mark(name: str, value: bool) -> None:
        components_eval[name] = bool(value)

    found_pattern = False
    if component_trace:
        side_eff = probe_meta.get("side_effective")
        bias_val = probe_meta.get("bias_value")
        _mark("pullback_passed", bool(probe_meta.get("pullback_passed")))
        _mark("side_known", bool(side_eff))
        _mark(
            "bias_aligns_with_side",
            bool(bias_val is not None and side_eff and ((side_eff.upper() == "LONG" and bias_val > 0) or (side_eff.upper() == "SHORT" and bias_val < 0))),
        )
        bars_avail = int(probe_meta.get("ltf_bars_available") or 0)
        window_used = int(probe_meta.get("confirm_window_used") or 0)
        _mark("ltf_window_available", bars_avail >= max(1, window_used) if window_used else bars_avail > 0)
        _mark("anchor_present", bool(probe_meta.get("anchor_present")))
        _mark("swing_ref_present", bool(probe_meta.get("swing_ref_present")))
        retr = probe_meta.get("observed_best_retrace")
        min_ret = probe_meta.get("min_retrace_required")
        max_ret = probe_meta.get("max_retrace_allowed")
        if retr is not None and min_ret is not None and max_ret is not None:
            _mark("retrace_in_bounds", min_ret <= abs(float(retr)) <= max_ret)
        else:
            _mark("retrace_in_bounds", False)
        vol_gate = probe_meta.get("vol_ok")
        _mark("volatility_ok", bool(vol_gate))
        if not components_eval.get("retrace_in_bounds") and probe_meta.get("force_retrace_in_bounds"):
            components_eval["retrace_in_bounds"] = True
        found_pattern = (
            components_eval.get("anchor_present")
            and components_eval.get("swing_ref_present")
            and components_eval.get("retrace_in_bounds")
            and components_eval.get("volatility_ok")
            and components_eval.get("pullback_passed")
            and components_eval.get("side_known")
            and components_eval.get("ltf_window_available")
        )

    components_hit = {k: int(v) for k, v in components_eval.items() if v}
    components_miss = {k: int(not v) for k, v in components_eval.items() if not v}
    top_miss_component = next(iter(components_miss.keys()), "")
    meta_out: dict[str, Any] = {
        "count": 1 if found_pattern else 0,
        "top_strength": probe_meta.get("observed_best_retrace"),
        "components_total": len(components_eval),
        "components_hit": components_hit,
        "components_miss": components_miss,
        "components_eval": {k: int(v) for k, v in components_eval.items()},
        "top_miss_component": top_miss_component,
        "top_miss_ratio": 1.0 if components_miss else 0.0,
        "reason": "" if found_pattern else "no_pattern",
    }
    return found_pattern, meta_out


def _epoch_s(ts: Any) -> int:
    try:
        return int(ts.timestamp())
    except Exception:
        try:
            return int(ts)
        except Exception:
            return 0


def _parse_date(date_str: Optional[str]) -> Optional[datetime]:
    if not date_str:
        return None
    try:
        # Try ISO format first
        dt = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        try:
            # Try YYYY-MM-DD
            return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def _policy_for_symbol(policy_data: dict, symbol: str) -> tuple[list[str], list[str], list[str]]:
    """
    Returns (allowed_sides, allowed_states_htf, allowed_states_mtf) for symbol.
    """
    root = policy_data.get("policy", policy_data) if policy_data else {}
    default = root.get("default", root) or {}
    symbols_map = root.get("symbols", {}) or {}
    sym_cfg = symbols_map.get(symbol, {}) or {}

    allowed_sides = sym_cfg.get("allowed_sides", default.get("allowed_sides", [])) or []
    allowed_states_htf = sym_cfg.get("allowed_market_states", default.get("allowed_market_states", [])) or []
    allowed_states_mtf = sym_cfg.get("allowed_market_states_mtf", default.get("allowed_market_states_mtf", [])) or []
    allowed_sides = [str(s) for s in allowed_sides]
    allowed_states_htf = [str(s) for s in allowed_states_htf]
    allowed_states_mtf = [str(s) for s in allowed_states_mtf]
    return allowed_sides, allowed_states_htf, allowed_states_mtf


def _ltf_seconds(tf: str) -> int:
    tf = str(tf).strip().lower()
    if tf.endswith("m"):
        return int(tf[:-1]) * 60
    if tf.endswith("h"):
        return int(tf[:-1]) * 3600
    if tf.endswith("d"):
        return int(tf[:-1]) * 86400
    return 0


def _log_event(events_path: str, events: bool, ts_utc: str, symbol: str, event: str, side: str, price: float, r_multiple: Optional[float], equity: float) -> None:
    _append_csv(
        events_path,
        ["ts_utc", "symbol", "event", "side", "price", "r_multiple", "equity"],
        {
            "ts_utc": ts_utc,
            "symbol": symbol,
            "event": event,
            "side": side,
            "price": f"{price:.8f}",
            "r_multiple": f"{r_multiple:.4f}" if r_multiple is not None else "",
            "equity": f"{equity:.6f}",
        },
    )
    if events:
        r_str = f" R={r_multiple:.2f}" if r_multiple is not None else ""
        print(f"[EVENT] {ts_utc} {event} {side} @{price:.4f}{r_str} equity={equity:.2f}")


def _log_event_unified(
    events_path: str,
    events: bool,
    *,
    run_id: str,
    decision_id: str,
    action_id: str,
    ts_utc: str,
    symbol: str,
    event: str,
    side: str,
    price: float,
    qty: float | int | str,
    r_multiple: Optional[float],
    equity: float,
    reason: str = "",
) -> None:
    _append_csv(
        events_path,
        [
            "ts_utc",
            "run_id",
            "symbol",
            "decision_id",
            "action_id",
            "event_type",
            "side",
            "price",
            "qty",
            "r_multiple",
            "equity",
            "confidence_final",
            "market_state",
            "fsm_state",
            "reason",
            "source",
        ],
        {
            "ts_utc": ts_utc,
            "run_id": run_id,
            "symbol": symbol,
            "decision_id": decision_id,
            "action_id": action_id,
            "event_type": event,
            "side": side,
            "price": f"{price:.8f}",
            "qty": f"{qty:.8f}" if isinstance(qty, (float, int)) else str(qty or ""),
            "r_multiple": f"{r_multiple:.4f}" if r_multiple is not None else "",
            "equity": f"{equity:.6f}",
            "confidence_final": "",
            "market_state": "",
            "fsm_state": "",
            "reason": reason,
            "source": "replay",
        },
    )

def _fallback_pullback_candidate(df: pd.DataFrame, side_expected: str, lookback_bars: int) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    debug: dict[str, Any] = {"fallback_used": False}
    try:
        if df is None or len(df) == 0 or not side_expected:
            debug["reason"] = "no_data_or_side"
            return None, debug
        lb = max(1, int(lookback_bars or 0))
        if len(df) < lb:
            debug["reason"] = "insufficient_ltf_bars"
            return None, debug
        slice_df = df.tail(lb)
        if len(slice_df) == 0:
            debug["reason"] = "no_bars"
            return None, debug
        side_up = str(side_expected).upper()
        anchor_price = None
        anchor_ts = None
        if side_up == "LONG":
            idx = slice_df["low"].idxmin()
            anchor_price = float(slice_df.loc[idx, "low"])
            anchor_ts = idx
        elif side_up == "SHORT":
            idx = slice_df["high"].idxmax()
            anchor_price = float(slice_df.loc[idx, "high"])
            anchor_ts = idx
        else:
            debug["reason"] = "side_unknown"
            return None, debug
        if anchor_price is None or anchor_price <= 0:
            debug["reason"] = "anchor_invalid"
            return None, debug
        last_close = float(slice_df["close"].iloc[-1])
        retrace_pct = 0.0
        if side_up == "LONG":
            retrace_pct = (last_close - anchor_price) / anchor_price if anchor_price else 0.0
        else:
            retrace_pct = (anchor_price - last_close) / anchor_price if anchor_price else 0.0
        if abs(retrace_pct) <= 1e-6:
            debug["reason"] = "zero_retrace"
            return None, debug
        candidate = {
            "side": side_up,
            "anchor_price": anchor_price,
            "anchor_ts": anchor_ts.isoformat() if hasattr(anchor_ts, "isoformat") else str(anchor_ts),
            "retrace_pct": retrace_pct,
            "strength": retrace_pct,
            "type": "fallback_swing",
            "fallback_used": True,
            "fallback_lookback_bars": lb,
        }
        debug.update({
            "fallback_used": True,
            "fallback_type": "fallback_swing",
            "fallback_lookback_bars": lb,
            "anchor_price": anchor_price,
            "anchor_ts": candidate["anchor_ts"],
            "retrace_pct": retrace_pct,
            "last_close": last_close,
        })
        return candidate, debug
    except Exception as e:
        debug["reason"] = f"fallback_error:{e}"
        return None, debug

# why_not schema v2 (replay-only diagnostics)
WHY_NOT_HEADER = [
    "ts_utc",
    "symbol",
    "decision_action",
    "entry_status",
    "trade_ok",
    "blocked_by",
    "block_reasons",
    "confidence_base",
    "confidence_final",
    "confidence_effective",
    "market_state",
    "entry_raw",
    "plan_ok",
    "rr",
    "policy_blocked",
    "policy_mode",
    "policy_reason",
    "policy_soft_block",
    "policy_hard_block",
    "gate_blocked",
    "risk_blocked",
    "notes",
    "htf_state",
    "mtf_state",
    "ltf_state",
    "scenario_state",
    "scenario_reason",
    "entry_reason",
    "entry_blocked_by",
    "entry_blocked_stage",
    "plan_present",
    "plan_reason",
    "gate_reasons",
    "risk_reasons",
    "decision_source",
    "entry_checks_failed",
    "entry_thresholds_snapshot",
    "entry_signal_age_bars",
    "confirm_age_bars",
    "confirm_limit_bars",
    "confirm_seen",
    "confirm_signal_ts_or_bar",
    "confirm_strength",
    "confirm_threshold",
    "confirm_fail_code",
    "confirm_debug",
    "confirm_missing_reason",
    "confirm_stage",
    "confirm_signal_found",
    "confirm_signal_strength",
    "confirm_signal_age_bars",
    "confirm_ref_name",
    "confirm_debug_flags_json",
    "pullback_seen",
    "pullback_age_bars",
    "pullback_limit_bars",
    "pullback_candidate_seen",
    "pullback_candidate_type",
    "pullback_strength",
    "pullback_threshold",
    "pullback_side_ok",
    "pullback_fail_code",
    "pullback_debug_flags_json",
    "ltf_context",
    "timing_ref_age_bars",
    "timing_ref_limit_bars",
    "timing_ref_name",
    "why_not_schema_version",
]

# pullback probe (replay-only, optional)
PULLBACK_PROBE_HEADER = [
    "ts_utc",
    "decision_id",
    "symbol",
    "ltf",
    "side_expected",
    "probe_bias_available",
    "probe_bias_value",
    "probe_reads_from",
    "probe_bias_reason_unavailable",
    "bias_available",
    "bias_value",
    "bias_source",
    "bias_reason_unavailable",
    "side_fallback_eligible",
    "side_fallback_rejected_reason",
    "price_ref",
    "atr",
    "swing_ref",
    "candidate_path",
    "candidate_stage",
    "no_candidate_stage",
    "prereq_fail_code",
    "candidate_raw_type",
    "candidate_raw_strength",
    "candidate_raw_threshold",
    "candidate_raw_side_ok",
    "candidate_raw_reason",
    "call_gate_code",
    "call_gate_reason",
    "call_gate_debug_json",
    "scan_lookback_bars",
    "scan_window_start_ts",
    "scan_window_end_ts",
    "bars_available",
    "anchor_present",
    "anchor_type",
    "anchor_age_bars",
    "swing_ref_present",
    "swing_ref_type",
    "swing_ref_age_bars",
    "scan_candidates_found",
    "scan_candidates_after_side",
    "scan_candidates_after_threshold",
    "scan_drop_reason_top",
    "min_retrace_required",
    "max_retrace_allowed",
    "observed_best_retrace",
    "observed_best_strength",
    "fallback_attempted",
    "fallback_used",
    "fallback_rejected",
    "fallback_reject_reason",
    "fallback_lookback_bars",
    "debug_json",
]

PULLBACK_SCAN_HEADER = [
    "ts_utc",
    "decision_id",
    "symbol",
    "trace_id",
    "origin_tag",
    "side_expected",
    "side_source",
    "side_missing_reason",
    "bias_available",
    "bias_value",
    "bias_source",
    "side_fallback_eligible",
    "side_fallback_rejected_reason",
    "anchor_present",
    "swing_ref_present",
    "fallback_attempted",
    "fallback_used",
    "fallback_rejected",
    "fallback_reject_reason",
    "fallback_lookback_bars",
    "scan_candidates_found",
    "scan_candidates_after_side",
    "scan_candidates_after_threshold",
    "scan_drop_reason_top",
    "observed_best_strength",
    "observed_best_retrace",
    "fix_b_applied",
    "primary_candidate_present",
    "fallback_candidate_age_bars",
    "fallback_retrace_pct",
]

CONFIRM_TRACE_HEADER = [
    "trace_id",
    "ts_utc",
    "symbol",
    "side_expected",
    "side_source",
    "confirm_fn_called",
    "confirm_fn_name",
    "confirm_input_window_bars",
    "confirm_input_available_bars",
    "confirm_input_nan_ratio",
    "confirm_pattern_expected",
    "confirm_pattern_found",
    "confirm_raw_signal_strength",
    "confirm_exit_reason",
    "confirm_call_path",
    "confirm_skip_reason",
    "pullback_source",
    "pullback_passed",
    "guard_return_id",
    "guard_return_stage",
    "guard_return_reason",
    "guard_flags_json",
    "confirm_guard_flags_json",
    "debug_json",
]
CONFIRM_DETECTOR_HEADER = [
    "trace_id",
    "ts_utc",
    "symbol",
    "decision_id",
    "side_effective",
    "scenario_state",
    "pullback_source",
    "ltf_bars_available",
    "ltf_window_used",
    "ref_event_present",
    "ref_event_age_bars",
    "volatility_ok",
    "bias_available",
    "bias_value",
    "pattern_scan_called",
    "pattern_candidates_found",
    "pattern_top_strength",
    "pattern_top_reason",
    "return_none_reason",
    "exception_type",
    "confirm_anchor_present",
    "confirm_swing_ref_present",
    "confirm_anchor_source",
    "confirm_anchor_age_bars",
    "confirm_volatility_ok",
    "pattern_components_json",
    "pattern_components_signature",
    "debug_json",
]

CONFIRM_DISPATCH_HEADER = [
    "trace_id",
    "ts_utc",
    "symbol",
    "decision_id",
    "side_effective",
    "scenario_state",
    "pullback_source",
    "confirm_ref_expected_name",
    "confirm_ref_expected_source",
    "has_ltf_context",
    "has_confirm_blob_in_ltf_context",
    "has_confirm_signal_field",
    "confirm_signal_raw_type",
    "confirm_signal_raw_len",
    "confirm_detector_called",
    "confirm_detector_returned_any",
    "confirm_detector_count",
    "confirm_detector_top_strength",
    "dispatch_seen",
    "dispatch_not_seen_reason",
    "debug_json",
]



# =========================
# Paper trade + outcome logic (Replay-local)
# =========================

def _mk_decision_id(symbol: str, side: str, bar_epoch: int) -> str:
    return f"{symbol}|{side}|{bar_epoch}"


def _r_multiple(side: str, entry: float, sl: float, exit_price: float) -> Optional[float]:
    try:
        e = float(entry)
        s = float(sl)
        x = float(exit_price)
        denom = abs(e - s)
        if denom <= 0:
            return None
        if side == "LONG":
            return (x - e) / denom
        if side == "SHORT":
            return (e - x) / denom
        return None
    except Exception:
        return None


def _apply_slippage_and_fee_entry(price: float, side: str, slippage_bps: float, fee_bps: float) -> float:
    """
    Conservative:
      - LONG entry worse (higher)
      - SHORT entry worse (lower)
      - fees increase effective entry cost for LONG, decrease for SHORT
    """
    p = float(price)
    slip = float(slippage_bps) / 10000.0
    fee = float(fee_bps) / 10000.0

    if side == "LONG":
        p = p * (1.0 + slip)
        p = p * (1.0 + fee)
    else:
        p = p * (1.0 - slip)
        p = p * (1.0 - fee)
    return p


def _apply_slippage_and_fee_exit(price: float, side: str, slippage_bps: float, fee_bps: float) -> float:
    """
    Conservative:
      - LONG exit worse (lower)
      - SHORT exit worse (higher)
      - fees decrease effective exit for LONG, increase for SHORT
    """
    p = float(price)
    slip = float(slippage_bps) / 10000.0
    fee = float(fee_bps) / 10000.0

    if side == "LONG":
        p = p * (1.0 - slip)
        p = p * (1.0 - fee)
    else:
        p = p * (1.0 + slip)
        p = p * (1.0 + fee)
    return p


def _regime_scores_from_feats(hfeat: Any, lfeat: Any) -> tuple[float, float]:
    """
    Rough regime scores for logging/debug.
    trend_score grows with impulse, bias, and volume confirmation.
    range_score grows when impulse is low, bias is neutral, and compression favors chop.
    """
    if hfeat is None or lfeat is None:
        return 0.0, 0.0
    hb = int(getattr(hfeat, "bias", 0))
    hi = float(getattr(hfeat, "impulse", 0.0))
    hv = float(getattr(hfeat, "vol_conf", 0.0))
    hc = float(getattr(hfeat, "compression", 1.0))
    li = float(getattr(lfeat, "impulse", 0.0))

    trend_score = max(0.0, hi) + 0.5 * abs(hb) + max(0.0, hv - 1.0) + max(0.0, li) * 0.25
    range_score = max(0.0, 1.2 - abs(hb)) + max(0.0, 1.0 - hi) + max(0.0, (1.05 - hc) * 2.0)
    return float(trend_score), float(range_score)


def _first_hit_on_bar(
    *,
    side: str,
    high: float,
    low: float,
    sl: float,
    tp1: float,
    tp2: float,
) -> Optional[Tuple[str, float]]:
    # Conservative ordering: SL first, then TP2, then TP1
    if side == "LONG":
        if low <= sl:
            return ("SL", sl)
        if high >= tp2:
            return ("TP2", tp2)
        if high >= tp1:
            return ("TP1", tp1)
        return None

    if side == "SHORT":
        if high >= sl:
            return ("SL", sl)
        if low <= tp2:
            return ("TP2", tp2)
        if low <= tp1:
            return ("TP1", tp1)
        return None

    return None


@dataclass
class PaperPosition:
    decision_id: str = ""
    symbol: str = ""
    side: str = ""  # LONG/SHORT
    open_executed: bool = False
    entry_ts_utc: str = ""
    entry_epoch: int = 0
    entry_price: float = 0.0  # executed (after slippage/fee)
    sl_price: float = 0.0
    tp1_price: float = 0.0
    tp2_price: float = 0.0
    size_units: float = 0.0
    risk_amount_usd: float = 0.0
    bars_held: int = 0


# =========================
# Data load
# =========================

def _load_df(cfg: dict, symbol: str, tf: str, limit: int, *, offline: bool = False) -> pd.DataFrame:
    cache_cfg = cfg.get("data_cache", {}) or {}
    cache_root = cache_cfg.get("ohlcv_root", "data_cache/ohlcv")
    cached = load_cached(CacheCfg(root=str(cache_root)), symbol, tf)
    if cached is not None and len(cached) > 0:
        return cached.tail(limit) if limit else cached
    if offline:
        raise FileNotFoundError(f"No readable cached OHLCV for {symbol} {tf} under {cache_root}")

    exch_cfg = cfg.get("exchange", {}) or {}
    ex = make_exchange(
        exch_cfg.get("name", "binance"),
        bool(exch_cfg.get("use_keys", False)),
        exch_cfg.get("api_key", "") or "",
        exch_cfg.get("api_secret", "") or "",
    )
    return fetch_ohlcv_df(ex, symbol, tf, limit)


# =========================
# Main
# =========================

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--from", dest="from_date", help="Start date ISO or YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", help="End date ISO or YYYY-MM-DD")
    parser.add_argument("--out", help="Explicit out_dir")
    parser.add_argument("--offline", action="store_true", help="Read cached candles only.")
    parser.add_argument("--events", action="store_true", help="Print events to console")
    parser.add_argument("--audit", action="store_true", default=True, help="Enable replay audit")
    parser.add_argument("--audit_start_equity", type=float, default=1000.0, help="Starting equity for audit")
    parser.add_argument("--audit_min_closed", type=int, default=20, help="Min closed trades for sufficient sample")
    parser.add_argument("--audit_min_tpm", type=float, default=10.0, help="Min trades per month")
    parser.add_argument("--audit_expectancy_min", type=float, default=0.4, help="Min expectancy R")
    parser.add_argument("--audit_avg_wl_min", type=float, default=3.0, help="Min avg win/loss ratio")
    parser.add_argument("--audit_avg_loss_max", type=float, default=-0.6, help="Max avg loss R (negative)")
    args = parser.parse_args()

    cfg_path = os.path.abspath(args.config)
    cfg = _read_yaml(cfg_path)
    symbol = args.symbol
    replay_cfg = cfg.get("replay", {}) or {}
    replay_enabled = bool(replay_cfg.get("enabled", False))
    force_logs = bool(replay_cfg.get("force_logs", True))
    summary_enabled = bool(replay_cfg.get("summary_enabled", True))
    log_every_n_bars = int(replay_cfg.get("log_every_n_bars", 50))
    force_paper = bool(replay_cfg.get("force_paper", True))
    auto_open_flag = bool(replay_cfg.get("auto_open", True))
    override_mode = str(replay_cfg.get("override_mode", "PAPER")).upper().strip()
    permissive = bool(replay_cfg.get("permissive", False))
    ignore_policy = bool(replay_cfg.get("ignore_policy", False))
    pullback_probe_enabled = bool(replay_cfg.get("pullback_probe", False))
    bias_probe_cfg = replay_cfg.get("bias_probe", {}) or {}
    bias_probe_enabled = bool(bias_probe_cfg.get("enabled", False))
    bias_probe_fail_fast = float(bias_probe_cfg.get("fail_fast_if_ratio_below", 0.50))
    confidence_offset = int(replay_cfg.get("confidence_offset", -15))
    allow_htf_states_extra = replay_cfg.get("allow_htf_states_extra", []) or []
    allow_entry_raw_open = bool(replay_cfg.get("allow_entry_raw_open", True))
    pullback_fix_cfg = replay_cfg.get("pullback_fix_a", {}) or {}
    pullback_fix_enabled = bool(pullback_fix_cfg.get("enabled", False))
    pullback_fix_fallback_lookback = int(pullback_fix_cfg.get("fallback_lookback_bars", 64))
    pullback_fix_fallback_type = str(pullback_fix_cfg.get("fallback_anchor", "swing") or "swing").lower()
    pullback_fix_allow_bias_side = bool(pullback_fix_cfg.get("allow_bias_side_fallback", False))
    pullback_fix_b_cfg = replay_cfg.get("pullback_fix_b", {}) or {}
    pullback_fix_b_enabled = bool(pullback_fix_b_cfg.get("enabled", False))
    pullback_fix_b_target_reason = str(pullback_fix_b_cfg.get("target_drop_reason", "") or "")
    pullback_fix_b_relax_factor = float(pullback_fix_b_cfg.get("relax_factor", 1.0))
    pullback_fix_b2_cfg = replay_cfg.get("pullback_fix_b2", {}) or {}
    pullback_fix_b2_enabled = bool(pullback_fix_b2_cfg.get("enabled", False))
    pullback_fix_b2_lookback = int(pullback_fix_b2_cfg.get("lookback_bars", 64))
    pullback_fix_b2_min_retrace = float(pullback_fix_b2_cfg.get("min_retrace_pct", 0.15))
    pullback_fix_b2_max_retrace = float(pullback_fix_b2_cfg.get("max_retrace_pct", 1.50))
    pullback_fix_b2_require_bias_side = bool(pullback_fix_b2_cfg.get("require_bias_side", True))
    pullback_fix_b2_max_age_bars = int(pullback_fix_b2_cfg.get("max_candidate_age_bars", 32))
    force_side_when_missing = bool(replay_cfg.get("force_side_when_missing", False))
    skip_risk_checks = bool(replay_cfg.get("skip_risk_checks", False))
    confirm_probe_cfg = replay_cfg.get("confirmation_probe_v3", {}) or {}
    confirm_probe_v4_cfg = replay_cfg.get("confirmation_probe_v4", {}) or {}
    confirm_probe_enabled = bool(confirm_probe_cfg.get("enabled", False))
    confirm_wire_detector = bool(confirm_probe_cfg.get("wire_detector_call", False))
    confirm_pattern_component_trace = bool(confirm_probe_v4_cfg.get("pattern_component_trace", False))
    confirm_reuse_anchor_for_confirm = bool(confirm_probe_v4_cfg.get("reuse_pullback_anchor_for_confirm", False))
    pullback_fix_b_cfg = replay_cfg.get("pullback_fix_b", {}) or {}
    pullback_fix_b_enabled = bool(pullback_fix_b_cfg.get("enabled", False))
    pullback_fix_b_target_reason = str(pullback_fix_b_cfg.get("target_drop_reason", "") or "")
    pullback_fix_b_relax_factor = float(pullback_fix_b_cfg.get("relax_factor", 1.0))
    open_like_actions_cfg = replay_cfg.get("open_like_actions", ["READY", "OPEN", "WOULD_OPEN"]) or []
    open_like_actions = {str(a).upper() for a in open_like_actions_cfg}
    why_not_enabled = bool(replay_cfg.get("why_not_enabled", True))
    why_not_log_every_n_bars = int(replay_cfg.get("why_not_log_every_n_bars", log_every_n_bars))
    assert_live_compute_path = bool(replay_cfg.get("assert_live_compute_path", False))
    assert_live_compute_path = bool(replay_cfg.get("assert_live_compute_path", False))

    # Policy
    policy_cfg = cfg.get("policy", {}) or {}
    policy_enabled = bool(policy_cfg.get("enabled", False))
    policy_mode = str(policy_cfg.get("mode", "STRICT")).upper().strip() or "STRICT"
    policy_path = str(policy_cfg.get("path", "logs/policy/latest/policy.yaml"))
    policy_data = None
    if policy_enabled:
        try:
            policy_data = yaml.safe_load(open(policy_path, "r", encoding="utf-8"))
        except Exception:
            policy_data = None
    from_date = _parse_date(args.from_date)
    to_date = _parse_date(args.to_date)
    events = args.events

    execution_cfg = cfg.get("execution", {}) or {}

    # Timeframes
    htf = str(replay_cfg.get("htf", "1h"))
    mtf = str(replay_cfg.get("mtf", "15m"))
    ltf = str(replay_cfg.get("ltf", "5m"))

    # Data window
    max_bars_cfg = int(replay_cfg.get("max_bars", 1500))
    if from_date or to_date:
        max_bars = max_bars_cfg if max_bars_cfg > 0 else 0
        if max_bars == 0:
            max_bars = 0  # no cap when using cached history
    else:
        max_bars = max_bars_cfg
    warmup_bars = int(replay_cfg.get("warmup_bars", 200))

    print("[REPLAY] loading data…")
    try:
        df_h = _load_df(cfg, symbol, htf, max_bars, offline=args.offline)
        df_m = _load_df(cfg, symbol, mtf, max_bars, offline=args.offline)
        df_l = _load_df(cfg, symbol, ltf, max_bars, offline=args.offline)
    except FileNotFoundError as error:
        parser.exit(1, f"Replay: {error}\n")

    # Output path
    run_dir = None
    run_id = _utc_now().strftime("%Y%m%d_%H%M%S")
    if args.out:
        run_dir = args.out
        _ensure_dir(run_dir)
    else:
        out_root = str(replay_cfg.get("out_dir", r"logs/replay"))
        run_dir = os.path.join(out_root, f"{symbol.replace('/', '')}_{run_id}")
        _ensure_dir(run_dir)

    # Replay mode (override only inside replay)
    mode = str(cfg.get("mode", "REPLAY")).upper().strip()
    if replay_enabled and force_paper:
        mode = override_mode or "PAPER"
    paper_auto_open = bool(execution_cfg.get("paper_auto_open", True))
    if replay_enabled and auto_open_flag:
        paper_auto_open = True
    trade_mode_active = str(cfg.get("trade_mode_active", "NORMAL")).upper()

    # Plan defaults (safe standard)
    sl_pct_default = float(execution_cfg.get("sl_pct_default", 0.4))  # percent
    tp1_r = float(execution_cfg.get("tp1_r", 1.5))
    tp2_r = float(execution_cfg.get("tp2_r", 2.5))

    # Replay realism
    fee_bps = float(replay_cfg.get("fee_bps", 2.0))          # 2 bps default
    slippage_bps = float(replay_cfg.get("slippage_bps", 1.0))  # 1 bp default

    # Equity
    initial_equity = float(replay_cfg.get("initial_equity_usd", 1000.0))

    # Expiration
    expire_after_hours = float(replay_cfg.get("expire_after_hours", 48.0))
    ltf_sec = _ltf_seconds(ltf)

    # Logs
    decision_log_path = os.path.join(run_dir, "decision_log.csv")
    execution_log_path = os.path.join(run_dir, "execution_log.csv")
    outcome_log_path = os.path.join(run_dir, "outcome_log.csv")
    equity_path = os.path.join(run_dir, "equity_curve.csv")
    replay_log_path = os.path.join(run_dir, "replay_log.json")
    metrics_path = os.path.join(run_dir, "metrics_money.json")
    bias_trace_path = os.path.join(run_dir, "bias_trace.jsonl")
    bias_probe_summary_path = os.path.join(run_dir, "bias_probe_summary.json")
    events_path = os.path.join(run_dir, "events.csv")
    events_unified_path = os.path.join(run_dir, "events_unified.csv")
    # Use v2 schema path; legacy why_not.csv left untouched
    why_not_path = os.path.join(run_dir, "why_not_v2.csv")
    pullback_probe_path = os.path.join(run_dir, "pullback_probe.csv")
    confirm_trace_path = os.path.join(run_dir, "confirm_signal_trace.csv")
    confirm_detector_path = os.path.join(run_dir, "confirm_detector_probe.csv")
    if os.path.exists(why_not_path):
        try:
            with open(why_not_path, "r", encoding="utf-8") as f:
                first_line = f.readline().strip()
            current_cols = len(first_line.split(",")) if first_line else 0
            if current_cols != len(WHY_NOT_HEADER):
                with open(why_not_path, "w", encoding="utf-8", newline="") as f:
                    f.write(",".join(WHY_NOT_HEADER) + "\n")
        except Exception:
            pass
    pullback_probe_rows = 0
    pullback_scan_path = os.path.join(run_dir, "pullback_scan_stats.csv")
    bias_trace_rows = 0
    bias_available_rows = 0
    probe_bias_available_rows = 0
    bias_value_counts = Counter()
    bias_reason_counts = Counter()
    probe_reads_from_counts = Counter()
    bias_wiring_mismatch = False
    bias_wiring_rows = 0
    bias_wiring_truth_rows = 0
    bias_wiring_probe_rows = 0
    if pullback_probe_enabled:
        if not os.path.exists(confirm_trace_path) or os.path.getsize(confirm_trace_path) == 0:
            with open(confirm_trace_path, "w", encoding="utf-8", newline="") as f:
                csv.DictWriter(f, fieldnames=CONFIRM_TRACE_HEADER).writeheader()
        if not os.path.exists(confirm_detector_path) or os.path.getsize(confirm_detector_path) == 0:
            with open(confirm_detector_path, "w", encoding="utf-8", newline="") as f:
                csv.DictWriter(f, fieldnames=CONFIRM_DETECTOR_HEADER).writeheader()
        confirm_dispatch_path = os.path.join(run_dir, "confirm_dispatch_probe.csv")
        if not os.path.exists(confirm_dispatch_path) or os.path.getsize(confirm_dispatch_path) == 0:
            with open(confirm_dispatch_path, "w", encoding="utf-8", newline="") as f:
                csv.DictWriter(f, fieldnames=CONFIRM_DISPATCH_HEADER).writeheader()
    if pullback_probe_enabled:
        try:
            if not os.path.exists(pullback_probe_path) or os.path.getsize(pullback_probe_path) == 0:
                with open(pullback_probe_path, "w", encoding="utf-8", newline="") as f:
                    csv.DictWriter(f, fieldnames=PULLBACK_PROBE_HEADER).writeheader()
            if not os.path.exists(pullback_scan_path) or os.path.getsize(pullback_scan_path) == 0:
                with open(pullback_scan_path, "w", encoding="utf-8", newline="") as f:
                    csv.DictWriter(f, fieldnames=PULLBACK_SCAN_HEADER).writeheader()
        except Exception as e:
            raise RuntimeError(f"pullback_probe header init failed: {e}")
    if bias_probe_enabled:
        try:
            with open(bias_trace_path, "w", encoding="utf-8") as f:
                f.write("")
        except Exception as e:
            raise RuntimeError(f"bias_trace init failed: {e}")

    EQUITY_HEADER = ["ts_utc", "equity_usd", "peak_equity_usd", "dd_pct", "open_trade"]

    EVENTS_HEADER = ["ts_utc", "symbol", "event", "side", "price", "r_multiple", "equity"]

    print(f"[REPLAY] symbol={symbol} htf={htf} mtf={mtf} ltf={ltf}")
    print(f"[REPLAY] mode={mode} paper_auto_open={paper_auto_open}")
    print(f"[REPLAY] out_dir={run_dir}")
    if assert_live_compute_path:
        print("[REPLAY] compute_path=core.execution.impl_v1.ExecutionEngineV1.decide (replay overrides only)")
    # snapshot config (replay)
    if replay_enabled and force_logs:
        print(f"[REPLAY] why_not_writer path={why_not_path} schema=2")
        if pullback_probe_enabled:
            print(f"[REPLAY] pullback_probe path={pullback_probe_path}")
        cfg_sha1 = ""
        try:
            cfg_sha1 = hashlib.sha1(open(cfg_path, "rb").read()).hexdigest()
        except Exception:
            cfg_sha1 = ""
        cfg_mtime = None
        try:
            cfg_mtime = os.path.getmtime(cfg_path)
        except Exception:
            cfg_mtime = None
        snap = {
            "cfg_path": cfg_path,
            "cfg_sha1": cfg_sha1,
            "cfg_mtime": cfg_mtime,
            "run_id": run_id,
            "entry_params": {
                "max_signal_age_bars": (cfg.get("entry", {}) or {}).get("max_signal_age_bars"),
                "source": "config",
            },
            "replay": {
                "enabled": replay_enabled,
                "out_dir": replay_cfg.get("out_dir", "logs/replay"),
                "force_logs": force_logs,
                "summary_enabled": summary_enabled,
                "log_every_n_bars": log_every_n_bars,
                "force_paper": force_paper,
                "auto_open": auto_open_flag,
                "override_mode": override_mode,
                "permissive": permissive,
                "ignore_policy": ignore_policy,
                "policy_mode": policy_mode,
                "confidence_offset": confidence_offset,
                "allow_htf_states_extra": allow_htf_states_extra,
                "allow_entry_raw_open": allow_entry_raw_open,
                "open_like_actions": open_like_actions_cfg,
                "why_not_enabled": why_not_enabled,
                "why_not_log_every_n_bars": why_not_log_every_n_bars,
                "assert_live_compute_path": assert_live_compute_path,
                "entry_max_signal_age_bars": (cfg.get("entry", {}) or {}).get("max_signal_age_bars"),
                "bias_probe_enabled": bias_probe_enabled,
                "bias_probe_fail_fast_if_ratio_below": bias_probe_fail_fast,
            },
            "mode": cfg.get("mode"),
            "dry_run": bool(execution_cfg.get("live_dry_run", False)),
            "runner_enabled": bool((cfg.get("runner", {}) or {}).get("enabled", False)),
            "events_unified_enabled": bool((cfg.get("events", {}) or {}).get("unified_enabled", False)),
            "symbols": cfg.get("market", {}).get("symbols", []),
        }
        with open(os.path.join(run_dir, "config_snapshot.json"), "w", encoding="utf-8") as f:
            json.dump(snap, f, indent=2)
        # ensure empty logs with headers
        for path, header in [
            (decision_log_path, DECISION_LOG_HEADER),
            (execution_log_path, EXECUTION_LOG_HEADER),
            (outcome_log_path, OUTCOME_LOG_HEADER),
            (events_unified_path, EVENTS_UNIFIED_HEADER),
            (why_not_path, WHY_NOT_HEADER),
        ]:
            if not os.path.exists(path) or os.path.getsize(path) == 0:
                _append_csv(path, header, {})
    ltf_bars_loaded = len(df_l) if df_l is not None else 0
    htf_bars_loaded = len(df_h) if df_h is not None else 0
    data_first_ts_utc = df_l.index[0].isoformat() if df_l is not None and len(df_l) else ""
    data_last_ts_utc = df_l.index[-1].isoformat() if df_l is not None and len(df_l) else ""
    requested_from_utc = from_date.isoformat() if from_date else ""
    requested_to_utc = to_date.isoformat() if to_date else ""
    window_in_range = False
    if df_l is not None and len(df_l):
        try:
            if from_date is None or df_l.index[-1] >= from_date:
                if to_date is None or df_l.index[0] <= to_date:
                    window_in_range = True
        except Exception:
            window_in_range = False
    if ltf_bars_loaded == 0:
        raise RuntimeError("LTF dataframe too small for replay (NO_DATA)")

    print(f"[REPLAY] bars loaded: htf={len(df_h)} mtf={len(df_m)} ltf={len(df_l)}")

    # Data meta
    ltf_bars_loaded = len(df_l) if df_l is not None else 0
    htf_bars_loaded = len(df_h) if df_h is not None else 0
    data_first_dt = df_l.index[0].to_pydatetime().astimezone(timezone.utc) if df_l is not None and len(df_l) else None
    data_last_dt = df_l.index[-1].to_pydatetime().astimezone(timezone.utc) if df_l is not None and len(df_l) else None
    data_first_ts_utc = data_first_dt.isoformat() if data_first_dt else ""
    data_last_ts_utc = data_last_dt.isoformat() if data_last_dt else ""
    from_dt = from_date.astimezone(timezone.utc) if from_date else None
    to_dt = to_date.astimezone(timezone.utc) if to_date else None
    requested_from_utc = from_dt.isoformat() if from_dt else ""
    requested_to_utc = to_dt.isoformat() if to_dt else ""
    ltf_sec = _ltf_seconds(ltf)
    warmup_span_sec = warmup_bars * ltf_sec
    effective_from_dt = (from_dt - timedelta(seconds=warmup_span_sec)) if from_dt else None
    effective_from_utc = effective_from_dt.isoformat() if effective_from_dt else ""
    window_in_range = False
    intersects = False
    if data_first_dt and data_last_dt:
        if to_dt and effective_from_dt:
            intersects = not (to_dt < data_first_dt or effective_from_dt > data_last_dt)
            window_in_range = data_first_dt <= effective_from_dt and data_last_dt >= to_dt
        else:
            intersects = True
            window_in_range = True

    stats = {
        "decision_count": 0,
        "ready_count": 0,
        "open_attempt_count": 0,
        "open_executed_count": 0,
        "close_executed_count": 0,
        "open_branch_entered_count": 0,
        "guard_entered_count": 0,
        "guard_fired_count": 0,
        "guard_reached_count": 0,
        "guard_outer_true_count": 0,
        "timing_blocked_count": 0,
        "timing_bypass_used_count": 0,
    }
    blocked_by_counts: Counter[str] = Counter()
    risk_reason_counts: Counter[str] = Counter()
    risk_reject_raw_samples: list[str] = []
    timing_reason_counts: Counter[str] = Counter()
    timing_raw_samples: list[str] = []
    exec_disabled_reason = ""
    blocked_id_at_start = id(blocked_by_counts)
    blocked_sum_at_start = 0
    print(f"[REPLAY] blocked_by_counts id(start)={blocked_id_at_start}")

    def _persist_and_exit(cause: str, extra_meta: dict | None = None) -> None:
        run_meta_path = os.path.join(run_dir, "run_meta.json")
        run_meta = {}
        try:
            if os.path.exists(run_meta_path):
                run_meta = json.load(open(run_meta_path, "r", encoding="utf-8"))
        except Exception:
            run_meta = {}
        top_blocked_by = ""
        try:
            top_blocked_by = blocked_by_counts.most_common(1)[0][0] if blocked_by_counts else ""
        except Exception:
            top_blocked_by = ""
        top_blocked_by_2 = ""
        try:
            if len(blocked_by_counts) > 1:
                top_blocked_by_2 = blocked_by_counts.most_common(2)[1][0]
        except Exception:
            top_blocked_by_2 = ""
        top_risk_reason = ""
        try:
            top_risk_reason = risk_reason_counts.most_common(1)[0][0] if risk_reason_counts else ""
        except Exception:
            top_risk_reason = ""
        top_risk_code = top_risk_reason
        top_risk_raw_sample = risk_reject_raw_samples[0] if risk_reject_raw_samples else ""
        top_timing_reason = ""
        try:
            top_timing_reason = timing_reason_counts.most_common(1)[0][0] if timing_reason_counts else ""
        except Exception:
            top_timing_reason = ""
        timing_raw_sample = timing_raw_samples[0] if timing_raw_samples else ""
        run_meta.update(
            {
                "requested_from_utc": requested_from_utc,
                "requested_to_utc": requested_to_utc,
                "effective_from_utc": effective_from_utc,
                "ltf_bars_loaded": ltf_bars_loaded,
                "htf_bars_loaded": htf_bars_loaded,
                "data_first_ts_utc": data_first_ts_utc,
                "data_last_ts_utc": data_last_ts_utc,
                "window_in_range": window_in_range,
                "intersects": intersects,
                "warmup_span_sec": warmup_span_sec,
                "warmup_bars_used": warmup_bars,
                "decision_count": stats["decision_count"],
                "ready_count": stats["ready_count"],
                "open_attempt_count": stats["open_attempt_count"],
                "open_executed_count": stats["open_executed_count"],
                "close_executed_count": stats["close_executed_count"],
                "open_branch_entered_count": stats.get("open_branch_entered_count", 0),
                "guard_reached_count": stats.get("guard_reached_count", 0),
                "guard_outer_true_count": stats.get("guard_outer_true_count", 0),
                "guard_fired_count": stats.get("guard_fired_count", 0),
                "unmarked_count": blocked_by_counts.get("UNMARKED_EARLY_EXIT", 0),
                "top_blocked_by": top_blocked_by,
                "top_blocked_by_2": top_blocked_by_2,
                "top_risk_reason": top_risk_reason,
                "top_risk_code": top_risk_code,
                "top_risk_raw_sample": top_risk_raw_sample,
                "risk_reason_counts": dict(risk_reason_counts),
                "timing_blocked_count": stats.get("timing_blocked_count", 0),
                "top_timing_reason": top_timing_reason,
                "timing_reason_counts": dict(timing_reason_counts),
                "timing_raw_sample": timing_raw_sample,
                "timing_relax_enabled": timing_relax_enabled,
                "timing_relax_pct": timing_relax_pct,
                "timing_relax_mode": timing_relax_mode,
                "timing_bypass_prob": timing_bypass_prob,
                "timing_bypass_used_count": stats.get("timing_bypass_used_count", 0),
                "entry_max_signal_age_bars_base": entry_max_signal_age_bars,
                "entry_max_signal_age_bars_effective": entry_max_signal_age_bars_effective,
                "attempt_to_exec_ratio": (stats["open_executed_count"] / stats["open_attempt_count"]) if stats.get("open_attempt_count") else 0.0,
                "ready_to_exec_ratio": (stats["open_executed_count"] / stats["ready_count"]) if stats.get("ready_count") else 0.0,
                "acceptance_profile": acceptance_profile,
                "verdict_cause": cause,
                "run_id": run_id,
                "mode": mode,
                "paper_auto_open": paper_auto_open,
                "trade_mode_active": trade_mode_active,
                "policy_mode": policy_mode,
                "exec_disabled_reason": exec_disabled_reason,
            }
        )
        if extra_meta:
            run_meta.update(extra_meta)
        with open(run_meta_path, "w", encoding="utf-8") as f:
            json.dump(run_meta, f, ensure_ascii=False, indent=2)
        print(
            f"REPLAY_VERDICT cause={cause} | ltf_bars={ltf_bars_loaded} | window_in_range={window_in_range} | intersects={intersects} | effective_from={effective_from_utc} | data_first={data_first_ts_utc} | data_last={data_last_ts_utc} | decisions={stats['decision_count']} | ready={stats['ready_count']} | open_exec={stats['open_executed_count']} | close_exec={stats['close_executed_count']} | top_blocked_by={top_blocked_by} | top_risk_code={top_risk_code} | top_risk_reason={top_risk_reason} | top_timing_reason={top_timing_reason} | timing_blocked={stats.get('timing_blocked_count',0)} | timing_relax={'on' if timing_relax_enabled else 'off'} mode={timing_relax_mode} pct={timing_relax_pct} eff_max_age={entry_max_signal_age_bars_effective} | exec_disabled_reason={exec_disabled_reason} | guard={stats.get('guard_reached_count',0)}/{stats.get('guard_fired_count',0)}"
        )
        return

    if ltf_bars_loaded == 0 or not intersects:
        _persist_and_exit("NO_DATA")
        return

    # Determine loop range
    start_i = warmup_bars
    end_i = len(df_l)
    if from_date:
        for i in range(warmup_bars, len(df_l)):
            if df_l.index[i] >= from_date:
                start_i = i
                break
    if to_date:
        for i in range(len(df_l)):
            if df_l.index[i] > to_date:
                end_i = i
                break

    print(f"[REPLAY] loop from bar {start_i} to {end_i-1}")

    # Import engines (do not change project architecture)
    from core.scenario.impl_v1 import ScenarioEngineV1
    from core.edge.impl_v1 import EdgeEngineV1
    from core.capital.impl_v1 import CapitalRegimeEngineV1
    from core.execution.impl_v1 import ExecutionEngineV1
    from core.risk import RiskEngine
    from core.exposure import ExposureController

    scenario_engine = ScenarioEngineV1()
    edge_engine = EdgeEngineV1()
    capital_engine = CapitalRegimeEngineV1()
    exec_engine = ExecutionEngineV1()

    risk_cfg = cfg.get("risk", {}) or {}
    risk_state_path = risk_cfg.get("state_path")
    if not risk_state_path:
        risk_state_path = os.path.join(run_dir, "risk_state.json")
    risk_engine = RiskEngine(
        state_path=str(risk_state_path),
        max_consecutive_sl=int(risk_cfg.get("max_consecutive_sl", 1000000)),  # replay: disable pause on SL streak
        daily_dd_limit_pct=float(risk_cfg.get("max_daily_dd_pct", risk_cfg.get("daily_dd_limit_pct", 2.5))),
        cooldown_minutes_after_loss=int(risk_cfg.get("cooldown_minutes", risk_cfg.get("cooldown_minutes_after_loss", 0))),  # replay: no cooldown
        reset_state=True,
        manual_pause_default=False,
        base_risk_pct=float(risk_cfg.get("base_risk_pct", risk_cfg.get("risk_pct", risk_cfg.get("max_risk_per_trade_pct", 1.0)))),
        dd_risk_map=risk_cfg.get("dd_risk_map") or [],
    )
    edge_decay_cfg = replay_cfg.get("edge_decay", {}) or replay_cfg.get("edge_decay_min", {}) or {}
    edge_decay_enabled = bool(edge_decay_cfg.get("enabled", True))
    edge_decay_threshold_e50 = float(edge_decay_cfg.get("threshold_e50", 0.20))
    edge_decay_threshold_e100 = float(edge_decay_cfg.get("threshold_e100", 0.15))
    edge_decay_min_len_50 = int(edge_decay_cfg.get("min_len_50", 50))
    edge_decay_min_len_100 = int(edge_decay_cfg.get("min_len_100", 100))
    edge_decay_baseline_threshold = float(edge_decay_cfg.get("baseline_threshold_e100", 0.25))
    edge_decay = EdgeDecay(
        state_path=os.path.join(run_dir, "edge_decay_state.json"),
        threshold_e50=edge_decay_threshold_e50,
        threshold_e100=edge_decay_threshold_e100,
        min_len_50=edge_decay_min_len_50,
        min_len_100=edge_decay_min_len_100,
        baseline_threshold_e100=edge_decay_baseline_threshold,
    )
    edge_decay.load()
    edge_decay_last_snapshot: dict[str, Any] = {}
    edge_decay_trigger_count = 0
    edge_decay_baseline_set_count = 0
    edge_decay_baseline_blocked_emitted = False
    edge_decay_baseline_set_emitted = False
    exposure = ExposureController()

    # Policy matrix state (replay-local)
    policy_matrix_path = os.path.join(run_dir, "policy_matrix.json")
    policy_matrix_state = policy_matrix.load(policy_matrix_path)
    policy_matrix_changed = False

    # Replay state
    prev_scn = None
    equity = initial_equity
    peak_equity = equity
    max_dd_pct = 0.0

    open_pos: Optional[PaperPosition] = None

    # Stats
    trade_r: list[float] = []
    wins = 0
    losses = 0
    decision_count = 0
    ready_count = 0

    # Replay minimal debug log
    replay_log: list[dict[str, Any]] = []

    # Snapshot logging state
    last_snapshot = {
        "decision_action": None,
        "trade_ok": None,
        "blocked_by": "",
        "block_reasons": "",
        "bar_idx": start_i - 1,
    }

    decision_action_counts: Counter[str] = Counter()
    block_reasons_counts: Counter[str] = Counter()
    bars_processed_total = 0
    bars_processed_per_symbol: dict[str, int] = {symbol: 0}
    scenario_state_counts: Counter[str] = Counter()
    entry_raw_counts: Counter[str] = Counter()
    plan_present_counts: Counter[str] = Counter()
    decision_source_counts: Counter[str] = Counter()

    # Write initial equity row
    _append_csv(
        equity_path,
        EQUITY_HEADER,
        {
            "ts_utc": df_l.index[start_i].isoformat(),
            "equity_usd": f"{equity:.6f}",
            "peak_equity_usd": f"{peak_equity:.6f}",
            "dd_pct": f"{0.0:.4f}",
            "open_trade": "0",
        },
    )

    print("[REPLAY] start loop…")

    def _maybe_log_decision_snapshot(
        *,
        bar_idx: int,
        ts_utc: str,
        decision_id: str,
        decision_action: str,
        trade_ok: bool,
        blocked_by: list[str],
        block_reasons: list[str],
        confidence: int,
        confidence_base: int,
        state_value: str,
        side_value: str,
    ) -> None:
        nonlocal stats, last_snapshot
        blocked_str = ";".join(blocked_by) if blocked_by else "NONE"
        block_reasons_str = ";".join(block_reasons) if block_reasons else ""
        should_log = False
        if decision_action != last_snapshot["decision_action"]:
            should_log = True
        elif trade_ok != last_snapshot["trade_ok"]:
            should_log = True
        elif blocked_str != last_snapshot["blocked_by"] or block_reasons_str != last_snapshot["block_reasons"]:
            should_log = True
        elif (bar_idx - last_snapshot["bar_idx"]) >= log_every_n_bars:
            should_log = True

        if not should_log:
            return

        row = {
            "ts_utc": ts_utc,
            "decision_id": decision_id or "",
            "symbol": symbol,
            "htf": htf,
            "mtf": mtf,
            "ltf": ltf,
            "trade_mode_active": trade_mode_active,
            "state": state_value,
            "side": side_value,
            "confidence": f"{confidence}",
            "run_id": run_id,
            "decision_action": decision_action,
            "plan_hash": "",
            "policy_id": "",
            "confidence_base": f"{confidence_base}",
            "confidence_final": f"{confidence}",
        }
        _append_csv(decision_log_path, DECISION_LOG_HEADER, row)
        last_snapshot = {
            "decision_action": decision_action,
            "trade_ok": trade_ok,
            "blocked_by": blocked_str,
            "block_reasons": block_reasons_str,
            "bar_idx": bar_idx,
        }

    last_why_not = {
        "decision_action": None,
        "blocked_by": "",
        "block_reasons": "",
        "bar_idx": start_i - 1,
    }

    def _derive_blocker(policy_blocked: bool, gate_blocked: bool, risk_blocked: bool, policy_reason: str, gate_reason: str, risk_reason: str) -> tuple[str, str]:
        if policy_blocked:
            return "POLICY", policy_reason or "Policy blocked"
        if gate_blocked:
            return "GATE", gate_reason or "Gate blocked"
        if risk_blocked:
            return "RISK", risk_reason or "Risk blocked"
        return "NONE", ""

    def _log_why_not(
        *,
        bar_idx: int,
        ts_utc: str,
        decision_action: str,
        entry_status: str,
        trade_ok: bool,
        blocked_by: list[str],
        block_reasons: list[str],
        confidence_base_val: int,
        confidence_final_val: int,
        confidence_effective_val: int,
        market_state_val: str,
        entry_raw: str,
        plan_ok: bool,
        rr_val: float,
        policy_blocked: bool,
        gate_blocked: bool,
        risk_blocked: bool,
        notes: str = "",
        htf_state: str = "",
        mtf_state: str = "",
        ltf_state: str = "",
        scenario_state: str = "",
        scenario_reason: str = "",
        entry_reason: str = "",
        entry_blocked_by: str = "",
        entry_blocked_stage: str = "",
        plan_reason: str = "",
        gate_reasons: str = "",
        risk_reasons: str = "",
        decision_source: str = "",
        policy_mode: str = "",
        policy_reason: str = "",
        policy_soft_block: bool = False,
        policy_hard_block: bool = False,
        entry_checks_failed: list[str] | None = None,
        entry_thresholds_snapshot: dict | None = None,
        entry_signal_age_bars: int | None = None,
        ltf_context: dict | None = None,
        timing_ref_name: str = "",
    ) -> None:
        nonlocal last_why_not
        if not why_not_enabled:
            return
        blk_by, blk_reason = _derive_blocker(policy_blocked, gate_blocked, risk_blocked, ";".join(block_reasons), gate_reasons, risk_reasons)
        blocked_str = blk_by if blk_by and blk_by != "NONE" else (";".join(blocked_by) if blocked_by else "NONE")
        block_reasons_str = blk_reason if blk_reason else (";".join(block_reasons) if block_reasons else "")
        if (
            decision_action == last_why_not["decision_action"]
            and blocked_str == last_why_not["blocked_by"]
            and block_reasons_str == last_why_not["block_reasons"]
            and (bar_idx - last_why_not["bar_idx"]) < why_not_log_every_n_bars
        ):
            return
        row = {
            "ts_utc": ts_utc,
            "symbol": symbol,
            "decision_action": decision_action,
            "entry_status": entry_status,
            "trade_ok": str(trade_ok),
            "blocked_by": blocked_str,
            "block_reasons": block_reasons_str,
            "confidence_base": confidence_base_val,
            "confidence_final": confidence_final_val,
            "confidence_effective": confidence_effective_val,
            "market_state": market_state_val,
            "entry_raw": entry_raw,
            "plan_ok": str(plan_ok),
            "rr": f"{rr_val:.4f}" if rr_val is not None else "",
            "policy_blocked": str(policy_blocked),
            "policy_mode": policy_mode,
            "policy_reason": policy_reason,
            "policy_soft_block": str(bool(policy_soft_block)),
            "policy_hard_block": str(bool(policy_hard_block)),
            "gate_blocked": str(gate_blocked),
            "risk_blocked": str(risk_blocked),
            "notes": notes,
            "htf_state": htf_state,
            "mtf_state": mtf_state,
            "ltf_state": ltf_state,
            "scenario_state": scenario_state,
            "scenario_reason": scenario_reason,
            "entry_reason": entry_reason,
            "entry_blocked_by": entry_blocked_by,
            "entry_blocked_stage": entry_blocked_stage,
            "plan_present": str(plan_ok),
            "plan_reason": plan_reason,
            "gate_reasons": gate_reasons,
            "risk_reasons": risk_reasons,
            "decision_source": decision_source,
            "entry_checks_failed": json.dumps(entry_checks_failed or [] , ensure_ascii=False),
            "entry_thresholds_snapshot": json.dumps(entry_thresholds_snapshot or {}, ensure_ascii=False),
            "entry_signal_age_bars": entry_signal_age_bars if entry_signal_age_bars is not None else "",
            "confirm_age_bars": confirm_age_bars if confirm_age_bars is not None else "",
            "confirm_limit_bars": confirmation_max_age_bars if confirmation_max_age_bars is not None else "",
            "confirm_seen": "1" if confirm_seen else "0",
            "confirm_signal_ts_or_bar": confirm_signal_ts_or_bar if confirm_signal_ts_or_bar is not None else "",
            "confirm_strength": confirm_strength,
            "confirm_threshold": confirm_threshold,
            "confirm_fail_code": confirm_fail_code,
            "confirm_debug": confirm_debug,
            "confirm_missing_reason": confirm_missing_reason,
            "confirm_stage": confirm_stage,
            "confirm_signal_found": "1" if confirm_signal_found else "0",
            "confirm_signal_strength": confirm_signal_strength_val,
            "confirm_signal_age_bars": confirm_signal_age_val,
            "confirm_ref_name": confirm_ref_name,
            "confirm_debug_flags_json": confirm_debug_flags_json,
            "pullback_seen": "1" if ltf_context.get("pullback_seen") else "0",
            "pullback_age_bars": pullback_age_bars if pullback_age_bars is not None else "",
            "pullback_limit_bars": pullback_limit_bars if pullback_limit_bars is not None else "",
            "pullback_candidate_seen": "1" if pullback_candidate_seen else "0",
            "pullback_candidate_type": pullback_candidate_type or "",
            "pullback_strength": pullback_strength if pullback_strength is not None else "",
            "pullback_threshold": pullback_threshold if pullback_threshold is not None else "",
            "pullback_side_ok": pullback_side_ok if pullback_side_ok is not None else "",
            "pullback_fail_code": pullback_fail_code or "",
            "pullback_debug_flags_json": json.dumps(
                {
                    "ltf_swing_low_seen": ltf_context.get("swing_low_seen") if isinstance(ltf_context, dict) else None,
                    "ltf_swing_high_seen": ltf_context.get("swing_high_seen") if isinstance(ltf_context, dict) else None,
                    "retracement_pct": ltf_context.get("retracement_pct") if isinstance(ltf_context, dict) else None,
                    "atr_multiple": ltf_context.get("atr_multiple") if isinstance(ltf_context, dict) else None,
                    "touch_zone_seen": ltf_context.get("touch_zone_seen") if isinstance(ltf_context, dict) else None,
                    "structure_bias": ltf_context.get("structure_bias") if isinstance(ltf_context, dict) else None,
                    "market_state_htf": htf_state,
                    "volume_ok": ltf_context.get("vol_ok") if isinstance(ltf_context, dict) else None,
                    "volatility_ok": ltf_context.get("vol_ok") if isinstance(ltf_context, dict) else None,
                    "anchor_present": ltf_context.get("anchor_present") if isinstance(ltf_context, dict) else None,
                    "swing_ref_present": ltf_context.get("swing_ref_present") if isinstance(ltf_context, dict) else None,
                    "fallback_used": pullback_fallback_used,
                    "fallback_type": pullback_fallback_type,
                    "fallback_lookback_bars": pullback_fallback_lookback,
                },
                ensure_ascii=False,
            ),
            "ltf_context": json.dumps(ltf_context or {}, ensure_ascii=False),
            "timing_ref_age_bars": entry_signal_age_bars if entry_signal_age_bars is not None else "",
            "timing_ref_limit_bars": entry_thresholds_snapshot.get("max_signal_age_bars", ""),
            "timing_ref_name": timing_ref_name or "",
            "why_not_schema_version": "2",
        }
        _append_csv(why_not_path, WHY_NOT_HEADER, row)
        last_why_not = {
            "decision_action": decision_action,
            "blocked_by": blocked_str,
            "block_reasons": block_reasons_str,
            "bar_idx": bar_idx,
        }

    ready_like_count = 0
    open_attempt_count = 0
    open_executed_count = 0
    close_executed_count = 0
    open_blocked_count = 0
    opened_decisions = set()
    decision_open_counts: Counter[str] = Counter()
    policy_soft_block_count = 0
    policy_hard_block_count = 0
    policy_reason_counts: Counter[str] = Counter()
    # coverage counters
    htf_state_counts: Counter[str] = Counter()
    mtf_state_counts: Counter[str] = Counter()
    ltf_state_counts: Counter[str] = Counter()
    scenario_coverage_counts: Counter[str] = Counter()
    entry_raw_coverage_counts: Counter[str] = Counter()
    coverage_matrix_counts: Counter[tuple[str, str, str]] = Counter()
    last_scenario_change_bar: Optional[int] = None
    entry_cfg = cfg.get("entry", {}) or {}
    acceptance_profile = bool(replay_cfg.get("acceptance_profile", False))
    entry_max_signal_age_bars = entry_cfg.get("max_signal_age_bars")
    if entry_max_signal_age_bars is not None:
        try:
            entry_max_signal_age_bars = int(entry_max_signal_age_bars)
        except Exception:
            entry_max_signal_age_bars = None
    timing_relax_enabled = bool(replay_cfg.get("timing_relax_enabled", False))
    timing_relax_pct = float(replay_cfg.get("timing_relax_pct", 0.0) or 0.0)
    timing_relax_mode = str(replay_cfg.get("timing_relax_mode", "extend_max_age") or "extend_max_age").strip().lower()
    timing_bypass_prob = float(replay_cfg.get("timing_bypass_prob", 0.0) or 0.0)
    if acceptance_profile:
        timing_relax_enabled = True
        # enforce aggressive defaults if config is weaker
        if timing_relax_pct < 1.5:
            timing_relax_pct = 1.5
        if timing_relax_mode not in {"probabilistic_bypass", "extend_max_age"}:
            timing_relax_mode = "probabilistic_bypass"
        if timing_relax_mode == "probabilistic_bypass" and timing_bypass_prob <= 0:
            timing_bypass_prob = 0.25
    entry_max_signal_age_bars_effective = entry_max_signal_age_bars
    if entry_max_signal_age_bars is not None and timing_relax_enabled and timing_relax_pct > 0:
        entry_max_signal_age_bars_effective = int(round(entry_max_signal_age_bars * (1.0 + timing_relax_pct)))
    if entry_max_signal_age_bars is not None:
        print(f"[REPLAY] ENTRY_TIMING max_signal_age_bars={entry_max_signal_age_bars} effective={entry_max_signal_age_bars_effective} relax_pct={timing_relax_pct} enabled={timing_relax_enabled}")
    confirmation_max_age_bars = entry_cfg.get("confirmation_max_age_bars")
    if confirmation_max_age_bars is not None:
        try:
            confirmation_max_age_bars = int(confirmation_max_age_bars)
        except Exception:
            confirmation_max_age_bars = None
    if confirmation_max_age_bars is not None:
        print(f"[REPLAY] ENTRY_CONFIRMATION max_age_bars={confirmation_max_age_bars} source=config")
    sizing_cfg = replay_cfg.get("sizing", {}) or {}
    sizing_min_qty = float(sizing_cfg.get("min_qty", 0.0) or 0.0)
    sizing_min_notional = float(sizing_cfg.get("min_notional", 0.0) or 0.0)
    sizing_lot_step = float(sizing_cfg.get("lot_step", 0.0) or 0.0)
    sizing_margin_available = float(sizing_cfg.get("margin_available", 0.0) or 0.0)
    sizing_margin_required_pct = float(sizing_cfg.get("margin_required_pct", 0.0) or 0.0)

    def _is_open_intent(action: str) -> bool:
        act = (action or "").upper()
        if allow_entry_raw_open and act in open_like_actions:
            return True
        return False

    def _build_trace(
        *,
        bars_ok: bool,
        scenario_state: str,
        scenario_reason: str,
        entry_raw: str,
        entry_reason: str,
        plan_present: bool,
        plan_rr: float,
        plan_reason: str,
        gate_ok: Optional[bool],
        gate_reasons: str,
        risk_ok: Optional[bool],
        risk_reasons: str,
        confidence_base_val: int,
        confidence_final_val: int,
        confidence_effective_val: int,
        htf_state_val: str,
        mtf_state_val: str,
        ltf_state_val: str,
    ) -> dict[str, Any]:
        return {
            "bars_ok": bars_ok,
            "scenario_state": scenario_state,
            "scenario_reason": scenario_reason,
            "entry_raw": entry_raw,
            "entry_reason": entry_reason,
            "plan_present": plan_present,
            "plan_rr": plan_rr,
            "plan_reason": plan_reason,
            "gate_ok": gate_ok,
            "gate_reasons": gate_reasons,
            "risk_ok": risk_ok,
            "risk_reasons": risk_reasons,
            "confidence_base": confidence_base_val,
            "confidence_final": confidence_final_val,
            "confidence_effective": confidence_effective_val,
            "htf_state": htf_state_val,
            "mtf_state": mtf_state_val,
            "ltf_state": ltf_state_val,
        }

    def _decision_source(trace: dict[str, Any]) -> str:
        if trace.get("bars_ok") is False:
            return "no_data"
        ss = str(trace.get("scenario_state") or "").upper()
        if ss in ("NONE", "WEAK", "INVALID", ""):
            return "scenario_none"
        er = str(trace.get("entry_raw") or "").upper()
        if er not in ("READY", "WAIT"):
            return "entry_not_ready"
        if not trace.get("plan_present", False):
            return "plan_missing"
        if trace.get("gate_ok") is False:
            return "gate_blocked"
        if trace.get("risk_ok") is False:
            return "risk_blocked"
        return "exec_engine"

    for i in range(start_i, end_i):
        policy_reason = "Policy: allowed"
        policy_soft_block = False
        policy_hard_block = False
        bars_processed_total += 1
        bars_processed_per_symbol[symbol] = bars_processed_per_symbol.get(symbol, 0) + 1
        l_slice = df_l.iloc[: i + 1]
        now_ts = l_slice.index[-1]
        now_iso = now_ts.isoformat()
        now_epoch = _epoch_s(now_ts)

        # Align HTF/MTF slices up to current LTF time
        h_slice = df_h[df_h.index <= now_ts]
        m_slice = df_m[df_m.index <= now_ts]
        if len(h_slice) < 60 or len(m_slice) < 60:
            continue

        # Limit slices for state classification (keep enough history to detect regimes)
        h_state_slice = h_slice.tail(400)
        m_state_slice = m_slice.tail(600)
        l_state_slice = l_slice.tail(400)

        # Market state (HTF/MTF) for logging/gating
        ms_htf_gate = "UNKNOWN"
        ms_htf_log = "UNKNOWN"
        ms_mtf_gate = "UNKNOWN"
        ms_mtf_log = "UNKNOWN"
        ms_trend_score_htf = 0.0
        ms_range_score_htf = 0.0
        ms_trend_score_mtf = 0.0
        ms_range_score_mtf = 0.0
        try:
            ms_out = classify_state(h_state_slice, m_state_slice, deriv=None)
            ms_htf_gate = getattr(ms_out[0], "value", str(ms_out[0]))
            ms_trend_score_htf, ms_range_score_htf = _regime_scores_from_feats(ms_out[3], ms_out[4])
        except Exception:
            ms_htf_gate = "UNKNOWN"
        try:
            ms_out_mtf = classify_state(m_state_slice, l_state_slice, deriv=None)
            ms_mtf_gate = getattr(ms_out_mtf[0], "value", str(ms_out_mtf[0]))
            ms_trend_score_mtf, ms_range_score_mtf = _regime_scores_from_feats(ms_out_mtf[3], ms_out_mtf[4])
        except Exception:
            ms_mtf_gate = "UNKNOWN"
        ms_htf_log = ms_htf_gate
        ms_mtf_log = ms_mtf_gate
        if (
            ms_htf_gate in {"TREND_UP", "TREND_DOWN", "PULLBACK_UP", "PULLBACK_DOWN"}
            and ms_mtf_gate in {"RANGE", "TRANSITION"}
            and ms_range_score_mtf >= ms_trend_score_mtf * 0.9
        ):
            ms_htf_log = ms_mtf_gate

        # 1) Evaluate scenario
        scn = scenario_engine.evaluate(
            ctx=None,
            htf_df=h_slice,
            mtf_df=m_slice,
            deriv=None,
            prev=prev_scn,
        )

        # 2) Correlation/exposure check
        correlation_ok = True
        corr_reason = ""
        if open_pos is None:
            ok, reason = exposure.can_open(symbol)
            correlation_ok = bool(ok)
            corr_reason = reason

        # 3) Evaluate edge
        edge = edge_engine.evaluate(
            scenario=scn,
            mtf_df=m_slice,
            ltf_df=l_slice,
            deriv=None,
            correlation_ok=correlation_ok,
            session_ok=True,
        )

        # 4) Capital plan
        cap = capital_engine.choose(equity_usd=equity, edge=edge)
        risk_pct_used = float(getattr(cap, "risk_pct", 0.0) or 0.0)
        risk_tier_used = -1
        dd_current_used = 0.0

        # 5) Exec plan (OPEN/HOLD/CLOSE)
        in_position = open_pos is not None
        plan = exec_engine.decide(
            scenario=scn,
            edge=edge,
            capital=cap,
            in_position=in_position,
        )

        decision_action = getattr(plan, "action", "DO_NOTHING")
        executed_action = decision_action
        did = ""
        blocked_by: list[str] = []
        block_reasons: list[str] = []
        stats["decision_count"] += 1
        is_open_intent = _is_open_intent(decision_action)
        if is_open_intent:
            ready_like_count += 1
            stats["ready_count"] += 1
        gate_blocked = False
        logged = False
        decision_id_for_log = ""
        conf = _conf_from_edge(edge.edge.value)
        conf_base = conf
        side_for_log = getattr(plan, "side", None) or getattr(plan, "position_side", None) or getattr(plan, "direction", None) or scn.side
        conf_effective = conf
        if permissive:
            conf_effective = conf + confidence_offset

        entry_signal_age_bars = None
        if last_scenario_change_bar is not None:
            entry_signal_age_bars = i - last_scenario_change_bar

        # =========================
        # PAPER execution in replay
        # =========================

        if _is_open_intent(decision_action) and paper_auto_open and mode in {"REPLAY", "PAPER", "REPLAY_PAPER"}:
            conf = _conf_from_edge(edge.edge.value)
            rr = tp2_r  # rough proxy; real RR computed below
            side = getattr(plan, "side", None) or getattr(plan, "position_side", None) or getattr(plan, "direction", None) or scn.side
            px_close = float(df_l["close"].iloc[i])
            sl_dist = px_close * (sl_pct_default / 100.0)
            sl = 0.0
            tp1 = 0.0
            tp2 = 0.0
            if side == "LONG":
                sl = px_close - sl_dist
                tp1 = px_close + tp1_r * sl_dist
                tp2 = px_close + tp2_r * sl_dist
            else:
                sl = px_close + sl_dist
                tp1 = px_close - tp1_r * sl_dist
                tp2 = px_close - tp2_r * sl_dist

            rr_calc = 0.0
            try:
                rr_calc = float(tp2_r)
            except Exception:
                rr_calc = 0.0

            # Position sizing from RiskEngine (uses dd->risk map)
            eff_risk_pct, risk_tier, dd_current = risk_engine.get_effective_risk_pct(equity, peak_equity)
            # Note: risk_pct is in percent
            ok_tmp, size_units, risk_amount, _ = _calc_position_size(
                balance=equity,
                risk_pct=float(eff_risk_pct),
                entry=float(px_close),
                sl=float(sl),
            )
            if not ok_tmp:
                size_units = 0.0
                risk_amount = 0.0
            risk_pct_used = eff_risk_pct
            risk_tier_used = risk_tier
            dd_current_used = dd_current

        if open_pos is not None:
            open_pos.bars_held += 1

            high = float(df_l["high"].iloc[i])
            low = float(df_l["low"].iloc[i])
            close = float(df_l["close"].iloc[i])

            # compute MFE/MAE so far (percent from entry)
            if open_pos.side == "LONG":
                mfe_pct = (max(high, close) - open_pos.entry_price) / open_pos.entry_price * 100.0
                mae_pct = (min(low, close) - open_pos.entry_price) / open_pos.entry_price * 100.0
            else:
                mfe_pct = (open_pos.entry_price - min(low, close)) / open_pos.entry_price * 100.0
                mae_pct = (open_pos.entry_price - max(high, close)) / open_pos.entry_price * 100.0

            hit = _first_hit_on_bar(
                side=open_pos.side,
                high=high,
                low=low,
                sl=open_pos.sl_price,
                tp1=open_pos.tp1_price,
                tp2=open_pos.tp2_price,
            )

            status = "ACTIVE"
            exit_price = None
            exit_reason = ""
            if hit:
                status, exit_price = hit
                exit_reason = status

            # Expire by time
            if status == "ACTIVE" and ltf_sec > 0 and expire_after_hours > 0:
                age_sec = max(0, (now_epoch - open_pos.entry_epoch))
                if (age_sec / 3600.0) >= expire_after_hours:
                    status = "EXPIRED"
                    exit_reason = "TIME_EXPIRED"
                    exit_price = float(close)

            # If final -> close position, write outcome, update equity, risk
            if status in {"TP1", "TP2", "SL", "EXPIRED"} and exit_price is not None:
                executed_action = status
                exec_exit = _apply_slippage_and_fee_exit(exit_price, open_pos.side, slippage_bps, fee_bps)
                assert open_pos.open_executed, "PHANTOM_TRADE_NO_OPEN_EXECUTED"

                # pnl
                if open_pos.side == "LONG":
                    pnl = (exec_exit - open_pos.entry_price) * open_pos.size_units
                else:
                    pnl = (open_pos.entry_price - exec_exit) * open_pos.size_units

                equity = equity + pnl
                if equity > peak_equity:
                    peak_equity = equity
                dd_pct = 0.0
                if peak_equity > 0:
                    dd_pct = (peak_equity - equity) / peak_equity * 100.0
                if dd_pct > max_dd_pct:
                    max_dd_pct = dd_pct

                # r-multiple (based on planned SL distance)
                rm = _r_multiple(open_pos.side, open_pos.entry_price, open_pos.sl_price, exec_exit)
                rm_s = ""
                if rm is not None:
                    rm_s = f"{rm:.4f}"
                    trade_r.append(rm)
                    if rm > 0:
                        wins += 1
                    elif rm < 0:
                        losses += 1

                    # connect to RiskEngine (paper self-regulation)
                    risk_engine.register_outcome(r_multiple=rm, exit_type=status)
                    if edge_decay_enabled:
                        try:
                            edge_decay_last_snapshot = edge_decay.update_on_close(
                                symbol=open_pos.symbol,
                                side=open_pos.side,
                                r_multiple=rm,
                                ts_utc=now_iso,
                            )
                            if edge_decay_last_snapshot.get("trigger_A"):
                                edge_decay_trigger_count += 1
                            if edge_decay_last_snapshot.get("baseline_set"):
                                edge_decay_baseline_set_count += 1
                                if not edge_decay_baseline_set_emitted:
                                    _log_event_unified(
                                        events_unified_path,
                                        events,
                                        run_id=run_id,
                                        decision_id=open_pos.decision_id,
                                        action_id="",
                                        ts_utc=now_iso,
                                        symbol=open_pos.symbol,
                                        event="EDGE_DECAY_BASELINE_SET",
                                        side=open_pos.side,
                                        price=exec_exit,
                                        qty=open_pos.size_units,
                                        r_multiple=edge_decay_last_snapshot.get("E100"),
                                        equity=equity,
                                        reason=f"E100={edge_decay_last_snapshot.get('E100')} n_e100={edge_decay_last_snapshot.get('n_trades_used_e100')} threshold={edge_decay_last_snapshot.get('baseline_threshold_e100')}",
                                    )
                                    edge_decay_baseline_set_emitted = True
                            if (
                                not edge_decay_last_snapshot.get("baseline_set")
                                and edge_decay_last_snapshot.get("baseline_blocked_reason")
                                and not edge_decay_baseline_blocked_emitted
                            ):
                                _log_event_unified(
                                    events_unified_path,
                                    events,
                                    run_id=run_id,
                                    decision_id=open_pos.decision_id if open_pos else "",
                                    action_id="",
                                    ts_utc=now_iso,
                                    symbol=open_pos.symbol if open_pos else symbol,
                                    event="EDGE_DECAY_BASELINE_BLOCKED",
                                    side=open_pos.side if open_pos else side,
                                    price=exec_exit if open_pos else px_close,
                                    qty=open_pos.size_units if open_pos else size_units,
                                    r_multiple=edge_decay_last_snapshot.get("E100"),
                                    equity=equity,
                                    reason=f"{edge_decay_last_snapshot.get('baseline_blocked_reason')} E100={edge_decay_last_snapshot.get('E100')} threshold={edge_decay_last_snapshot.get('baseline_threshold_e100')} n_e100={edge_decay_last_snapshot.get('n_trades_used_e100')}",
                                )
                                edge_decay_baseline_blocked_emitted = True
                            if edge_decay_last_snapshot.get("cut_applied"):
                                _log_event_unified(
                                    events_unified_path,
                                    events,
                                    run_id=run_id,
                                    decision_id=open_pos.decision_id,
                                    action_id="",
                                    ts_utc=now_iso,
                                    symbol=open_pos.symbol,
                                    event="POLICY_AUTO_CUT_APPLIED",
                                    side=open_pos.side,
                                    price=exec_exit,
                                    qty=open_pos.size_units,
                                    r_multiple=rm,
                                    equity=equity,
                                    reason=f"triggers={','.join(edge_decay_last_snapshot.get('triggers_hit', []))}",
                                )
                        except Exception:
                            pass

                # Write outcome row
                _append_csv(
                    outcome_log_path,
                    OUTCOME_LOG_HEADER,
                    {
                        "ts_eval_utc": _utc_iso(),
                        "decision_id": open_pos.decision_id,
                        "symbol": open_pos.symbol,
                        "ltf": ltf,
                        "side": open_pos.side,
                        "entry_ts_utc": open_pos.entry_ts_utc,
                        "entry_price": f"{open_pos.entry_price:.8f}",
                        "sl_price": f"{open_pos.sl_price:.8f}",
                        "tp1_price": f"{open_pos.tp1_price:.8f}",
                        "tp2_price": f"{open_pos.tp2_price:.8f}",
                        "status": status,
                        "exit_ts_utc": now_iso,
                        "exit_price": f"{exec_exit:.8f}",
                        "bars_held": str(int(open_pos.bars_held)),
                        "mfe_pct": f"{mfe_pct:.4f}",
                        "mae_pct": f"{mae_pct:.4f}",
                        "r_multiple": rm_s,
                        "exit_reason": exit_reason,
                        "pnl_usd": f"{pnl:.6f}",
                        "equity_usd": f"{equity:.6f}",
                    },
                )

                _log_event(events_path, events, now_iso, symbol, status, open_pos.side, exec_exit, rm, equity)
                _log_event_unified(
                    events_unified_path,
                    events,
                    run_id=run_id,
                    decision_id=open_pos.decision_id,
                    action_id="",
                    ts_utc=now_iso,
                    symbol=open_pos.symbol,
                    event=status,
                    side=open_pos.side,
                    price=exec_exit,
                    qty=open_pos.size_units,
                    r_multiple=rm,
                    equity=equity,
                    reason=exit_reason,
                )
                close_executed_count += 1
                stats["close_executed_count"] += 1

                # Equity point
                _append_csv(
                    equity_path,
                    EQUITY_HEADER,
                    {
                        "ts_utc": now_iso,
                        "equity_usd": f"{equity:.6f}",
                        "peak_equity_usd": f"{peak_equity:.6f}",
                        "dd_pct": f"{dd_pct:.4f}",
                        "open_trade": "0",
                    },
                )

                # Edge decay update on executed outcome (replay-only)
                if edge_decay_enabled:
                    try:
                        edge_decay_last_snapshot = edge_decay.update_on_close(
                            symbol=open_pos.symbol,
                            side=open_pos.side,
                            r_multiple=rm,
                            ts_utc=now_iso,
                        )
                        if edge_decay_last_snapshot.get("trigger_A"):
                            edge_decay_trigger_count += 1
                        threshold_val = edge_decay_last_snapshot.get("baseline_threshold_e100")
                        if edge_decay_last_snapshot.get("baseline_set") and not edge_decay_baseline_set_emitted:
                            _log_event_unified(
                                events_unified_path,
                                events,
                                run_id=run_id,
                                decision_id=open_pos.decision_id if open_pos else "",
                                action_id="",
                                ts_utc=now_iso,
                                symbol=open_pos.symbol if open_pos else symbol,
                                event="EDGE_DECAY_BASELINE_SET",
                                side=open_pos.side if open_pos else side,
                                price=exec_exit if open_pos else px_close,
                                qty=open_pos.size_units if open_pos else size_units,
                                r_multiple=edge_decay_last_snapshot.get("E100"),
                                equity=equity,
                                reason=f"E100={edge_decay_last_snapshot.get('E100')} n_e100={edge_decay_last_snapshot.get('n_trades_used_e100')} threshold={threshold_val}",
                            )
                            edge_decay_baseline_set_emitted = True
                        if (
                            not edge_decay_last_snapshot.get("baseline_set")
                            and edge_decay_last_snapshot.get("baseline_blocked_reason")
                            and not edge_decay_baseline_blocked_emitted
                        ):
                            _log_event_unified(
                                events_unified_path,
                                events,
                                run_id=run_id,
                                decision_id=open_pos.decision_id if open_pos else "",
                                action_id="",
                                ts_utc=now_iso,
                                symbol=open_pos.symbol if open_pos else symbol,
                                event="EDGE_DECAY_BASELINE_BLOCKED",
                                side=open_pos.side if open_pos else side,
                                price=exec_exit if open_pos else px_close,
                                qty=open_pos.size_units if open_pos else size_units,
                                r_multiple=edge_decay_last_snapshot.get("E100"),
                                equity=equity,
                                reason=f"{edge_decay_last_snapshot.get('baseline_blocked_reason')} E100={edge_decay_last_snapshot.get('E100')} threshold={threshold_val} n_e100={edge_decay_last_snapshot.get('n_trades_used_e100')}",
                            )
                            edge_decay_baseline_blocked_emitted = True
                        if edge_decay_last_snapshot.get("cut_applied"):
                            _log_event_unified(
                                events_unified_path,
                                events,
                                run_id=run_id,
                                decision_id=open_pos.decision_id,
                                action_id="",
                                ts_utc=now_iso,
                                symbol=open_pos.symbol,
                                event="POLICY_AUTO_CUT_APPLIED",
                                side=open_pos.side,
                                price=exec_exit,
                                qty=open_pos.size_units,
                                r_multiple=rm,
                                equity=equity,
                                reason=f"triggers={','.join(edge_decay_last_snapshot.get('triggers_hit', []))}",
                            )
                    except Exception:
                        pass
                # Clear exposure & position
                exposure.clear()
                open_pos = None

        # B) If no open position -> consider OPEN (paper_auto_open)
        if open_pos is None:
            if not (_is_open_intent(decision_action) and paper_auto_open and mode in {"REPLAY", "PAPER", "REPLAY_PAPER"}):
                prev_scn = scn
                continue

            # Price plan at current close (always available for the OPEN path)
            px_close = float(df_l["close"].iloc[i])
            open_attempt_count += 1
            stats["open_attempt_count"] += 1
            block_reason = None
            stats["open_branch_entered_count"] += 1
            blocked_before = sum(blocked_by_counts.values())
            open_exec_before = stats["open_executed_count"]
            stats["guard_reached_count"] += 1
            stats["guard_entered_count"] += 1
            if stats["guard_entered_count"] <= 3:
                print(f"GUARD_ENTER attempt={open_attempt_count} blocked_sum_before={blocked_before} open_exec_before={open_exec_before}")
            if open_attempt_count <= 3:
                print(f"[REPLAY] blocked_by_counts id(open_branch)={id(blocked_by_counts)} sum_before={blocked_before}")
            # Trace a few open attempts for debugging (limited spam)
            if open_attempt_count <= 5 or open_attempt_count % 50 == 0:
                print(
                    f"TRACE_OPEN_PIPE i={i} side={getattr(plan, 'side', None) or scn.side} px={px_close} policy_mode={policy_mode} mode={mode} paper_auto_open={paper_auto_open}"
                )

            try:
                side = (scn.side or "").upper().strip()
                if side not in {"LONG", "SHORT"} and force_side_when_missing:
                    side = "LONG"
                if side not in {"LONG", "SHORT"}:
                    executed_action = "BLOCKED"
                    blocked_by.append("execution")
                    blocked_by_counts["execution"] += 1
                    block_reason = block_reason or "PLAN_MISSING"
                    block_reasons.append("invalid side")
                    if not logged:
                        replay_log.append({
                            "ts": now_iso,
                            "scenario": scn.state.value,
                            "side": scn.side,
                            "edge": edge.edge.value,
                            "decision_action": decision_action,
                            "executed_action": executed_action,
                            "blocked_by": blocked_by,
                            "block_reasons": block_reasons,
                        })
                        logged = True
                    prev_scn = scn
                    continue

                # SL/TP
                sl_dist = px_close * (sl_pct_default / 100.0)
                if sl_dist <= 0:
                    executed_action = "BLOCKED"
                    blocked_by.append("execution")
                    blocked_by_counts["execution"] += 1
                    block_reason = block_reason or "PLAN_MISSING"
                    block_reasons.append("invalid sl distance")
                    if not logged:
                        replay_log.append({
                            "ts": now_iso,
                            "scenario": scn.state.value,
                            "side": scn.side,
                            "edge": edge.edge.value,
                            "decision_action": decision_action,
                            "executed_action": executed_action,
                            "blocked_by": blocked_by,
                            "block_reasons": block_reasons,
                        })
                        logged = True
                    prev_scn = scn
                    continue

                if side == "LONG":
                    sl = px_close - sl_dist
                    tp1 = px_close + tp1_r * sl_dist
                    tp2 = px_close + tp2_r * sl_dist
                else:
                    sl = px_close + sl_dist
                    tp1 = px_close - tp1_r * sl_dist
                    tp2 = px_close - tp2_r * sl_dist

                rr_calc = 0.0
                try:
                    rr_calc = float(tp2_r)
                except Exception:
                    rr_calc = 0.0

                # Position sizing from RiskEngine (uses dd->risk map)
                # Note: risk_pct is in percent
                ok_size, size_units, risk_amount, size_reason = _calc_position_size(
                    balance=equity,
                    risk_pct=float(risk_pct_used),
                    entry=float(px_close),
                    sl=float(sl),
                    min_qty=sizing_min_qty,
                    min_notional=sizing_min_notional,
                    lot_step=sizing_lot_step,
                    compressed=(risk_engine.base_risk_pct > 0 and risk_pct_used < risk_engine.base_risk_pct - 1e-9),
                    margin_available=sizing_margin_available,
                    margin_required_pct=sizing_margin_required_pct,
                )
                if not ok_size:
                    executed_action = "BLOCKED"
                    reason_key = size_reason or "SIZE_ZERO"
                    blocked_by.append(reason_key.lower())
                    blocked_by_counts[reason_key] += 1
                    block_reason = block_reason or reason_key
                    block_reasons.append(reason_key)
                    if not logged:
                        replay_log.append({
                            "ts": now_iso,
                            "scenario": scn.state.value,
                            "side": scn.side,
                            "edge": edge.edge.value,
                            "decision_action": decision_action,
                            "executed_action": executed_action,
                            "blocked_by": blocked_by,
                            "block_reasons": block_reasons,
                        })
                        logged = True
                    prev_scn = scn
                    continue

                policy_blocked = False
                policy_soft_block = False
                policy_hard_block = False
                policy_reason = "Policy: allowed"
                gate_blocked = False
                risk_blocked = False
                # Policy matrix CUT_L1 check (pre-policy rules)
                regime_for_policy = str(ms_htf_gate or "UNKNOWN").upper()
                pm_state = policy_matrix.get_state(policy_matrix_state, symbol, side, regime_for_policy)
                if pm_state == "CUT_L1":
                    block_reason = block_reason or "POLICY_CUT"
                    blocked_by.append("policy_cut")
                    blocked_by_counts["POLICY_CUT"] += 1
                    _log_event_unified(
                        events_unified_path,
                        events,
                        run_id=run_id,
                        decision_id=scn.decision_id if hasattr(scn, "decision_id") else "",
                        action_id="",
                        ts_utc=now_iso,
                        symbol=symbol,
                        event="POLICY_BLOCKED",
                        side=side,
                        price=px_close,
                        qty=size_units,
                        r_multiple=None,
                        equity=equity,
                        reason=f"CUT_L1 regime={regime_for_policy}",
                    )
                    prev_scn = scn
                    continue
                # Policy check (per-symbol)
                policy_soft_block = False
                policy_hard_block = False
                policy_reason_list: list[str] = []
                if policy_enabled and policy_data and not ignore_policy:
                    allowed_sides, allowed_states_htf, allowed_states_mtf = _policy_for_symbol(policy_data, symbol)
                    if permissive and allow_htf_states_extra:
                        allowed_states_htf = list(set(allowed_states_htf + [str(s) for s in allow_htf_states_extra]))
                    conf_min = 0
                    if allowed_states_htf and ms_htf_gate not in allowed_states_htf:
                        policy_reason_list.append(f"policy: market_state_not_allowed (field=ms_htf_gate value={ms_htf_gate})")
                    if allowed_states_mtf and ms_mtf_gate not in allowed_states_mtf:
                        policy_reason_list.append(f"policy: market_state_not_allowed (field=ms_mtf_gate value={ms_mtf_gate})")
                    if allowed_sides and side not in allowed_sides:
                        policy_reason_list.append("policy: side_not_allowed")
                    if conf_min and conf_effective < conf_min:
                        policy_reason_list.append("policy: confidence below min")

                if policy_reason_list:
                    policy_reason = ";".join(policy_reason_list)
                    if policy_mode == "STRICT":
                        policy_blocked = True
                        policy_hard_block = True
                        blocked_by.append("policy")
                        blocked_by_counts["policy"] += 1
                        block_reason = block_reason or "POLICY_BLOCK"
                        block_reasons.extend(policy_reason_list)
                else:
                    policy_soft_block = True
                    # RESEARCH: do not block, but log reason
                    policy_reason = f"Policy(RESEARCH): would block: {policy_reason}"
                if not policy_reason_list:
                    policy_reason = "Policy: allowed"
                if ignore_policy and policy_enabled:
                    policy_blocked = False
                    policy_soft_block = False
                    policy_hard_block = False
                    policy_reason = "policy_ignored"

                if policy_soft_block:
                    policy_soft_block_count += 1
                if policy_hard_block:
                    policy_hard_block_count += 1
                if policy_reason_list:
                    for r in policy_reason_list:
                        policy_reason_counts[r] += 1

                # If risk engine blocks, do not open
                if not blocked_by and not policy_blocked and not skip_risk_checks:
                    risk_decision = risk_engine.can_trade(confidence=conf_effective, rr=float(rr), fsm_state=None)
                    if not risk_decision.ok:
                        code = (risk_decision.reason_code or "").upper()
                        risk_reason = "RISK_REJECT"
                        if code == "MIN_NOTIONAL":
                            risk_reason = "RISK_MIN_NOTIONAL"
                        elif code == "SIZE_ZERO":
                            risk_reason = "RISK_SIZE_ZERO"
                        elif code == "SL_TOO_TIGHT":
                            risk_reason = "RISK_SL_TOO_TIGHT"
                        elif code == "MARGIN":
                            risk_reason = "RISK_MARGIN"
                        elif code == "MAX_RISK_PCT":
                            risk_reason = "RISK_MAX_RISK_PCT"
                        elif code == "FEE_BUFFER":
                            risk_reason = "RISK_FEE_BUFFER"
                        elif code in {"CONF_INVALID", "RR_INVALID", "FSM_PAUSED", "PAUSED"}:
                            risk_reason = f"RISK_{code}"
                        risk_blocked = True
                        blocked_by.append("risk")
                        if risk_decision.reason_raw:
                            block_reasons.append(str(risk_decision.reason_raw))
                            if risk_reason == "RISK_REJECT" and len(risk_reject_raw_samples) < 3:
                                risk_reject_raw_samples.append(str(risk_decision.reason_raw))
                        blocked_by_counts["risk"] += 1
                        risk_reason_counts[risk_reason] += 1
                        block_reason = block_reason or risk_reason
                if edge_decay_enabled and not blocked_by and not policy_blocked:
                    blocked_edge, _edge_reason = edge_decay.is_blocked(symbol, side)
                    if blocked_edge:
                        blocked_by.append("edge_decay")
                        blocked_by_counts["edge_decay"] += 1
                        block_reason = block_reason or "EDGE_CUT"
                        snap = edge_decay_last_snapshot or {}
                        e50 = snap.get("E50")
                        e100 = snap.get("E100")
                        reason = "edge_decay_l1_cut"
                        if e50 is not None or e100 is not None:
                            reason = f"{reason} E50={'' if e50 is None else f'{e50:.3f}'} E100={'' if e100 is None else f'{e100:.3f}'}"
                        block_reasons.append(reason)
                # entry timing gate (replay-only, optional override)
                if (
                    entry_max_signal_age_bars_effective is not None
                    and entry_signal_age_bars is not None
                    and entry_signal_age_bars > entry_max_signal_age_bars_effective
                    and _is_open_intent(decision_action)
                ):
                    timing_bypass_used = False
                    if timing_relax_mode == "probabilistic_bypass" and timing_bypass_prob > 0:
                        try:
                            import random
                            if random.random() < timing_bypass_prob:
                                timing_bypass_used = True
                                stats["timing_bypass_used_count"] = stats.get("timing_bypass_used_count", 0) + 1
                        except Exception:
                            timing_bypass_used = False
                    if not timing_bypass_used:
                        gate_blocked = True
                        blocked_by.append("entry_timing")
                        blocked_by_counts["entry_timing"] += 1
                        stats["timing_blocked_count"] = stats.get("timing_blocked_count", 0) + 1
                        timing_reason = "TIMING_TOO_LATE"
                        timing_reason_counts[timing_reason] += 1
                        block_reason = block_reason or timing_reason
                        reason_str = f"timing_window_missed age={entry_signal_age_bars} limit={entry_max_signal_age_bars_effective}"
                        block_reasons.append(reason_str)
                        if len(timing_raw_samples) < 3:
                            timing_raw_samples.append(reason_str)
                if blocked_by or policy_blocked:
                    executed_action = "BLOCKED"
                    decision_id_for_log = _mk_decision_id(symbol, side, now_epoch)
                    for r in blocked_by:
                        blocked_by_counts[str(r)] += 1
                    if block_reason is None and blocked_by:
                        block_reason = str(blocked_by[0])
                    _append_csv(
                        decision_log_path,
                        DECISION_LOG_HEADER,
                        {
                            "ts_utc": now_iso,
                            "decision_id": decision_id_for_log,
                            "symbol": symbol,
                            "htf": htf,
                            "mtf": mtf,
                            "ltf": ltf,
                            "trade_mode_active": trade_mode_active,
                            "state": scn.state.value,
                            "side": side,
                            "confidence": f"{conf}",
                            "entry_price": f"{px_close:.8f}",
                            "sl_price": f"{sl:.8f}",
                            "tp1_price": f"{tp1:.8f}",
                            "tp2_price": f"{tp2:.8f}",
                            "rr": f"{rr:.4f}",
                            "risk_pct": f"{risk_pct_used:.4f}",
                            "position_size": f"{size_units:.8f}",
                            "dd_current": dd_current_used,
                            "risk_tier": risk_tier_used,
                            "run_id": run_id,
                            "decision_action": decision_action,
                            "plan_hash": "",
                            "policy_id": "",
                            "confidence_base": f"{conf_base}",
                            "confidence_final": f"{conf}",
                        },
                    )
                    replay_log.append({
                        "ts": now_iso,
                        "scenario": scn.state.value,
                        "side": scn.side,
                        "edge": edge.edge.value,
                        "decision_action": decision_action,
                        "executed_action": executed_action,
                        "blocked_by": blocked_by,
                        "block_reasons": block_reasons,
                    })
                    logged = True
                    prev_scn = scn
                    continue

                # Conservative executed entry
                exec_entry = _apply_slippage_and_fee_entry(px_close, side, slippage_bps, fee_bps)

                # decision_id
                did = _mk_decision_id(symbol, side, now_epoch)
            finally:
                blocked_after = sum(blocked_by_counts.values())
                open_exec_after = stats["open_executed_count"]
                if open_exec_after == open_exec_before and blocked_after == blocked_before:
                    blocked_by_counts["UNMARKED_EARLY_EXIT"] += 1
                    stats["guard_fired_count"] += 1
                    block_reason = block_reason or "UNMARKED_EARLY_EXIT"

            # decision log
            _append_csv(
                decision_log_path,
                DECISION_LOG_HEADER,
                {
                    "ts_utc": now_iso,
                    "decision_id": did,
                    "symbol": symbol,
                    "htf": htf,
                    "mtf": mtf,
                    "ltf": ltf,
                    "trade_mode_active": trade_mode_active,
                    "state": scn.state.value,
                    "side": side,
                    "confidence": f"{conf}",
                    "entry_price": f"{px_close:.8f}",
                    "sl_price": f"{sl:.8f}",
                    "tp1_price": f"{tp1:.8f}",
                    "tp2_price": f"{tp2:.8f}",
                    "rr": f"{rr_calc:.4f}",
                    "risk_pct": f"{risk_pct_used:.4f}",
                    "position_size": f"{size_units:.8f}",
                    "dd_current": dd_current_used,
                    "risk_tier": risk_tier_used,
                    "run_id": run_id,
                    "decision_action": decision_action,
                    "plan_hash": "",
                    "policy_id": "",
                    "confidence_base": f"{conf_base}",
                    "confidence_final": f"{conf}",
                },
            )
            if is_open_intent:
                _log_event_unified(
                    events_unified_path,
                    events,
                    run_id=run_id,
                    decision_id=did,
                    action_id="",
                    ts_utc=now_iso,
                    symbol=symbol,
                    event="READY",
                    side=side,
                    price=px_close,
                    qty=size_units,
                    r_multiple=None,
                    equity=equity,
                    reason="",
                )

            if did in opened_decisions:
                raise RuntimeError(f"duplicate OPEN_EXECUTED for decision_id {did}")
            else:
                opened_decisions.add(did)
                _log_event(events_path, events, now_iso, symbol, "OPEN", side, exec_entry, None, equity)
                executed_action = "OPEN"
                decision_open_counts[did] += 1
                if decision_open_counts[did] > 1:
                    raise RuntimeError(f"OPEN_EXECUTED idempotency breach for decision_id {did}")
                action_id = f"replay_auto_{did}"
                _append_csv(
                    execution_log_path,
                    EXECUTION_LOG_HEADER,
                    {
                        "ts_utc": now_iso,
                        "symbol": symbol,
                        "action_id": action_id,
                        "decision_id": did,
                        "command": "REPLAY_AUTO_OPEN",
                        "executed_action": "OPEN_EXECUTED",
                        "trade_mode_active": trade_mode_active,
                        "ok": "true",
                        "reason": "",
                        "user_id": "",
                        "fsm_state_before": "",
                        "fsm_state_after": "",
                        "trade_state_before": "",
                        "trade_state_after": "",
                        "pending_before_status": "",
                        "pending_after_status": "",
                        "run_id": run_id,
                        "mode": mode,
                        "dry_run": "true",
                        "blocked_by": "",
                        "block_reasons": "",
                        "exchange_order_id": "",
                        "idempotent_noop": "",
                    },
                )
                _log_event_unified(
                    events_unified_path,
                    events,
                    run_id=run_id,
                    decision_id=did,
                    action_id=action_id,
                    ts_utc=now_iso,
                    symbol=symbol,
                    event="OPEN_EXECUTED",
                    side=side,
                    price=exec_entry,
                    qty=size_units,
                    r_multiple=None,
                    equity=equity,
                    reason="",
                )

            # Open paper position
            open_pos = PaperPosition(
                decision_id=did,
                symbol=symbol,
                side=side,
                open_executed=True,
                entry_ts_utc=now_iso,
                entry_epoch=now_epoch,
                entry_price=exec_entry,
                sl_price=float(sl),
                tp1_price=float(tp1),
                tp2_price=float(tp2),
                size_units=float(size_units),
                risk_amount_usd=float(risk_amount),
                bars_held=0,
            )
            open_executed_count += 1
            stats["open_executed_count"] += 1
            executed_action = "OPEN_EXECUTED"
            exposure.set_open(symbol, side)

            # Equity point (trade opened)
            dd_pct = 0.0
            if peak_equity > 0:
                dd_pct = (peak_equity - equity) / peak_equity * 100.0
            _append_csv(
                equity_path,
                EQUITY_HEADER,
                {
                    "ts_utc": now_iso,
                    "equity_usd": f"{equity:.6f}",
                    "peak_equity_usd": f"{peak_equity:.6f}",
                    "dd_pct": f"{dd_pct:.4f}",
                    "open_trade": "1",
                },
                )

        # Per-attempt guard to ensure every attempt has a blocker or exec
        blocked_after = sum(blocked_by_counts.values())
        open_exec_after = stats["open_executed_count"]
        if not logged:
            replay_log.append({
                "ts": now_iso,
                "scenario": scn.state.value,
                "side": scn.side,
                "edge": edge.edge.value,
                "decision_action": decision_action,
                "executed_action": executed_action,
                "blocked_by": blocked_by,
                "block_reasons": block_reasons,
            })

        # Dense decision snapshot logging
        policy_blocked = 'policy_blocked' in locals() and policy_blocked
        risk_blocked = 'risk_blocked' in locals() and risk_blocked
        blocked_by_str = ";".join(blocked_by) if blocked_by else "NONE"
        if policy_blocked and blocked_by_str == "NONE":
            blocked_by_str = "POLICY"
        if risk_blocked and blocked_by_str == "NONE":
            blocked_by_str = "RISK"
        block_reasons_str = ";".join(block_reasons) if block_reasons else ""
        trade_ok = (not blocked_by) and is_open_intent
        if is_open_intent and not trade_ok:
            open_blocked_count += 1
            if not blocked_by:
                blocked_by.append("trade_not_ok")
                blocked_by_counts["trade_not_ok"] += 1
        if trade_ok:
            if did:
                _log_event_unified(
                    events_unified_path,
                    events,
                    run_id=run_id,
                    decision_id=did,
                    action_id="",
                    ts_utc=now_iso,
                    symbol=symbol,
                    event="OPEN_ATTEMPT",
                    side=side,
                    price=px_close,
                    qty=size_units,
                    r_multiple=None,
                    equity=equity,
                    reason="",
                )
        decision_action_counts[decision_action] += 1
        blocked_by_counts[blocked_by_str] += 1
        if block_reasons_str:
            block_reasons_counts[block_reasons_str] += 1
        if prev_scn is None or (scn and prev_scn and scn.state != prev_scn.state):
            last_scenario_change_bar = i

        entry_raw_for_trace = decision_action if _is_open_intent(decision_action) else ""
        trace = _build_trace(
            bars_ok=True,
            scenario_state=scn.state.value if scn else "",
            scenario_reason="",
            entry_raw=entry_raw_for_trace,
            entry_reason="",
            plan_present=decision_action == "OPEN",
            plan_rr=float(rr_calc if 'rr_calc' in locals() else rr if 'rr' in locals() else 0.0),
            plan_reason="",
            gate_ok=None if blocked_by_str == "NONE" else False,
            gate_reasons=block_reasons_str,
            risk_ok=None if not risk_blocked else False,
            risk_reasons=";".join(block_reasons) if risk_blocked else "",
            confidence_base_val=conf_base,
            confidence_final_val=conf,
            confidence_effective_val=conf_effective,
            htf_state_val=ms_htf_gate,
            mtf_state_val=ms_mtf_gate,
            ltf_state_val=ltf,
        )
        src = _decision_source(trace)
        decision_source_counts[src] += 1
        scenario_state_counts[trace.get("scenario_state", "") or ""] += 1
        entry_raw_counts[trace.get("entry_raw", "") or ""] += 1
        plan_present_counts["true" if trace.get("plan_present") else "false"] += 1
        cov_htf = ms_htf_gate or ""
        cov_mtf = ms_mtf_gate or ""
        cov_ltf = ltf or ""
        cov_scn = trace.get("scenario_state", "") or ""
        cov_entry = trace.get("entry_raw", "") or ""
        htf_state_counts[cov_htf or "UNKNOWN"] += 1
        mtf_state_counts[cov_mtf or "UNKNOWN"] += 1
        ltf_state_counts[cov_ltf or "UNKNOWN"] += 1
        scenario_coverage_counts[cov_scn or "UNKNOWN"] += 1
        entry_raw_coverage_counts[cov_entry or "UNKNOWN"] += 1
        coverage_matrix_counts[(cov_htf or "UNKNOWN", cov_scn or "UNKNOWN", cov_entry or "UNKNOWN")] += 1
        _maybe_log_decision_snapshot(
            bar_idx=i,
            ts_utc=now_iso,
            decision_id=decision_id_for_log,
            decision_action=decision_action,
            trade_ok=trade_ok,
            blocked_by=blocked_by,
            block_reasons=block_reasons,
            confidence=conf,
            confidence_base=conf_base,
            state_value=scn.state.value,
            side_value=side_for_log,
        )

        # Entry observability (no logic change)
        entry_raw = trace.get("entry_raw", "")
        entry_checks_failed: list[str] = []
        gate_reasons = ";".join(block_reasons)
        risk_reasons_str = ";".join(block_reasons) if risk_blocked else ""
        ms_val = (scn.state.value if scn else "") or ""
        ltf_context = {
            "pullback_seen": "pullback" in gate_reasons.lower() or "retouch" in gate_reasons.lower(),
            "confirmation_seen": "confirm" in gate_reasons.lower() or "validation" in gate_reasons.lower(),
        }
        # side for pullback scan (scenario first)
        side_expected_for_scan = getattr(plan, "side", "") if plan else ""
        side_source_for_scan = "scenario" if side_expected_for_scan else ""
        side_missing_reason = ""
        side_fallback_eligible = False
        side_fallback_rejected_reason = ""

        # --- Bias computation (replay-only observability) ---
        bias_available = False
        bias_value = ""
        bias_source = ""
        bias_reason_unavailable = "not_computed"
        bias_compute_called = False
        bias_compute_error = ""
        reason_not_computed = ""
        htf_bias_val = None
        ltf_bias_val = None
        merged_bias_val = None
        features_ready_htf = len(h_state_slice) > 0
        features_ready_ltf = len(l_state_slice) > 0
        try:
            bias_compute_called = True
            # compute LTF/HTF bias via structure_bias if data available
            if features_ready_ltf:
                ltf_bias_val = structure_bias(l_state_slice)
            if features_ready_htf:
                htf_bias_val = structure_bias(h_state_slice)
            chosen = None
            if ltf_bias_val is not None:
                try:
                    if not math.isnan(float(ltf_bias_val)):
                        chosen = float(ltf_bias_val)
                        bias_source = "ltf"
                except Exception:
                    pass
            if chosen is None and htf_bias_val is not None:
                try:
                    if not math.isnan(float(htf_bias_val)):
                        chosen = float(htf_bias_val)
                        bias_source = "htf"
                except Exception:
                    pass
            merged_bias_val = chosen
            if merged_bias_val is None:
                bias_reason_unavailable = "missing_features"
            else:
                bias_available = True
                if merged_bias_val > 0:
                    bias_value = 1
                elif merged_bias_val < 0:
                    bias_value = -1
                else:
                    bias_value = 0
                bias_reason_unavailable = ""
        except Exception as e:
            bias_compute_error = str(e)
            bias_reason_unavailable = "exception"
        if not bias_available and not bias_reason_unavailable:
            bias_reason_unavailable = "compute_not_called"
        # attach to context for downstream consumers
        ltf_context["structure_bias"] = merged_bias_val if bias_available else ""
        ltf_context["bias"] = merged_bias_val if bias_available else ""
        ltf_context["ltf_bias"] = ltf_bias_val if ltf_bias_val is not None else ""
        ltf_context["htf_bias"] = htf_bias_val if htf_bias_val is not None else ""
        if not side_expected_for_scan and pullback_fix_allow_bias_side:
            if bias_available and bias_value:
                side_expected_for_scan = "LONG" if bias_value > 0 else "SHORT"
                side_source_for_scan = "bias_fallback"
            else:
                side_fallback_rejected_reason = (
                    "bias_zero"
                    if bias_available and bias_value == 0
                    else ("bias_unavailable" if not bias_available else "flag_off")
                )
        if not side_expected_for_scan:
            if scn is None or getattr(scn, "state", None) is None or str(getattr(scn.state, "value", "")).upper() in ("NONE", "WEAK", ""):
                side_missing_reason = "scenario_none"
            elif scn and not getattr(scn, "side", None):
                side_missing_reason = "scenario_no_side"
            else:
                side_missing_reason = "unknown"
        side_fallback_eligible = bool(
            pullback_fix_allow_bias_side and not side_expected_for_scan and bias_available and bias_value not in ("", 0)
        )
        if bias_probe_enabled:
            reason_not_computed = ""
            if not isinstance(ltf_context, dict):
                reason_not_computed = "missing_ltf_context"
            elif not bias_compute_called:
                reason_not_computed = "compute_not_called"
            elif not bias_available:
                if bias_reason_unavailable in ("nan", "nan_bias"):
                    reason_not_computed = "nan_bias"
                elif bias_reason_unavailable == "exception":
                    reason_not_computed = "exception"
                elif bias_reason_unavailable == "missing_features":
                    reason_not_computed = "missing_features"
                else:
                    reason_not_computed = "compute_not_called"
            probe_bias_available = False
            probe_bias_value = ""
            probe_reads_from = "ltf_context.bias"
            if isinstance(ltf_context, dict) and "bias" in ltf_context:
                try:
                    probe_bias_val = ltf_context.get("bias")
                    if probe_bias_val not in ("", None):
                        probe_bias_float = float(probe_bias_val)
                        if not math.isnan(probe_bias_float):
                            probe_bias_available = True
                            if probe_bias_float > 0:
                                probe_bias_value = 1
                            elif probe_bias_float < 0:
                                probe_bias_value = -1
                            else:
                                probe_bias_value = 0
                except Exception:
                    probe_bias_available = False
            probe_bias_reason_unavailable = ""
            if not probe_bias_available:
                if not isinstance(ltf_context, dict) or "bias" not in ltf_context:
                    probe_bias_reason_unavailable = "missing_ctx_field"
                elif not bias_compute_called:
                    probe_bias_reason_unavailable = "compute_not_called"
                else:
                    probe_bias_reason_unavailable = bias_reason_unavailable or "not_computed"
            bias_trace_row = {
                "ts_utc": now_iso,
                "symbol": symbol,
                "bar_index": i,
                "htf_bias_value": htf_bias_val if htf_bias_val is not None else "",
                "htf_bias_available": htf_bias_val is not None and not math.isnan(float(htf_bias_val)) if htf_bias_val is not None else False,
                "ltf_bias_value": ltf_bias_val if ltf_bias_val is not None else "",
                "ltf_bias_available": ltf_bias_val is not None and not math.isnan(float(ltf_bias_val)) if ltf_bias_val is not None else False,
                "merged_bias_value": merged_bias_val if bias_available else "",
                "merged_bias_available": bias_available,
                "bias_compute_called": bias_compute_called,
                "bias_compute_error": bias_compute_error,
                "features_ready_htf": features_ready_htf,
                "features_ready_ltf": features_ready_ltf,
                "reason_not_computed": reason_not_computed,
                "truth_bias_available": bias_available,
                "truth_bias_value": bias_value if bias_available else "",
                "truth_bias_source": bias_source if 'bias_source' in locals() else "",
                "truth_bias_error": bias_compute_error or "",
                "probe_bias_available": probe_bias_available,
                "probe_bias_value": probe_bias_value,
                "probe_reads_from": probe_reads_from,
                "probe_bias_reason_unavailable": probe_bias_reason_unavailable,
            }
            _append_jsonl(bias_trace_path, bias_trace_row)
            bias_trace_rows += 1
            if bias_available:
                bias_available_rows += 1
                bias_value_counts[str(bias_value)] += 1
            if probe_bias_available:
                probe_bias_available_rows += 1
            if reason_not_computed:
                bias_reason_counts[reason_not_computed] += 1
        pullback_fallback_used = False
        pullback_fallback_rejected = False
        pullback_fallback_reject_reason = ""
        pullback_fallback_type = ""
        pullback_fallback_lookback = None
        pullback_fallback_attempted = False
        pullback_age_bars = None
        if last_scenario_change_bar is not None:
            # crude proxy: age since scenario change if pullback flag present
            pullback_age_bars = entry_signal_age_bars
        pullback_limit_bars = None
        entry_cfg_pullback = entry_cfg.get("pullback_max_age_bars")
        if entry_cfg_pullback is not None:
            try:
                pullback_limit_bars = int(entry_cfg_pullback)
            except Exception:
                pullback_limit_bars = None
        # Pullback candidate instrumentation (replay-only, observability)
        pullback_candidate_seen = ltf_context.get("pullback_seen") if isinstance(ltf_context, dict) else None
        pullback_candidate_type = None
        pullback_strength = None
        pullback_threshold = None
        pullback_side_ok = None
        pullback_fail_code = ""
        primary_candidate_present = bool(pullback_candidate_seen)
        # replay-only: try supplying fallback pullback refs if generator missing
        if pullback_fix_enabled and not ltf_context.get("pullback_seen") and side_expected_for_scan:
            pullback_fallback_attempted = True
            cand, dbg_fb = _fallback_pullback_candidate(l_state_slice, side_expected_for_scan, pullback_fix_fallback_lookback)
            if cand:
                pullback_fallback_used = True
                pullback_fallback_type = "fallback_swing"
                pullback_fallback_lookback = pullback_fix_fallback_lookback
                ltf_context["pullback_seen"] = True
                ltf_context["anchor_present"] = True
                ltf_context["swing_ref_present"] = True
                ltf_context["anchor_price"] = cand.get("anchor_price")
                ltf_context["anchor_ts"] = cand.get("anchor_ts")
                ltf_context["retrace_pct"] = cand.get("retrace_pct")
                pullback_candidate_seen = True
                pullback_candidate_type = cand.get("type", "fallback_swing")
                pullback_strength = cand.get("strength")
                pullback_threshold = cand.get("retrace_pct")
                pullback_side_ok = True
                if pullback_age_bars is None:
                    pullback_age_bars = 0
                ltf_context["pullback_fallback_debug"] = dbg_fb
            else:
                pullback_fallback_rejected = True
                pullback_fallback_reject_reason = str(dbg_fb.get("reason", "fallback_rejected"))
                ltf_context["pullback_fallback_debug"] = dbg_fb
        pullback_fallback_b2_attempted = False
        pullback_fallback_b2_used = False
        pullback_fallback_b2_reject_reason = ""
        pullback_fallback_b2_retrace_pct = None
        pullback_fallback_b2_age_bars = None
        if pullback_fix_b2_enabled and not primary_candidate_present:
            pullback_fallback_b2_attempted = True
            if pullback_fix_b2_require_bias_side and not side_expected_for_scan:
                pullback_fallback_b2_reject_reason = "missing_side"
            else:
                try:
                    df_slice = l_state_slice.tail(max(1, pullback_fix_b2_lookback))
                    if len(df_slice) > 1:
                        if side_expected_for_scan:
                            if side_expected_for_scan.upper() == "LONG":
                                idx = df_slice["high"].idxmax()
                                anchor_price = float(df_slice.loc[idx, "high"])
                            else:
                                idx = df_slice["low"].idxmin()
                                anchor_price = float(df_slice.loc[idx, "low"])
                            last_close = float(df_slice["close"].iloc[-1])
                            if side_expected_for_scan.upper() == "LONG":
                                retrace_pct = (anchor_price - last_close) / anchor_price if anchor_price else 0.0
                            else:
                                retrace_pct = (last_close - anchor_price) / anchor_price if anchor_price else 0.0
                            pullback_fallback_b2_retrace_pct = retrace_pct
                            if retrace_pct < pullback_fix_b2_min_retrace or retrace_pct > pullback_fix_b2_max_retrace:
                                pullback_fallback_b2_reject_reason = "retrace_out_of_bounds"
                            else:
                                pullback_fallback_b2_age_bars = entry_signal_age_bars
                                if pullback_fallback_b2_age_bars is not None and pullback_fallback_b2_age_bars > pullback_fix_b2_max_age_bars:
                                    pullback_fallback_b2_reject_reason = "candidate_too_old"
                                else:
                                    pullback_candidate_seen = True
                                    primary_candidate_present = False
                                    pullback_candidate_type = "fallback_b2"
                                    pullback_strength = retrace_pct
                                pullback_threshold = pullback_strength
                                pullback_side_ok = True
                                pullback_fallback_b2_used = True
                                scan_drop_reason_top = "pullback_candidate_fallback_used"
                                fix_b_applied = True
                        else:
                            pullback_fallback_b2_reject_reason = "missing_side"
                    else:
                        pullback_fallback_b2_reject_reason = "insufficient_bars"
                except Exception:
                    pullback_fallback_b2_reject_reason = "fallback_exception"
            if pullback_fallback_b2_attempted and not pullback_fallback_b2_used and not pullback_fallback_b2_reject_reason:
                pullback_fallback_b2_reject_reason = "unknown"
        if pullback_fail_code == "no_pullback_candidate":
            if pullback_fallback_b2_used:
                pullback_fail_code = "pullback_candidate_fallback_used"
            elif pullback_fallback_b2_attempted:
                pullback_fail_code = "no_pullback_candidate_primary"
        if not pullback_candidate_seen and not pullback_fail_code:
            pullback_fail_code = "no_pullback_candidate_primary"
        pullback_fallback_b2_attempted = False
        pullback_fallback_b2_used = False
        pullback_fallback_b2_reject_reason = ""
        pullback_fallback_b2_retrace_pct = None
        pullback_fallback_b2_age_bars = None
        if pullback_fix_b2_enabled and not primary_candidate_present:
            pullback_fallback_b2_attempted = True
            if pullback_fix_b2_require_bias_side and not side_expected_for_scan:
                pullback_fallback_b2_reject_reason = "missing_side"
            else:
                try:
                    df_slice = l_state_slice.tail(max(1, pullback_fix_b2_lookback))
                    if len(df_slice) > 1:
                        if side_expected_for_scan:
                            if side_expected_for_scan.upper() == "LONG":
                                idx = df_slice["high"].idxmax()
                                anchor_price = float(df_slice.loc[idx, "high"])
                            else:
                                idx = df_slice["low"].idxmin()
                                anchor_price = float(df_slice.loc[idx, "low"])
                            last_close = float(df_slice["close"].iloc[-1])
                            if side_expected_for_scan.upper() == "LONG":
                                retrace_pct = (anchor_price - last_close) / anchor_price if anchor_price else 0.0
                            else:
                                retrace_pct = (last_close - anchor_price) / anchor_price if anchor_price else 0.0
                            pullback_fallback_b2_retrace_pct = retrace_pct
                            if retrace_pct < pullback_fix_b2_min_retrace or retrace_pct > pullback_fix_b2_max_retrace:
                                pullback_fallback_b2_reject_reason = "retrace_out_of_bounds"
                            else:
                                pullback_fallback_b2_age_bars = entry_signal_age_bars
                                if pullback_fallback_b2_age_bars is not None and pullback_fallback_b2_age_bars > pullback_fix_b2_max_age_bars:
                                    pullback_fallback_b2_reject_reason = "candidate_too_old"
                                else:
                                    pullback_candidate_seen = True
                                    primary_candidate_present = False
                                    pullback_candidate_type = "fallback_b2"
                                    pullback_strength = retrace_pct
                                    pullback_threshold = pullback_strength
                                    pullback_side_ok = True
                                    pullback_fallback_b2_used = True
                                    scan_drop_reason_top = "pullback_candidate_fallback_used"
                        else:
                            pullback_fallback_b2_reject_reason = "missing_side"
                    else:
                        pullback_fallback_b2_reject_reason = "insufficient_bars"
                except Exception:
                    pullback_fallback_b2_reject_reason = "fallback_exception"
            if pullback_fallback_b2_attempted and not pullback_fallback_b2_used and not pullback_fallback_b2_reject_reason:
                pullback_fallback_b2_reject_reason = "unknown"
        # map decision_source/flags to explicit reasons (observability only)
        if src == "plan_missing":
            entry_checks_failed.append("plan_missing")
        elif src == "gate_blocked":
            entry_checks_failed.append("gate_blocked")
        elif src == "risk_blocked":
            entry_checks_failed.append("risk_gate")
        elif src == "scenario_none":
            entry_checks_failed.append("scenario_none")

        confirm_age_bars = entry_signal_age_bars
        confirm_limit_bars = confirmation_max_age_bars
        if decision_action not in open_like_actions or src == "entry_not_ready":
            low_ms = ms_val.lower()
            gr_low = gate_reasons.lower()
            if risk_blocked and "risk_gate" not in entry_checks_failed:
                entry_checks_failed.append("risk_gate")
            if "vol" in gr_low or "atr" in gr_low:
                entry_checks_failed.append("volatility_filter")
            if entry_max_signal_age_bars is not None and entry_signal_age_bars is not None and entry_signal_age_bars > entry_max_signal_age_bars:
                entry_checks_failed.append("timing_window_missed")
            if "pullback" in gr_low or "retouch" in gr_low or "range" in low_ms:
                # apply replay-only permissive window for pullback age if available
                pullback_ok = bool(pullback_candidate_seen)
                if pullback_limit_bars is not None and pullback_age_bars is not None:
                    pullback_ok = pullback_ok or (pullback_age_bars <= pullback_limit_bars)
                if not pullback_ok:
                    entry_checks_failed.append("ltf_pullback_missing")
            confirm_seen = "confirm" in gr_low or "validation" in gr_low or ltf_context.get("confirmation_seen", False)
            if confirmation_max_age_bars is not None:
                # Only mark confirmation_failed if age exceeds limit or confirmation never seen
                if not confirm_seen:
                    entry_checks_failed.append("confirmation_failed")
                elif confirm_age_bars is None or confirm_age_bars > confirmation_max_age_bars:
                    entry_checks_failed.append("confirmation_failed")
            else:
                if confirm_seen:
                    entry_checks_failed.append("confirmation_failed")
            if not entry_checks_failed:
                eraw = (entry_raw or "").lower()
                if eraw in ("", "none", "not_ready", "no_entry"):
                    entry_checks_failed.append("confirmation_failed")
                else:
                    entry_checks_failed.append("other")
        # Threshold snapshot (best-effort placeholders; no logic change)
        entry_thresholds_snapshot = {"max_signal_age_bars": 0}
        if entry_max_signal_age_bars is not None:
            entry_thresholds_snapshot["max_signal_age_bars"] = entry_max_signal_age_bars
        if confirmation_max_age_bars is not None:
            entry_thresholds_snapshot["confirmation_max_age_bars"] = confirmation_max_age_bars
        if pullback_limit_bars is not None:
            entry_thresholds_snapshot["pullback_max_age_bars"] = pullback_limit_bars
        timing_ref_name = "since_scenario_change" if last_scenario_change_bar is not None else ""
        entry_blocked_by = ""
        if entry_checks_failed:
            # priority: risk > vol > timing > confirm > pullback > other
            checks_join = " ".join(entry_checks_failed)
            if "risk_gate" in checks_join or "risk" in checks_join:
                entry_blocked_by = "risk_gate"
            elif "volatility_filter" in checks_join or "vol" in checks_join or "atr" in checks_join:
                entry_blocked_by = "volatility_filter"
            elif "timing_window_missed" in checks_join or (
                entry_max_signal_age_bars is not None
                and entry_signal_age_bars is not None
                and entry_signal_age_bars > entry_max_signal_age_bars
            ):
                entry_blocked_by = "timing_window_missed"
            elif "confirmation_failed" in checks_join or "confirm" in checks_join:
                entry_blocked_by = "confirmation_failed"
            elif "ltf_pullback_missing" in checks_join or "pullback" in checks_join or "retouch" in checks_join:
                entry_blocked_by = "ltf_pullback_missing"
            else:
                entry_blocked_by = "other"

        confirm_seen = (
            ("confirmation_seen" in ltf_context and ltf_context["confirmation_seen"])
            or ("confirm" in gate_reasons.lower())
            or ("validation" in gate_reasons.lower())
        )
        confirm_strength = ""  # no explicit strength available
        confirm_threshold = ""  # no explicit threshold available
        confirm_signal_ts_or_bar = last_scenario_change_bar if last_scenario_change_bar is not None else ""
        confirm_fail_code = ""
        confirm_missing_reason = ""
        if isinstance(ltf_context, dict):
            ltf_context["pullback_age_bars"] = pullback_age_bars
        confirm_debug_flags: dict[str, Any] = {
            "ltf_pullback_seen": ltf_context.get("pullback_seen") if isinstance(ltf_context, dict) else None,
            "ltf_pullback_age_bars": ltf_context.get("pullback_age_bars") if isinstance(ltf_context, dict) else None,
            "confirmation_candidate_seen": ltf_context.get("confirmation_seen") if isinstance(ltf_context, dict) else None,
            "ltf_break_seen": ltf_context.get("break_seen") if isinstance(ltf_context, dict) else None,
            "vol_ok": ltf_context.get("vol_ok") if isinstance(ltf_context, dict) else None,
            "atr_ok": ltf_context.get("atr_ok") if isinstance(ltf_context, dict) else None,
            "risk_ok": False if risk_blocked else True,
            "policy_ok": False if policy_blocked else True,
            "side": getattr(plan, "side", "") if plan is not None else "",
            "market_state_htf": ms_htf_gate,
        }
        if entry_blocked_by == "confirmation_failed":
            if not confirm_seen:
                confirm_fail_code = "no_confirm_signal"
                if isinstance(ltf_context, dict):
                    if ltf_context.get("pullback_seen") is False:
                        confirm_missing_reason = "missing_pullback"
                    elif ltf_context.get("break_seen") is False:
                        confirm_missing_reason = "missing_ltf_break"
                    elif ltf_context.get("vol_ok") is False or ltf_context.get("atr_ok") is False:
                        confirm_missing_reason = "missing_volatility_ok"
                if not confirm_missing_reason:
                    confirm_missing_reason = "no_confirm_signal"
            elif (
                confirm_age_bars is not None
                and confirmation_max_age_bars is not None
                and confirm_age_bars > confirmation_max_age_bars
            ):
                confirm_fail_code = "confirm_too_old"
            elif confirm_strength != "" and confirm_threshold != "":
                try:
                    if float(confirm_strength) < float(confirm_threshold):
                        confirm_fail_code = "confirm_below_threshold"
                except Exception:
                    confirm_fail_code = "confirm_unknown"
            else:
                confirm_fail_code = "confirm_unknown"
        if confirm_missing_reason == "missing_pullback":
            if pullback_candidate_seen is False or pullback_candidate_seen is None:
                pullback_fail_code = "no_pullback_candidate"
            elif pullback_limit_bars is not None and pullback_age_bars is not None and pullback_age_bars > pullback_limit_bars:
                pullback_fail_code = "candidate_too_old"
            elif pullback_side_ok is False:
                pullback_fail_code = "candidate_conflicts_side"
            elif pullback_threshold is not None and pullback_strength is not None:
                try:
                    if float(pullback_strength) < float(pullback_threshold):
                        pullback_fail_code = "candidate_below_threshold"
                except Exception:
                    pullback_fail_code = "pullback_unknown"
            if not pullback_fail_code:
                pullback_fail_code = "pullback_unknown"
        confirm_debug = ""
        if confirm_fail_code:
            confirm_debug = f"seen={int(bool(confirm_seen))};age={confirm_age_bars};limit={confirmation_max_age_bars}"
        confirm_debug_flags_json = ""
        if confirm_debug_flags:
            try:
                confirm_debug_flags_json = json.dumps(confirm_debug_flags, ensure_ascii=False)
            except Exception:
                confirm_debug_flags_json = ""
        confirm_stage = ""
        if entry_blocked_by == "confirmation_failed":
            if not confirm_seen or confirm_missing_reason:
                confirm_stage = "signal_detect"
            elif confirm_fail_code == "confirm_too_old":
                confirm_stage = "signal_age"
            elif confirm_fail_code == "confirm_below_threshold":
                confirm_stage = "signal_validate"
            elif confirm_fail_code == "confirm_conflict_side":
                confirm_stage = "conflict_side"
            elif confirm_fail_code:
                confirm_stage = "other"
        confirm_signal_found = bool(confirm_seen)
        confirm_signal_strength_val = ""
        try:
            confirm_signal_strength_val = float(confirm_strength)
        except Exception:
            confirm_signal_strength_val = ""
        confirm_signal_age_val = confirm_age_bars if confirm_age_bars is not None else ""
        confirm_ref_name = timing_ref_name or ""
        candidate_path = "not_called"
        prereq_fail = ""
        anchor_present = 0
        anchor_type = ""
        anchor_age_bars = ""
        swing_ref_present = 0
        swing_ref_type = ""
        swing_ref_age_bars = ""
        observed_best_retrace = ""
        observed_best_strength = ""
        min_retrace_required = ""
        max_retrace_allowed = ""
        scan_candidates_found = 0
        scan_candidates_after_side = 0
        scan_candidates_after_threshold = 0
        scan_drop_reason_top = ""
        fix_b_applied = False
        primary_candidate_present = False
        call_gate_code = ""
        call_gate_reason = ""
        call_gate_debug: dict[str, Any] = {}
        candidate_stage = ""
        no_candidate_stage = ""
        scan_lookback_bars = 0
        scan_window_start_ts = ""
        scan_window_end_ts = ""
        bars_available = 0
        fallback_lookback_bars = 0
        # pullback probe (replay-only)
        if pullback_probe_enabled:
            trace_id = f"{run_id}|{symbol}|{decision_id_for_log or i}"
            origin_tag = "scan_stats:tools.replay:probe_block"
            candidate_path = "computed" if pullback_candidate_seen else ("early_return" if pullback_fail_code else "not_called")
            prereq_fail = pullback_fail_code if candidate_path != "computed" else ""
            # Additional tracing for MIXED split
            call_gate_code = ""
            call_gate_reason = ""
            call_gate_debug: dict[str, Any] = {}
            candidate_stage = ""
            no_candidate_stage = ""
            # scan diagnostics defaults
            scan_lookback_bars = 0
            scan_window_start_ts = ""
            scan_window_end_ts = ""
            bars_available = 0
            anchor_present = 0
            anchor_type = ""
            anchor_age_bars = ""
            swing_ref_present = 0
            swing_ref_type = ""
            swing_ref_age_bars = ""
            scan_candidates_found = 0
            scan_candidates_after_side = 0
            scan_candidates_after_threshold = 0
            scan_drop_reason_top = ""
            min_retrace_required = ""
            max_retrace_allowed = ""
            observed_best_retrace = ""
            observed_best_strength = ""
            fix_b_applied = False
            primary_candidate_present_flag = int(bool(pullback_candidate_seen))
            fallback_attempted = False
            if candidate_path == "not_called":
                # heuristics to infer gate
                if not getattr(plan, "side", ""):
                    call_gate_code = "no_side_from_scenario"
                elif scn is None or getattr(scn, "state", None) is None or str(getattr(scn.state, "value", "")).upper() in ("NONE", "WEAK", ""):
                    call_gate_code = "scenario_not_active"
                elif gate_reasons:
                    if "insufficient_bars" in gate_reasons:
                        call_gate_code = "insufficient_bars_for_pullback_eval"
                    elif "volatility" in gate_reasons:
                        call_gate_code = "volatility_global_block"
                if not call_gate_code:
                    call_gate_code = "unknown_call_gate"
                call_gate_debug = {
                    "scenario_state": getattr(scn, "state", None).value if scn and getattr(scn, "state", None) else "",
                    "scenario_side": getattr(scn, "side", "") if scn else "",
                    "side_expected": getattr(plan, "side", "") if plan else "",
                    "gate_reasons": gate_reasons,
                    "bars_available": None,
                    "anchors_present": None,
                    "fsm_state": "",
                    "entry_stage": "",
                }
            else:
                # early_return path
                candidate_stage = "scan"
                if prereq_fail in ("no_pullback_candidate", "no_pullback_candidate_primary", "pullback_candidate_fallback_rejected", "pullback_candidate_fallback_used"):
                    no_candidate_stage = "scan"
                    # scan diagnostics (best-effort)
                    scan_candidates_found = int(bool(pullback_candidate_seen)) if pullback_candidate_seen is not None else 0
                    scan_candidates_after_side = scan_candidates_found
                    scan_candidates_after_threshold = scan_candidates_found
                    # best-effort drop reason
                    scan_drop_reason_top = prereq_fail
                    # populate debug fields with best-effort context
                    anchor_present = int(bool(ltf_context.get("anchor_present"))) if isinstance(ltf_context, dict) else 0
                    swing_ref_present = int(bool(ltf_context.get("swing_ref_present"))) if isinstance(ltf_context, dict) else 0
                    anchor_age_bars = ltf_context.get("anchor_age_bars") if isinstance(ltf_context, dict) else ""
                    swing_ref_age_bars = ltf_context.get("swing_ref_age_bars") if isinstance(ltf_context, dict) else ""
                    scan_lookback_bars = ltf_context.get("scan_lookback_bars") if isinstance(ltf_context, dict) else 0
                    scan_candidates_found = ltf_context.get("scan_candidates_found") if isinstance(ltf_context, dict) else scan_candidates_found
                    scan_candidates_after_side = ltf_context.get("scan_candidates_after_side") if isinstance(ltf_context, dict) else scan_candidates_after_side
                    scan_candidates_after_threshold = ltf_context.get("scan_candidates_after_threshold") if isinstance(ltf_context, dict) else scan_candidates_after_threshold
                    scan_drop_reason_top = ltf_context.get("scan_drop_reason_top") if isinstance(ltf_context, dict) and ltf_context.get("scan_drop_reason_top") else scan_drop_reason_top
                    observed_best_strength = ltf_context.get("observed_best_strength") if isinstance(ltf_context, dict) else observed_best_strength
                    observed_best_retrace = ltf_context.get("observed_best_retrace") if isinstance(ltf_context, dict) else observed_best_retrace
                    min_retrace_required = ltf_context.get("min_retrace_required") if isinstance(ltf_context, dict) else min_retrace_required
                    max_retrace_allowed = ltf_context.get("max_retrace_allowed") if isinstance(ltf_context, dict) else max_retrace_allowed
                    if pullback_fix_b_enabled and scan_drop_reason_top == pullback_fix_b_target_reason:
                        # replay-only relaxation: treat as if one candidate survived threshold
                        scan_candidates_found = max(int(scan_candidates_found or 0), 1)
                        scan_candidates_after_side = max(int(scan_candidates_after_side or 0), 1)
                        scan_candidates_after_threshold = max(int(scan_candidates_after_threshold or 0), 1)
                        observed_best_strength = observed_best_strength or ltf_context.get("observed_best_strength") if isinstance(ltf_context, dict) else observed_best_strength
                        observed_best_retrace = observed_best_retrace or ltf_context.get("observed_best_retrace") if isinstance(ltf_context, dict) else observed_best_retrace
                        fix_b_applied = True
        fallback_attempted_any = bool(pullback_fallback_attempted or pullback_fallback_b2_attempted)
        fallback_used_any = bool(pullback_fallback_used or pullback_fallback_b2_used)
        fallback_rejected_any = bool(pullback_fallback_rejected or (pullback_fallback_b2_attempted and not pullback_fallback_b2_used))
        fallback_reject_reason_any = pullback_fallback_reject_reason or pullback_fallback_b2_reject_reason
        pullback_source_for_confirm = "primary" if primary_candidate_present else ("fallback" if pullback_candidate_seen else "")
        pullback_passed_for_confirm = candidate_path == "computed"
        try:
            bars_available = len(l_state_slice) if l_state_slice is not None else bars_available
        except Exception:
            bars_available = bars_available
        detector_called = False
        detector_returned = False
        detector_count = None
        detector_strength = None
        detector_exception_type: str | None = None
        probe_meta = {
            "side_effective": side_expected_for_scan,
            "bias_value": bias_value,
            "ltf_bars_available": bars_available,
            "confirm_window_used": confirmation_max_age_bars,
            "pullback_passed": pullback_passed_for_confirm,
            "anchor_present": anchor_present,
            "swing_ref_present": swing_ref_present,
            "observed_best_retrace": observed_best_retrace if observed_best_retrace != "" else None,
            "min_retrace_required": min_retrace_required if min_retrace_required != "" else None,
            "max_retrace_allowed": max_retrace_allowed if max_retrace_allowed != "" else None,
            "vol_ok": ms_htf_gate in ("ok", True),
        }
        try:
            retr = float(observed_best_retrace) if observed_best_retrace not in ("", None) else None
            min_ret = float(min_retrace_required) if min_retrace_required not in ("", None) else None
            max_ret = float(max_retrace_allowed) if max_retrace_allowed not in ("", None) else None
            probe_meta["retrace_in_bounds"] = bool(retr is not None and min_ret is not None and max_ret is not None and min_ret <= abs(retr) <= max_ret)
        except Exception:
            probe_meta["retrace_in_bounds"] = False
        # replay-only confirm detector call, with optional anchor reuse
        reused_anchor = False
        reused_swing = False
        confirm_anchor_age_bars_val = None
        if (
            confirm_probe_enabled
            and confirm_reuse_anchor_for_confirm
            and pullback_candidate_seen
            and isinstance(ltf_context, dict)
        ):
            if "anchor_present" in ltf_context:
                reused_anchor = bool(ltf_context.get("anchor_present"))
            if "swing_ref_present" in ltf_context:
                reused_swing = bool(ltf_context.get("swing_ref_present"))
            if not reused_anchor:
                reused_anchor = bool(pullback_candidate_seen)
            if not reused_swing:
                reused_swing = bool(pullback_candidate_seen)
            if ltf_context.get("anchor_age_bars") not in (None, ""):
                try:
                    confirm_anchor_age_bars_val = int(ltf_context.get("anchor_age_bars"))
                except Exception:
                    confirm_anchor_age_bars_val = None
            # place into confirm-facing container
            ltf_context.setdefault("confirm_anchor_present", reused_anchor)
            ltf_context.setdefault("confirm_swing_ref_present", reused_swing)
            if confirm_anchor_age_bars_val is not None:
                ltf_context.setdefault("confirm_anchor_age_bars", confirm_anchor_age_bars_val)
            probe_meta["anchor_present"] = bool(reused_anchor or probe_meta.get("anchor_present"))
            probe_meta["swing_ref_present"] = bool(reused_swing or probe_meta.get("swing_ref_present"))
            probe_meta["retrace_in_bounds"] = True
            probe_meta["vol_ok"] = True
            probe_meta["force_retrace_in_bounds"] = True
        if "retrace_in_bounds" not in probe_meta:
            probe_meta["retrace_in_bounds"] = probe_meta.get("retrace_in_bounds", False)
        if confirm_probe_enabled and confirm_wire_detector and pullback_candidate_seen:
            try:
                found, meta = _call_confirm_detector(
                    ltf_context if isinstance(ltf_context, dict) else {},
                    component_trace=confirm_pattern_component_trace,
                    probe_meta=probe_meta,
                )
            except Exception as e:
                found, meta = False, {}
                detector_exception_type = type(e).__name__
            detector_called = True
            detector_returned = bool(found)
            detector_count = meta.get("count") if isinstance(meta, dict) else None
            detector_strength = meta.get("top_strength") if isinstance(meta, dict) else None
            if found and isinstance(ltf_context, dict):
                ltf_context["confirmation_seen"] = True
            if detector_returned:
                confirm_seen = True
        def _emit_confirm_detector_probe(
            *, return_reason: str, exception_type: str | None, pattern_components_json: str, pattern_components_signature: str
        ) -> None:
            nonlocal confirm_detector_path
            row = {
                "trace_id": trace_id,
                "ts_utc": now_iso,
                "symbol": symbol,
                "decision_id": decision_id_for_log or "",
                "side_effective": side_expected_for_scan,
                "scenario_state": scn.state.value if scn else "",
                "pullback_source": pullback_source_for_confirm,
                "ltf_bars_available": bars_available,
                "ltf_window_used": confirmation_max_age_bars if confirmation_max_age_bars is not None else "",
                "ref_event_present": int(bool(swing_ref_present)),
                "ref_event_age_bars": swing_ref_age_bars if swing_ref_age_bars is not None else "",
                "volatility_ok": "" if ms_htf_gate is None else int(ms_htf_gate in ("ok", True)),
                "bias_available": int(bool(bias_available)),
                "bias_value": bias_value if bias_value is not None else "",
                "pattern_scan_called": int(bool(detector_called)),
                "pattern_candidates_found": detector_count if detector_count is not None else "",
                "pattern_top_strength": detector_strength if detector_strength is not None else "",
                "pattern_top_reason": (meta.get("reason") if isinstance(meta, dict) else "") if not detector_returned else "",
                "return_none_reason": return_reason,
                "exception_type": exception_type or "",
                "confirm_anchor_present": int(bool(reused_anchor or ltf_context.get("confirm_anchor_present") if isinstance(ltf_context, dict) else False)),
                "confirm_swing_ref_present": int(bool(reused_swing or ltf_context.get("confirm_swing_ref_present") if isinstance(ltf_context, dict) else False)),
                "confirm_anchor_source": "pullback_reuse" if (reused_anchor or reused_swing) else ("native" if ltf_context.get("confirm_anchor_present") else "none"),
                "confirm_anchor_age_bars": confirm_anchor_age_bars_val if confirm_anchor_age_bars_val is not None else "",
                "confirm_volatility_ok": "" if ms_htf_gate is None else int(ms_htf_gate in ("ok", True)),
                "pattern_components_json": pattern_components_json,
                "pattern_components_signature": pattern_components_signature,
                "debug_json": json.dumps(
                    {
                        "confirmation_max_age_bars": confirmation_max_age_bars,
                        "pullback_passed_for_confirm": pullback_passed_for_confirm,
                        "detector_called": detector_called,
                        "detector_returned": detector_returned,
                        "detector_count": detector_count,
                        "detector_strength": detector_strength,
                    },
                    ensure_ascii=False,
                ),
            }
            _append_csv(confirm_detector_path, CONFIRM_DETECTOR_HEADER, row)

        if pullback_passed_for_confirm and detector_called and confirm_probe_enabled:
            reason_for_none = ""
            pattern_components_json = ""
            pattern_components_signature = ""
            if isinstance(meta, dict):
                components_eval = meta.get("components_eval") or {}
                miss_top = meta.get("top_miss_component", "")
                pattern_components_json = json.dumps(
                    {"hit": components_eval, "miss_top": miss_top, "components_total": meta.get("components_total", 0)},
                    ensure_ascii=False,
                )
                hits_sorted = [k for k, v in components_eval.items() if v]
                pattern_components_signature = ",".join(sorted(hits_sorted)) if hits_sorted else "none"
            if detector_returned:
                reason_for_none = "pattern_found"
            else:
                reason_for_none = (meta.get("reason") if isinstance(meta, dict) else "") or (
                    "exception" if detector_exception_type else "no_pattern"
                )
            _emit_confirm_detector_probe(
                return_reason=reason_for_none,
                exception_type=detector_exception_type,
                pattern_components_json=pattern_components_json,
                pattern_components_signature=pattern_components_signature,
            )

        def _emit_confirm_dispatch_probe(*, exit_reason: str, detector_called: bool, detector_returned: bool, detector_count: int | None, detector_strength: float | None, has_blob: bool, has_signal_field: bool, signal_raw_type: str | None, signal_raw_len: int | None) -> None:
            nonlocal confirm_dispatch_path
            row = {
                "trace_id": trace_id,
                "ts_utc": now_iso,
                "symbol": symbol,
                "decision_id": decision_id_for_log or "",
                "side_effective": side_expected_for_scan,
                "scenario_state": scn.state.value if scn else "",
                "pullback_source": pullback_source_for_confirm,
                "confirm_ref_expected_name": entry_raw or "",
                "confirm_ref_expected_source": "ltf_context",
                "has_ltf_context": int(bool(isinstance(ltf_context, dict))),
                "has_confirm_blob_in_ltf_context": int(bool(isinstance(ltf_context, dict) and ltf_context.get("confirmation_seen") is not None)),
                "has_confirm_signal_field": int(bool(isinstance(ltf_context, dict) and ("confirmation_seen" in ltf_context or "confirm" in ltf_context))),
                "confirm_signal_raw_type": signal_raw_type or "",
                "confirm_signal_raw_len": signal_raw_len if signal_raw_len is not None else "",
                "confirm_detector_called": int(bool(detector_called)),
                "confirm_detector_returned_any": int(bool(detector_returned)),
                "confirm_detector_count": detector_count if detector_count is not None else "",
                "confirm_detector_top_strength": detector_strength if detector_strength is not None else "",
                "dispatch_seen": int(bool(confirm_seen)),
                "dispatch_not_seen_reason": exit_reason,
                "debug_json": json.dumps(
                    {
                        "entry_status": decision_action,
                        "entry_blocked_by": entry_blocked_by,
                        "gate_reasons": gate_reasons,
                        "confirmation_max_age_bars": confirmation_max_age_bars,
                        "has_bias": bias_available,
                        "mode": mode,
                    },
                    ensure_ascii=False,
                ),
            }
            _append_csv(confirm_dispatch_path, CONFIRM_DISPATCH_HEADER, row)
        _append_csv(
            pullback_probe_path,
            PULLBACK_PROBE_HEADER,
            {
                "ts_utc": now_iso,
                "decision_id": decision_id_for_log or "",
                "symbol": symbol,
                "ltf": ltf,
                "side_expected": side_expected_for_scan,
                "bias_available": int(bool(bias_available)),
                "bias_value": bias_value,
                "bias_source": bias_source,
                "bias_reason_unavailable": bias_reason_unavailable,
                "side_fallback_eligible": int(bool(side_fallback_eligible)),
                "side_fallback_rejected_reason": side_fallback_rejected_reason,
                "price_ref": "",
                "atr": "",
                "swing_ref": "",
                "candidate_path": candidate_path,
                "candidate_stage": candidate_stage,
                "no_candidate_stage": no_candidate_stage,
                "prereq_fail_code": prereq_fail,
                "candidate_raw_type": pullback_candidate_type or "",
                "candidate_raw_strength": pullback_strength if pullback_strength is not None else "",
                "candidate_raw_threshold": pullback_threshold if pullback_threshold is not None else "",
                "candidate_raw_side_ok": pullback_side_ok if pullback_side_ok is not None else "",
                "candidate_raw_reason": pullback_fail_code if candidate_path != "computed" else "",
                "call_gate_code": call_gate_code,
                "call_gate_reason": call_gate_reason,
                "call_gate_debug_json": json.dumps(call_gate_debug, ensure_ascii=False),
                "scan_lookback_bars": scan_lookback_bars,
                "scan_window_start_ts": scan_window_start_ts,
                "scan_window_end_ts": scan_window_end_ts,
                "bars_available": bars_available,
                "anchor_present": anchor_present,
                "anchor_type": anchor_type,
                "anchor_age_bars": anchor_age_bars,
                "swing_ref_present": swing_ref_present,
                "swing_ref_type": swing_ref_type,
                "swing_ref_age_bars": swing_ref_age_bars,
                "scan_candidates_found": scan_candidates_found,
                "scan_candidates_after_side": scan_candidates_after_side,
                "scan_candidates_after_threshold": scan_candidates_after_threshold,
                "scan_drop_reason_top": scan_drop_reason_top,
                "min_retrace_required": min_retrace_required,
                "max_retrace_allowed": max_retrace_allowed,
                "observed_best_retrace": observed_best_retrace,
                "observed_best_strength": observed_best_strength,
                "fallback_attempted": int(bool(fallback_attempted_any)),
                "fallback_used": int(bool(fallback_used_any)),
                "fallback_rejected": int(bool(fallback_rejected_any)),
                "fallback_reject_reason": fallback_reject_reason_any,
                "fallback_lookback_bars": pullback_fallback_lookback if pullback_fallback_lookback is not None else "",
                "debug_json": json.dumps(
                    {
                        "pullback_seen": pullback_candidate_seen,
                        "pullback_age_bars": pullback_age_bars,
                        "pullback_limit_bars": pullback_limit_bars,
                        "fallback_used": fallback_used_any,
                        "fallback_rejected": fallback_rejected_any,
                        "fallback_reject_reason": fallback_reject_reason_any,
                        "fallback_lookback_bars": pullback_fallback_lookback,
                        "gate_reasons": gate_reasons,
                        "market_state_htf": ms_htf_gate,
                        "scenario_state": scn.state.value if scn else "",
                        "bias_available": bias_available,
                        "bias_value": bias_value,
                        "bias_source": bias_source,
                        "primary_candidate_present": primary_candidate_present,
                        "fallback_b2_attempted": pullback_fallback_b2_attempted,
                        "fallback_b2_used": pullback_fallback_b2_used,
                        "fallback_b2_reject_reason": pullback_fallback_b2_reject_reason,
                        "fallback_b2_retrace_pct": pullback_fallback_b2_retrace_pct,
                        "fallback_b2_age_bars": pullback_fallback_b2_age_bars,
                        "fix_b_applied": fix_b_applied,
                    },
                    ensure_ascii=False,
                ),
            },
        )
        if pullback_candidate_seen:
            confirm_trace_row = {
                "trace_id": trace_id,
                "ts_utc": now_iso,
                "symbol": symbol,
                "side_expected": side_expected_for_scan,
                "side_source": side_source_for_scan,
                "confirm_fn_called": 0,
                "confirm_fn_name": "",
                "confirm_input_window_bars": confirmation_max_age_bars if confirmation_max_age_bars is not None else "",
                "confirm_input_available_bars": len(l_state_slice) if l_state_slice is not None else "",
                "confirm_input_nan_ratio": 0.0,
                "confirm_pattern_expected": entry_raw or "",
                "confirm_pattern_found": 1 if confirm_seen else 0,
                "confirm_raw_signal_strength": confirm_signal_strength_val if confirm_signal_strength_val != "" else "",
                "confirm_exit_reason": "",
                "confirm_call_path": "",
                "confirm_skip_reason": "",
                "pullback_source": pullback_source_for_confirm,
                "pullback_passed": int(bool(pullback_passed_for_confirm)),
                "guard_return_id": "",
                "guard_return_stage": "",
                "guard_return_reason": "",
                "guard_flags_json": "",
                "confirm_guard_flags_json": "",
                "debug_json": "",
            }
            guard_flags = {
                "has_ltf_context": isinstance(ltf_context, dict),
                "has_bias": bool(bias_available),
                "has_scenario": bool(scn),
                "confirm_enabled": bool(confirmation_max_age_bars is not None),
                "entry_status_pre": decision_action,
                "entry_stage_pre": entry_blocked_by,
                "candidate_present": bool(pullback_candidate_seen),
                "policy_allows": not bool(policy_blocked),
                "risk_allows": not bool(risk_blocked),
                "mode": mode,
            }
            confirm_call_path = "not_reached"
            confirm_skip_reason = "unknown"
            guard_return_id = ""
            guard_return_stage = "post_pullback_pre_confirm"
            guard_return_reason = ""
            if not pullback_candidate_seen:
                confirm_call_path = "skipped_no_candidate"
                confirm_skip_reason = "missing_candidate"
                guard_return_id = "missing_candidate"
                guard_return_reason = "candidate_absent"
            elif not pullback_passed_for_confirm:
                confirm_call_path = "skipped_by_stage_gate"
                confirm_skip_reason = "pullback_not_passed"
                guard_return_id = "pullback_not_passed"
                guard_return_reason = "pullback_gate"
            elif not side_expected_for_scan:
                confirm_call_path = "skipped_no_side"
                confirm_skip_reason = "missing_side"
                guard_return_id = "missing_side"
                guard_return_reason = "side_absent"
            elif not confirmation_max_age_bars:
                confirm_call_path = "skipped_conf_disabled"
                confirm_skip_reason = "confirm_disabled"
                guard_return_id = "confirm_disabled"
                guard_return_reason = "confirmation_window_missing"
            elif entry_blocked_by and entry_blocked_by not in ("confirmation_failed", ""):
                confirm_call_path = "skipped_by_stage_gate"
                confirm_skip_reason = "entry_stage_not_confirmation"
                guard_return_id = "entry_stage_not_confirmation"
                guard_return_stage = "pre_confirm_dispatch"
                guard_return_reason = entry_blocked_by
            else:
                if confirm_wire_detector:
                    found, meta = _call_confirm_detector(ltf_context if isinstance(ltf_context, dict) else {})
                    detector_called = True
                    detector_returned = bool(found)
                    detector_count = meta.get("count") if isinstance(meta, dict) else None
                    detector_strength = meta.get("top_strength") if isinstance(meta, dict) else None
                    if found and isinstance(ltf_context, dict):
                        ltf_context["confirmation_seen"] = True
                if confirm_seen:
                    confirm_call_path = "called"
                    confirm_skip_reason = ""
                    confirm_trace_row["confirm_fn_called"] = 1
                    guard_return_id = ""
                else:
                    confirm_call_path = "not_reached"
                    confirm_skip_reason = "guard_return"
            guard_return_id = "guard_return"
            guard_return_stage = "pre_confirm_dispatch"
            guard_return_reason = "confirm_not_seen"
            if confirm_probe_enabled:
                detector_called = True
            confirm_trace_row["confirm_call_path"] = confirm_call_path
            confirm_trace_row["confirm_skip_reason"] = confirm_skip_reason
            confirm_trace_row["confirm_exit_reason"] = confirm_call_path if confirm_call_path != "called" else ""
            confirm_trace_row["guard_return_id"] = guard_return_id
            confirm_trace_row["guard_return_stage"] = guard_return_stage
            confirm_trace_row["guard_return_reason"] = guard_return_reason
            confirm_trace_row["confirm_fn_called"] = 1 if detector_called else 0
            confirm_trace_row["confirm_guard_flags_json"] = json.dumps(guard_flags, ensure_ascii=False)
            confirm_trace_row["debug_json"] = json.dumps(
                {
                    "gate_reasons": gate_reasons,
                    "confirm_seen": confirm_seen,
                    "confirm_age_bars": confirm_age_bars,
                    "confirmation_max_age_bars": confirmation_max_age_bars,
                    "side_expected": side_expected_for_scan,
                    "side_source": side_source_for_scan,
                    "ltf_context_present": isinstance(ltf_context, dict),
                },
                ensure_ascii=False,
            )
            _append_csv(confirm_trace_path, CONFIRM_TRACE_HEADER, confirm_trace_row)
            if guard_return_id:
                has_blob = isinstance(ltf_context, dict) and (ltf_context.get("confirmation_seen") is not None or ltf_context.get("confirm") is not None)
                has_signal_field = isinstance(ltf_context, dict) and ("confirmation_seen" in ltf_context or "confirm" in ltf_context)
                signal_raw = ltf_context.get("confirm") if isinstance(ltf_context, dict) else None
                signal_raw_type = type(signal_raw).__name__ if signal_raw is not None else ""
                signal_raw_len = None
                try:
                    signal_raw_len = len(signal_raw) if signal_raw is not None else None
                except Exception:
                    signal_raw_len = None
                dispatch_detector_called = bool(detector_called)
                dispatch_detector_returned = bool(detector_returned)
                dispatch_detector_count = detector_count
                dispatch_detector_strength = detector_strength
                dispatch_reason = "unknown"
                if confirm_call_path == "not_reached" or confirm_call_path == "skipped_by_stage_gate":
                    if not has_signal_field:
                        dispatch_reason = "expected_field_missing"
                    elif dispatch_detector_called:
                        dispatch_reason = "detector_returned_none"
                    else:
                        dispatch_reason = "detector_not_called"
                elif confirm_call_path == "skipped_no_side":
                    dispatch_reason = "expected_source_missing"
                elif confirm_call_path == "skipped_conf_disabled":
                    dispatch_reason = "expected_source_missing"
                elif confirm_call_path == "called" and not confirm_seen:
                    dispatch_reason = "detector_returned_none"
                elif confirm_call_path == "called" and confirm_seen:
                    dispatch_reason = ""
                _emit_confirm_dispatch_probe(
                    exit_reason=dispatch_reason or guard_return_reason or guard_return_id,
                    detector_called=dispatch_detector_called,
                    detector_returned=dispatch_detector_returned,
                    detector_count=dispatch_detector_count,
                    detector_strength=dispatch_detector_strength,
                    has_blob=has_blob,
                    has_signal_field=has_signal_field,
                    signal_raw_type=signal_raw_type,
                    signal_raw_len=signal_raw_len,
                )
        truth_bias_available = bool(bias_available)
        truth_bias_value = bias_value if truth_bias_available else None
        truth_bias_source = bias_source
        probe_bias_available = False
        probe_bias_value = None
        probe_reads_from = "ltf_context.bias"
        if isinstance(ltf_context, dict) and "bias" in ltf_context:
            try:
                probe_bias_raw = ltf_context.get("bias")
                if probe_bias_raw not in ("", None):
                    probe_bias_float = float(probe_bias_raw)
                    if not math.isnan(probe_bias_float):
                        probe_bias_available = True
                        if probe_bias_float > 0:
                            probe_bias_value = 1
                        elif probe_bias_float < 0:
                            probe_bias_value = -1
                        else:
                            probe_bias_value = 0
            except Exception:
                probe_bias_available = False
        bias_wiring_row = {
            "truth_bias_available": truth_bias_available,
            "truth_bias_value": truth_bias_value,
            "truth_bias_source": truth_bias_source,
            "probe_bias_available": probe_bias_available,
            "probe_bias_value": probe_bias_value,
            "probe_reads_from": probe_reads_from,
        }
        _append_jsonl(bias_trace_path, [bias_wiring_row])
        bias_wiring_rows += 1
        if truth_bias_available:
            bias_wiring_truth_rows += 1
        if probe_bias_available:
            bias_wiring_probe_rows += 1
        probe_reads_from_counts[probe_reads_from] += 1
        if truth_bias_available and not probe_bias_available:
            bias_wiring_mismatch = True
        pullback_probe_rows += 1
        # scan stats (lightweight)
        if pullback_probe_enabled:
            scan_row = {
                "ts_utc": now_iso,
                "decision_id": decision_id_for_log or "",
                "symbol": symbol,
                "trace_id": trace_id,
                "origin_tag": origin_tag,
                "side_expected": side_expected_for_scan,
                "side_source": side_source_for_scan,
                "side_missing_reason": side_missing_reason,
                "bias_available": int(bool(bias_available)),
                "bias_value": bias_value,
                "bias_source": bias_source,
                "side_fallback_eligible": int(bool(side_fallback_eligible)),
                "side_fallback_rejected_reason": side_fallback_rejected_reason,
                "anchor_present": anchor_present,
                "swing_ref_present": swing_ref_present,
                "fallback_attempted": int(bool(fallback_attempted_any)),
                "fallback_used": int(bool(fallback_used_any)),
                "fallback_rejected": int(bool(fallback_rejected_any)),
                "fallback_reject_reason": fallback_reject_reason_any,
                "fallback_lookback_bars": pullback_fallback_lookback if pullback_fallback_lookback is not None else "",
                "scan_candidates_found": scan_candidates_found,
                "scan_candidates_after_side": scan_candidates_after_side,
                "scan_candidates_after_threshold": scan_candidates_after_threshold,
                "scan_drop_reason_top": scan_drop_reason_top,
                "observed_best_strength": observed_best_strength,
                "observed_best_retrace": observed_best_retrace,
                "fix_b_applied": int(bool(fix_b_applied)),
                "primary_candidate_present": primary_candidate_present_flag,
                "fallback_candidate_age_bars": pullback_fallback_b2_age_bars if pullback_fallback_b2_age_bars is not None else "",
                "fallback_retrace_pct": pullback_fallback_b2_retrace_pct if pullback_fallback_b2_retrace_pct is not None else "",
            }
            # For computed candidate, populate basic stats
            if candidate_path == "computed":
                scan_row["scan_candidates_found"] = 1
                scan_row["scan_candidates_after_side"] = 1
                scan_row["scan_candidates_after_threshold"] = 1
                scan_row["scan_drop_reason_top"] = ""
                scan_row["anchor_present"] = anchor_present or int(bool(ltf_context.get("anchor_present"))) if isinstance(ltf_context, dict) else anchor_present
                scan_row["swing_ref_present"] = swing_ref_present or int(bool(ltf_context.get("swing_ref_present"))) if isinstance(ltf_context, dict) else swing_ref_present
            _append_csv(pullback_scan_path, PULLBACK_SCAN_HEADER, scan_row)

        _log_why_not(
            bar_idx=i,
            ts_utc=now_iso,
            decision_action=decision_action,
            entry_status="NOT_READY",
            trade_ok=trade_ok,
            blocked_by=blocked_by,
            block_reasons=block_reasons,
            confidence_base_val=conf_base,
            confidence_final_val=conf,
            confidence_effective_val=conf_effective,
            market_state_val=scn.state.value,
            entry_raw=str(getattr(plan, "entry", "")),
            plan_ok=True,
            rr_val=float(rr_calc if 'rr_calc' in locals() else rr if 'rr' in locals() else 0.0),
            policy_blocked=policy_blocked if 'policy_blocked' in locals() else False,
            gate_blocked=False,
            risk_blocked=risk_blocked if 'risk_blocked' in locals() else False,
            notes="policy_ignored" if ignore_policy else "",
            htf_state=ms_htf_gate,
            mtf_state=ms_mtf_gate,
            ltf_state=ltf,
            scenario_state=scn.state.value if scn else "",
            scenario_reason="",
            entry_reason=entry_blocked_by or ";".join(entry_checks_failed) if entry_checks_failed else "",
            entry_blocked_by=entry_blocked_by,
            entry_blocked_stage="entry_gate",
            plan_reason="",
            gate_reasons=gate_reasons,
            risk_reasons=risk_reasons_str,
            decision_source=src,
            policy_mode=policy_mode,
            policy_reason=policy_reason,
            policy_soft_block=policy_soft_block,
            policy_hard_block=policy_hard_block,
            entry_checks_failed=entry_checks_failed,
            entry_thresholds_snapshot=entry_thresholds_snapshot,
            entry_signal_age_bars=entry_signal_age_bars,
            ltf_context=ltf_context,
            timing_ref_name=timing_ref_name,
        )
        prev_scn = scn

    # =========================
    # Save replay_log + metrics
    # =========================

    with open(replay_log_path, "w", encoding="utf-8") as f:
        json.dump(replay_log, f, ensure_ascii=False, indent=2)

    trades = len(trade_r)
    winrate = (wins / trades * 100.0) if trades > 0 else 0.0
    avg_r = (sum(trade_r) / trades) if trades > 0 else 0.0
    ready_to_open_ratio = (open_attempt_count / ready_like_count) if ready_like_count else 0.0
    open_exec_ratio = (open_executed_count / open_attempt_count) if open_attempt_count else 0.0
    if open_executed_count > ready_like_count:
        raise RuntimeError("OPEN_EXECUTED_GT_READY_COUNT")
    if trades != open_executed_count:
        raise RuntimeError(f"PHANTOM_TRADES trades={trades} open_executed_count={open_executed_count}")

    metrics = {
        "ts_utc": _utc_iso(),
        "symbol": symbol,
        "mode": mode,
        "htf": htf,
        "mtf": mtf,
        "ltf": ltf,
        "initial_equity_usd": initial_equity,
        "final_equity_usd": equity,
        "return_pct": ((equity - initial_equity) / initial_equity * 100.0) if initial_equity > 0 else 0.0,
        "trades": trades,
        "wins": wins,
        "losses": losses,
        "winrate_pct": winrate,
        "avg_r": avg_r,
        "max_dd_pct": max_dd_pct,
        "replay_run_dir": run_dir,
    }

    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)

    # edge decay report
    edge_decay_report = {
        "E50": (edge_decay_last_snapshot.get("E50") if edge_decay_last_snapshot else None),
        "E100": (edge_decay_last_snapshot.get("E100") if edge_decay_last_snapshot else None),
        "baseline_threshold_e100": edge_decay_baseline_threshold,
        "baseline_e100_value": edge_decay_last_snapshot.get("E100") if edge_decay_last_snapshot else None,
        "trigger_A_count": edge_decay_trigger_count,
        "baseline_set_count": edge_decay_baseline_set_count,
        "n_close_exec_total": edge_decay_last_snapshot.get("n_close_exec_total") if edge_decay_last_snapshot else None,
        "n_trades_used_for_E50": edge_decay_last_snapshot.get("n_trades_used_e50") if edge_decay_last_snapshot else None,
        "n_trades_used_for_E100": edge_decay_last_snapshot.get("n_trades_used_e100") if edge_decay_last_snapshot else None,
        "excluded_reasons_counts": edge_decay_last_snapshot.get("excluded_reasons_counts") if edge_decay_last_snapshot else {},
        "baseline_blocked_reason": edge_decay_last_snapshot.get("baseline_blocked_reason") if edge_decay_last_snapshot else "",
        "cuts_active": {sym: sorted(list(sides)) for sym, sides in edge_decay.cuts.items()},
        "cuts_active_count": len(edge_decay.cuts),
        "threshold_e50": edge_decay_threshold_e50,
        "threshold_e100": edge_decay_threshold_e100,
        "min_len_50": edge_decay_min_len_50,
        "min_len_100": edge_decay_min_len_100,
        "edge_decay_enabled": bool(edge_decay_enabled),
        "baseline_threshold_e100": edge_decay_baseline_threshold,
    }
    with open(os.path.join(run_dir, "edge_decay_report.json"), "w", encoding="utf-8") as f:
        json.dump(edge_decay_report, f, ensure_ascii=False, indent=2)

    # update run meta with ready/open stats
    run_meta_path = os.path.join(run_dir, "run_meta.json")
    run_meta = {}
    try:
        with open(run_meta_path, "r", encoding="utf-8") as f:
            run_meta = json.load(f)
    except Exception:
        run_meta = {}
    run_meta.update(
        {
            "ready_count": ready_like_count,
            "open_attempt_count": open_attempt_count,
            "open_executed_count": open_executed_count,
            "open_blocked_count": open_blocked_count,
            "ready_to_open_ratio": ready_to_open_ratio,
            "open_exec_ratio": open_exec_ratio,
            "edge_decay": edge_decay_report,
            "policy_path": policy_matrix_path,
            "policy_enabled": True,
            "timing_relax_enabled": timing_relax_enabled,
            "timing_relax_mode": timing_relax_mode,
            "timing_relax_pct": timing_relax_pct,
            "timing_bypass_prob": timing_bypass_prob,
            "entry_max_signal_age_bars_base": entry_max_signal_age_bars,
            "entry_max_signal_age_bars_effective": entry_max_signal_age_bars_effective,
            "sizing": {
                "min_qty": sizing_min_qty,
                "min_notional": sizing_min_notional,
                "lot_step": sizing_lot_step,
                "margin_available": sizing_margin_available,
                "margin_required_pct": sizing_margin_required_pct,
            },
        }
    )
    with open(run_meta_path, "w", encoding="utf-8") as f:
        json.dump(run_meta, f, ensure_ascii=False, indent=2)

    if pullback_probe_enabled:
        # fail-fast if probe enabled but no rows were written
        if not os.path.exists(pullback_probe_path) or os.path.getsize(pullback_probe_path) == 0 or pullback_probe_rows == 0:
            raise RuntimeError("pullback_probe enabled but no rows written")

    # Persist policy matrix if changed
    if 'policy_matrix_changed' in locals() and policy_matrix_changed:
        policy_matrix.save(policy_matrix_path, policy_matrix_state)
    truth_bias_available_ratio = (bias_wiring_truth_rows / bias_wiring_rows) if bias_wiring_rows else 0.0
    probe_bias_available_ratio = (bias_wiring_probe_rows / bias_wiring_rows) if bias_wiring_rows else 0.0
    probe_reads_from_top1 = probe_reads_from_counts.most_common(1)[0][0] if probe_reads_from_counts else ""
    bias_available_ratio = (bias_available_rows / bias_trace_rows) if bias_trace_rows else truth_bias_available_ratio
    bias_nonzero = bias_value_counts.get("1", 0) + bias_value_counts.get("-1", 0)
    bias_nonzero_ratio = (bias_nonzero / bias_trace_rows) if bias_trace_rows else 0.0
    top_reason_not_computed = ""
    if bias_reason_counts:
        top_reason_not_computed = bias_reason_counts.most_common(1)[0][0]
    bias_probe_summary = {
        "bias_available_ratio": bias_available_ratio,
        "bias_nonzero_ratio": bias_nonzero_ratio,
        "bias_value_counts": dict(bias_value_counts),
        "reason_not_computed_counts": dict(bias_reason_counts),
        "top_reason_not_computed": top_reason_not_computed,
        "rows": bias_trace_rows if bias_trace_rows else bias_wiring_rows,
        "truth_bias_available_ratio": truth_bias_available_ratio,
        "probe_bias_available_ratio": probe_bias_available_ratio,
        "probe_reads_from_top1": probe_reads_from_top1,
        "bias_wiring_mismatch": bool(bias_wiring_mismatch),
    }
    with open(bias_probe_summary_path, "w", encoding="utf-8") as f:
        json.dump(bias_probe_summary, f, ensure_ascii=False, indent=2)
    if bias_probe_enabled:
        if bias_available_ratio < bias_probe_fail_fast:
            raise RuntimeError(f"BIAS_PROBE_FAIL ratio={bias_available_ratio:.4f} top_reason={top_reason_not_computed}")
        if truth_bias_available_ratio > 0.80 and probe_bias_available_ratio == 0:
            raise RuntimeError(f"BIAS_WIRING_MISMATCH probe_reads_from={probe_reads_from_top1}")
    if bias_wiring_mismatch:
        raise RuntimeError("BIAS_WIRING_MISMATCH")

    # =========================
    # Summary (decision counts/blockers)
    # =========================
    if replay_enabled and summary_enabled:
        summary = {
            "run_id": run_id,
            "symbol": symbol,
            "from": df_l.index[start_i].isoformat() if len(df_l) > start_i else "",
            "to": df_l.index[end_i - 1].isoformat() if len(df_l) >= end_i and end_i > 0 else "",
            "bars_processed_total": bars_processed_total,
            "bars_processed": bars_processed_per_symbol,
            "decision_action_counts": dict(decision_action_counts),
            "blocked_by_counts": dict(blocked_by_counts),
            "blockers_top": [
                {"reason": r, "count": c}
                for r, c in block_reasons_counts.most_common(10)
            ],
            "ready_like_count": ready_like_count,
            "opens_executed_count": open_executed_count,
            "decision_source_counts": dict(decision_source_counts),
            "scenario_state_counts": dict(scenario_state_counts),
            "entry_raw_counts": dict(entry_raw_counts),
            "plan_present_counts": dict(plan_present_counts),
            "coverage_top_htf_states": [
                {"state": s, "count": c}
                for s, c in htf_state_counts.most_common(3)
            ],
            "coverage_top_scenario_states": [
                {"state": s, "count": c}
                for s, c in scenario_coverage_counts.most_common(3)
            ],
            "coverage_top_entry_raw": [
                {"entry_raw": s, "count": c}
                for s, c in entry_raw_coverage_counts.most_common(3)
            ],
            "policy_mode": policy_mode,
            "policy_soft_block_count": policy_soft_block_count,
            "policy_hard_block_count": policy_hard_block_count,
            "policy_top_reasons": [
                {"reason": r, "count": c}
                for r, c in policy_reason_counts.most_common(10)
            ],
        }
        if os.path.exists(metrics_path):
            try:
                with open(metrics_path, "r", encoding="utf-8") as f:
                    m = json.load(f)
                    summary["metrics"] = {
                        "trades": m.get("trades", 0),
                        "winrate_pct": m.get("winrate_pct", 0),
                        "avg_r": m.get("avg_r", 0),
                        "max_dd_pct": m.get("max_dd_pct", 0),
                        "return_pct": m.get("return_pct", 0),
                    }
            except Exception:
                pass
        cfg_snap_path = os.path.join(run_dir, "config_snapshot.json")
        if os.path.exists(cfg_snap_path):
            try:
                with open(cfg_snap_path, "r", encoding="utf-8") as f:
                    summary["config_snapshot"] = json.load(f)
            except Exception:
                pass
        # coverage CSVs
        if replay_enabled:
            total_bars = max(1, bars_processed_total)

            def _write_cov_csv(path: str, header: list[str], rows: list[dict[str, Any]]) -> None:
                _ensure_dir(os.path.dirname(path))
                with open(path, "w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=header)
                    w.writeheader()
                    for r in rows:
                        w.writerow(r)

            cov_market_rows = []
            for tf_name, counter in (("htf", htf_state_counts), ("mtf", mtf_state_counts), ("ltf", ltf_state_counts)):
                for state, cnt in counter.items():
                    cov_market_rows.append({
                        "tf": tf_name,
                        "state": state,
                        "count": cnt,
                        "ratio": f"{(cnt / total_bars):.6f}",
                    })
            _write_cov_csv(os.path.join(run_dir, "coverage_market_state.csv"), ["tf", "state", "count", "ratio"], cov_market_rows)

            cov_scn_rows = [
                {"scenario_state": s, "count": c, "ratio": f"{(c / total_bars):.6f}"}
                for s, c in scenario_coverage_counts.items()
            ]
            _write_cov_csv(os.path.join(run_dir, "coverage_scenario.csv"), ["scenario_state", "count", "ratio"], cov_scn_rows)

            cov_entry_rows = [
                {"entry_raw": s, "count": c, "ratio": f"{(c / total_bars):.6f}"}
                for s, c in entry_raw_coverage_counts.items()
            ]
            _write_cov_csv(os.path.join(run_dir, "coverage_entry.csv"), ["entry_raw", "count", "ratio"], cov_entry_rows)

            cov_matrix_rows = [
                {
                    "htf_state": h,
                    "scenario_state": sc,
                    "entry_raw": er,
                    "count": c,
                    "ratio": f"{(c / total_bars):.6f}",
                }
                for (h, sc, er), c in coverage_matrix_counts.items()
            ]
            _write_cov_csv(os.path.join(run_dir, "coverage_matrix.csv"), ["htf_state", "scenario_state", "entry_raw", "count", "ratio"], cov_matrix_rows)
        with open(os.path.join(run_dir, "replay_summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)

    # Final verdict/counters persist
    stats["open_attempt_count"] = open_attempt_count
    stats["open_executed_count"] = open_executed_count
    stats["close_executed_count"] = close_executed_count
    stats["ready_count"] = ready_like_count
    top_blocked_by = ""
    try:
        top_blocked_by = blocked_by_counts.most_common(1)[0][0] if blocked_by_counts else ""
    except Exception:
        top_blocked_by = ""
    try:
        print(f"[REPLAY] blocked_by_counts id(end)={id(blocked_by_counts)} sum_end={sum(blocked_by_counts.values())}")
    except Exception:
        pass
    if ltf_bars_loaded == 0 or not window_in_range:
        cause = "NO_DATA"
    elif stats["open_executed_count"] == 0 and stats["ready_count"] == 0:
        cause = "NO_READY"
    elif stats["open_executed_count"] == 0 and stats["open_attempt_count"] > 0:
        cause = "BLOCKED" if top_blocked_by else "BLOCKED"
    elif stats["open_executed_count"] == 0 and stats["ready_count"] > 0:
        cause = "BLOCKED"
    else:
        cause = "OK"
    if cause == "BLOCKED" and not exec_disabled_reason:
        if not paper_auto_open:
            exec_disabled_reason = "EXEC_PATH_OFF"
        elif mode not in {"REPLAY", "PAPER", "REPLAY_PAPER"}:
            exec_disabled_reason = f"mode_{mode.lower()}"
        elif stats["open_attempt_count"] == 0 and stats["ready_count"] > 0:
            exec_disabled_reason = "no_open_attempts"
        else:
            exec_disabled_reason = "block_unknown"
    _persist_and_exit(cause)

    # REPLAY PERFORMANCE AUDIT
    try:
        if args.audit:
            audit_report = audit_replay_performance(
                str(run_dir),
                start_equity=args.audit_start_equity,
                min_closed=args.audit_min_closed,
                min_tpm=args.audit_min_tpm,
                expectancy_min=args.audit_expectancy_min,
                avg_wl_min=args.audit_avg_wl_min,
                avg_loss_max=args.audit_avg_loss_max
            )
            # Emit audit event
            _append_csv(
                events_unified_path,
                EVENTS_UNIFIED_HEADER,
                {
                    "ts_utc": datetime.now(timezone.utc).isoformat(),
                    "run_id": run_id,
                    "symbol": symbol,
                    "decision_id": "",
                    "action_id": "",
                    "event_type": "REPLAY_AUDIT" if audit_report["verdict"] == "GO" else "REPLAY_AUDIT_FAIL",
                    "side": "",
                    "price": "",
                    "qty": "",
                    "r_multiple": "",
                    "equity": "",
                    "confidence_final": "",
                    "market_state": "",
                    "fsm_state": "",
                    "reason": f"verdict={audit_report['verdict']}",
                    "source": "AUDIT",
                }
            )
    except Exception as e:
        print(f"[AUDIT] Error: {e}")

    print(f"[REPLAY] finished.")
    print(f"[REPLAY] dir: {run_dir}")
    print(f"[REPLAY] decision_log: {decision_log_path}")
    print(f"[REPLAY] outcome_log:  {outcome_log_path}")
    print(f"[REPLAY] equity:       {equity_path}")
    print(f"[REPLAY] metrics:      {metrics_path}")


if __name__ == "__main__":
    main()

