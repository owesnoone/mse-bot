from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List


EXPECTED_EXTRAS = [
    # legacy extras; new schema names may already be in header
    "policy_soft_block",
    "policy_hard_block",
    "policy_mode_extra",
    "policy_reason",
    "htf_state",
    "mtf_state",
    "ltf_state",
    "scenario_state_extra",
    "scenario_reason",
    "entry_reason",
    "plan_present_extra",
    "plan_rr_extra",
    "plan_reason_extra",
    "gate_ok",
    "decision_source_extra",
]


def _read_csv(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        rows_raw = list(csv.reader(f))
    if not rows_raw:
        return []
    base_header, *data = rows_raw
    extras_len = 0
    for r in data:
        extras_len = max(extras_len, len(r) - len(base_header))
    extras = EXPECTED_EXTRAS[:extras_len] if extras_len else []
    header = base_header + extras
    out: List[Dict[str, Any]] = []
    for r in data:
        row = r[: len(header)]
        if len(row) < len(header):
            row += [""] * (len(header) - len(row))
        out.append(dict(zip(header, row)))
    return out


def _norm(val: str | None) -> str:
    return (val or "").strip()


def _scenario_state(row: Dict[str, Any]) -> str:
    return (
        _norm(row.get("scenario_state"))
        or _norm(row.get("scenario_state_extra"))
        or _norm(row.get("state"))
        or ""
    ).upper()


def _entry_state(row: Dict[str, Any]) -> str:
    return (_norm(row.get("entry_raw")) or "").upper()


def _entry_reason_bucket(row: Dict[str, Any]) -> str:
    blocked_by = _norm(row.get("entry_blocked_by")).lower()
    if blocked_by:
        if "risk" in blocked_by:
            return "risk_gate"
        if "vol" in blocked_by or "atr" in blocked_by:
            return "volatility_filter"
        if "timing" in blocked_by or "window" in blocked_by or "age" in blocked_by:
            return "timing_window_missed"
        if "confirm" in blocked_by:
            return "confirmation_failed"
        if "pullback" in blocked_by or "retouch" in blocked_by:
            return "ltf_pullback_missing"
        if blocked_by not in ("none", ""):
            return blocked_by
    direct_reason = _norm(row.get("entry_reason")).lower()
    if direct_reason:
        # entry_not_ready/scenario_none не являются финальными bucket — считаем их таймингом по умолчанию
        if "entry_not_ready" in direct_reason or "scenario_none" in direct_reason:
            return "timing_window_missed"
        if "ltf_pullback_missing" in direct_reason or "pullback" in direct_reason:
            return "ltf_pullback_missing"
        if "confirmation_failed" in direct_reason or "confirm" in direct_reason:
            return "confirmation_failed"
        if "timing_window_missed" in direct_reason or "timing" in direct_reason or "window" in direct_reason:
            return "timing_window_missed"
        if "volatility_filter" in direct_reason or "vol" in direct_reason or "atr" in direct_reason:
            return "volatility_filter"
        if "risk_gate" in direct_reason or "risk" in direct_reason:
            return "risk_gate"
    # direct signals from checks
    try:
        checks = row.get("entry_checks_failed")
        if isinstance(checks, str):
            import json

            checks_list = json.loads(checks) if checks.strip() else []
        elif isinstance(checks, list):
            checks_list = checks
        else:
            checks_list = []
    except Exception:
        checks_list = []
    if checks_list:
        chk_all = " ".join(str(x).lower() for x in checks_list)
        # приоритет: risk > vol > timing > confirm > pullback
        if "risk_gate" in chk_all or "risk" in chk_all:
            return "risk_gate"
        if "volatility_filter" in chk_all or "vol" in chk_all or "atr" in chk_all:
            return "volatility_filter"
        if "timing_window_missed" in chk_all or "timing" in chk_all or "age" in chk_all or "window" in chk_all:
            return "timing_window_missed"
        if "confirmation_failed" in chk_all or "confirm" in chk_all or "validation" in chk_all:
            return "confirmation_failed"
        if "ltf_pullback_missing" in chk_all or "retouch" in chk_all or "pullback" in chk_all:
            return "ltf_pullback_missing"

    txt = " ".join(
        [
            _norm(row.get("entry_reason")).lower(),
            _norm(row.get("gate_reasons")).lower(),
            _norm(row.get("risk_reasons")).lower(),
            _norm(row.get("notes")).lower(),
        ]
    )
    if "pullback" in txt or "retouch" in txt:
        return "ltf_pullback_missing"
    if "confirm" in txt or "confirmation" in txt:
        return "confirmation_failed"
    if "timing" in txt or "window" in txt or "late" in txt:
        return "timing_window_missed"
    if "vol" in txt or "atr" in txt:
        return "volatility_filter"
    if "risk" in txt:
        return "risk_gate"
    return "other_unknown"


def _iter_runs(pack_path: Path) -> Iterable[Path]:
    for p in pack_path.iterdir():
        if not p.is_dir():
            continue
        if p.name.startswith("focused_full") or p.name == "inspect" or p.name.endswith("_entry"):
            continue
        if (p / "decision_log.csv").exists() or (p / "why_not_v2.csv").exists() or (p / "why_not.csv").exists():
            yield p


def inspect(pack_path: Path, out_dir: Path, max_examples: int) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    breakdown_rows: List[Dict[str, Any]] = []
    matrix_rows: List[Dict[str, Any]] = []
    example_rows: List[Dict[str, Any]] = []
    confirm_missing_examples: List[Dict[str, Any]] = []
    overall_reasons = Counter()
    by_run_ratio: List[Dict[str, Any]] = []
    schema_missing_fields = False
    missing_fields: List[str] = []
    timing_ref_names = Counter()
    timing_ref_ages: List[int] = []
    timing_ref_limits: List[int] = []
    pullback_seen_vals: List[int] = []
    pullback_ages: List[int] = []
    pullback_limits: List[int] = []
    pullback_probe_path_counts = Counter()
    pullback_probe_fail_counts = Counter()
    pullback_call_gate_counts = Counter()
    pullback_no_candidate_stage_counts = Counter()
    pullback_scan_drop_counts = Counter()
    pullback_side_present_hits = 0
    pullback_side_present_total = 0
    pullback_fallback_attempted_hits = 0
    pullback_fallback_attempted_total = 0
    pullback_fallback_used_hits = 0
    pullback_anchor_present_hits = 0
    pullback_anchor_present_total = 0
    pullback_swing_present_hits = 0
    pullback_swing_present_total = 0
    pullback_bias_available_hits = 0
    pullback_bias_nonzero_hits = 0
    pullback_bias_total = 0
    pullback_bias_source_counts = Counter()
    pullback_bias_unavail_reasons = Counter()
    pullback_side_fallback_eligible_hits = 0
    pullback_side_fallback_eligible_total = 0
    pullback_side_fallback_rejected_reasons = Counter()
    pullback_scan_rows = 0
    pullback_scan_candidates_found = 0
    pullback_scan_candidates_after_threshold = 0
    pullback_scan_drop_counts_found = Counter()
    pullback_scan_drop_counts_anchor = Counter()
    pullback_scan_drop_examples: dict[str, list[str]] = {}
    pullback_fix_b_applied_count = 0
    pullback_primary_candidate_hits = 0
    pullback_primary_candidate_total = 0
    pullback_fallback_b2_used_hits = 0
    pullback_fallback_b2_rejected_hits = 0
    pullback_fallback_b2_reject_reasons = Counter()
    pullback_not_called_scenario_states = Counter()
    pullback_side_missing_reason_counts = Counter()
    pullback_candidate_seen_vals: List[int] = []
    pullback_fail_codes = Counter()
    pullback_fail_examples: List[Dict[str, Any]] = []
    pb_probe_examples: List[Dict[str, Any]] = []
    pb_probe_run_ids: List[str] = []
    blocked_by_hits = 0
    blocked_by_total = 0
    confirm_fail_codes = Counter()
    confirm_missing_reasons = Counter()
    confirm_block_hits = 0
    confirm_block_total = 0
    confirm_signal_found_hits = 0
    confirm_signal_found_total = 0
    confirm_signal_too_old_hits = 0
    confirm_conflict_side_hits = 0
    confirm_trace_called_hits = 0
    confirm_trace_total = 0
    confirm_exit_reasons = Counter()
    confirm_pattern_found_hits = 0
    confirm_side_mismatch_hits = 0
    confirm_no_data_hits = 0
    confirm_exit_examples: dict[str, list[str]] = {}
    pullback_passed_not_called = 0
    pullback_passed_total = 0
    guard_return_counts = Counter()
    guard_stage_counts = Counter()
    guard_reason_counts = Counter()
    guard_examples: dict[str, list[str]] = {}
    dispatch_not_seen_counts = Counter()
    dispatch_detector_called = 0
    dispatch_detector_returned = 0
    dispatch_expected_missing = 0
    confirm_detector_rows_total = 0
    confirm_return_none_counts = Counter()
    confirm_return_examples: dict[str, list[str]] = {}
    pattern_component_rows = 0
    component_miss_counts = Counter()
    component_hit_counts = Counter()
    component_signature_counts = Counter()
    rows_pc_for_verdict: List[Dict[str, Any]] = []
    anchor_present_hits = 0
    anchor_present_total = 0
    swing_present_hits = 0
    anchor_source_counts = Counter()
    ready_total = 0
    open_attempt_total = 0
    open_executed_total = 0
    open_blocked_total = 0
    ready_examples: list[str] = []
    open_exec_ratio_total = 0.0
    phantom_trades = 0
    dispatch_total = 0
    dispatch_examples: dict[str, list[str]] = {}
    bias_summary_rows_total = 0.0
    bias_summary_truth_hits = 0.0
    bias_summary_probe_hits = 0.0
    bias_summary_nonzero_hits = 0.0
    bias_summary_nonzero_seen = False
    top_bias_unavail_override: str | None = None
    bias_ratios_source = "legacy_calc"
    bias_available_ratio_override: float | None = None
    bias_nonzero_ratio_override: float | None = None
    probe_bias_available_ratio_override: float | None = None

    for run_dir in _iter_runs(pack_path):
        window = run_dir.name
        summary_path = run_dir / "replay_summary.json"
        summary = {}
        if summary_path.exists():
            import json

            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        symbol = summary.get("symbol", "")
        bias_summary_path = run_dir / "bias_probe_summary.json"
        if bias_summary_path.exists():
            try:
                bias_summary = json.loads(bias_summary_path.read_text(encoding="utf-8"))
                rows_count = float(bias_summary.get("rows", 0) or 0)
                truth_ratio = bias_summary.get("truth_bias_available_ratio")
                probe_ratio = bias_summary.get("probe_bias_available_ratio")
                nonzero_ratio = bias_summary.get("bias_nonzero_ratio")
                if probe_ratio is not None:
                    bias_summary_probe_hits += float(probe_ratio or 0) * rows_count
                if truth_ratio is not None:
                    bias_summary_truth_hits += float(truth_ratio or 0) * rows_count
                if nonzero_ratio is not None:
                    bias_summary_nonzero_hits += float(nonzero_ratio or 0) * rows_count
                    bias_summary_nonzero_seen = True
                bias_summary_rows_total += rows_count
                if top_bias_unavail_override is None:
                    top_bias_unavail_override = bias_summary.get("top_reason_not_computed")
                bias_ratios_source = "bias_probe_summary.json"
            except Exception:
                pass

        run_meta: dict[str, Any] = {}
        try:
            run_meta = json.loads((run_dir / "run_meta.json").read_text(encoding="utf-8"))
        except Exception:
            run_meta = {}
        rows = _read_csv(run_dir / "why_not_v2.csv")
        used_why_not = "why_not_v2.csv"
        if not rows:
            rows = _read_csv(run_dir / "why_not.csv")
            used_why_not = "why_not.csv"
        if not rows:
            rows = _read_csv(run_dir / "decision_log.csv")
        if not rows:
            continue
        ready_total += int(run_meta.get("ready_count", 0) or 0)
        open_attempt_total += int(run_meta.get("open_attempt_count", 0) or 0)
        open_executed_total += int(run_meta.get("open_executed_count", 0) or 0)
        open_blocked_total += int(run_meta.get("open_blocked_count", 0) or 0)
        probe_rows = _read_csv(run_dir / "pullback_probe.csv")
        scan_rows = _read_csv(run_dir / "pullback_scan_stats.csv")
        confirm_trace_rows = _read_csv(run_dir / "confirm_signal_trace.csv")
        confirm_dispatch_rows = _read_csv(run_dir / "confirm_dispatch_probe.csv")
        confirm_detector_rows = _read_csv(run_dir / "confirm_detector_probe.csv")
        execution_rows = _read_csv(run_dir / "execution_log.csv")

        # schema check
        required = {"entry_checks_failed", "entry_thresholds_snapshot", "entry_signal_age_bars", "ltf_context"}
        present = set(rows[0].keys())
        missing = sorted(list(required - present))
        if missing:
            schema_missing_fields = True
            missing_fields.extend(missing)

        # filter rows where scenario is not NONE
        rows = [r for r in rows if _scenario_state(r) not in ("", "NONE")]
        if not rows:
            continue

        reason_counter = Counter()
        scenario_entry_counts = defaultdict(lambda: Counter())

        for r in rows:
            scen = _scenario_state(r)
            entry = _entry_state(r)
            # collect timing ref stats if present
            try:
                age_val = r.get("timing_ref_age_bars") or r.get("entry_signal_age_bars")
                if age_val not in (None, ""):
                    timing_ref_ages.append(int(float(age_val)))
            except Exception:
                pass
            try:
                limit_val = r.get("timing_ref_limit_bars")
                if limit_val not in (None, ""):
                    timing_ref_limits.append(int(float(limit_val)))
            except Exception:
                pass
            trn = (r.get("timing_ref_name") or "").strip()
            if trn:
                timing_ref_names[trn] += 1
            if entry not in ("READY", "WAIT"):
                reason = _entry_reason_bucket(r)
                reason_counter[reason] += 1
                cfc = _norm(r.get("confirm_fail_code")).lower()
                if cfc:
                    confirm_fail_codes[cfc] += 1
                cmr = _norm(r.get("confirm_missing_reason")).lower()
                if cmr:
                    confirm_missing_reasons[cmr] += 1
                candidate_present = _norm(r.get("pullback_candidate_seen")).lower() in ("1", "true", "yes", "y")
                if candidate_present:
                    confirm_block_total += 1
                    if cfc or _norm(r.get("entry_blocked_by")).lower() == "confirmation_failed":
                        confirm_block_hits += 1
                csf = _norm(r.get("confirm_signal_found")).lower()
                if csf != "":
                    if candidate_present:
                        confirm_signal_found_total += 1
                        if csf in ("1", "true", "yes", "y"):
                            confirm_signal_found_hits += 1
                if cfc == "confirm_too_old":
                    confirm_signal_too_old_hits += 1
                if cfc == "confirm_conflict_side":
                    confirm_conflict_side_hits += 1
                try:
                    pb_seen = r.get("pullback_seen")
                    if pb_seen not in ("", None):
                        pullback_seen_vals.append(int(pb_seen))
                    pb_age = r.get("pullback_age_bars")
                    if pb_age not in ("", None):
                        pullback_ages.append(int(float(pb_age)))
                    pb_lim = r.get("pullback_limit_bars")
                    if pb_lim not in ("", None):
                        pullback_limits.append(int(float(pb_lim)))
                    pb_cand = r.get("pullback_candidate_seen")
                    if pb_cand not in ("", None):
                        pullback_candidate_seen_vals.append(int(pb_cand))
                except Exception:
                    pass
                blocked_by_total += 1
                if _norm(r.get("entry_blocked_by")):
                    blocked_by_hits += 1
                if len(example_rows) < max_examples:
                    example_rows.append(
                        {
                            "ts_utc": _norm(r.get("ts_utc")),
                            "symbol": _norm(r.get("symbol") or symbol),
                            "window": window,
                            "scenario_state": scen,
                            "htf_state": _norm(r.get("htf_state") or r.get("market_state")),
                            "entry_reason": reason,
                            "confidence_base": _norm(r.get("confidence_base")),
                            "confidence_final": _norm(r.get("confidence_final")),
                            "conf_drivers": _norm(r.get("conf_drivers")),
                        }
                    )
                if cmr and len(confirm_missing_examples) < max_examples:
                    confirm_missing_examples.append(
                        {
                            "ts_utc": _norm(r.get("ts_utc")),
                            "symbol": _norm(r.get("symbol") or symbol),
                            "window": window,
                            "confirm_missing_reason": cmr,
                            "confirm_fail_code": cfc,
                            "confirm_debug": _norm(r.get("confirm_debug")),
                            "confirm_debug_flags_json": _norm(r.get("confirm_debug_flags_json")),
                            "confirm_age_bars": _norm(r.get("confirm_age_bars")),
                            "confirm_limit_bars": _norm(r.get("confirm_limit_bars")),
                        }
                    )
                pfc = _norm(r.get("pullback_fail_code")).lower()
                if pfc:
                    pullback_fail_codes[pfc] += 1
                    if len(pullback_fail_examples) < max_examples:
                        pullback_fail_examples.append(
                            {
                                "ts_utc": _norm(r.get("ts_utc")),
                                "symbol": _norm(r.get("symbol") or symbol),
                                "window": window,
                                "pullback_fail_code": pfc,
                                "pullback_candidate_type": _norm(r.get("pullback_candidate_type")),
                                "pullback_strength": _norm(r.get("pullback_strength")),
                                "pullback_threshold": _norm(r.get("pullback_threshold")),
                                "pullback_debug_flags_json": _norm(r.get("pullback_debug_flags_json")),
                            }
                        )
            scenario_entry_counts[scen][entry] += 1

        # pullback probe stats from probe rows
        if probe_rows:
            pb_probe_run_ids.append(summary.get("run_id", ""))
            for prow in probe_rows:
                cp = _norm(prow.get("candidate_path")).lower()
                if cp:
                    pullback_probe_path_counts[cp] += 1
                pf = _norm(prow.get("prereq_fail_code")).lower()
                if pf:
                    pullback_probe_fail_counts[pf] += 1
                if _norm(prow.get("bias_available")):
                    try:
                        if int(float(prow.get("bias_available"))) != 0:
                            pullback_bias_available_hits += 1
                        pullback_bias_total += 1
                    except Exception:
                        pullback_bias_total += 1
                bval_raw = _norm(prow.get("bias_value"))
                if bval_raw not in ("", None):
                    pullback_bias_total += 0  # already counted above
                    try:
                        if float(bval_raw) != 0:
                            pullback_bias_nonzero_hits += 1
                    except Exception:
                        pass
                bsrc = _norm(prow.get("bias_source"))
                if bsrc:
                    pullback_bias_source_counts[bsrc] += 1
                brun = _norm(prow.get("bias_reason_unavailable"))
                if brun:
                    pullback_bias_unavail_reasons[brun] += 1
                call_gate = _norm(prow.get("call_gate_code")).lower()
                if call_gate:
                    pullback_call_gate_counts[call_gate] += 1
                nc_stage = _norm(prow.get("no_candidate_stage")).lower()
                if nc_stage:
                    pullback_no_candidate_stage_counts[nc_stage] += 1
                if cp == "not_called":
                    dbg_raw = _norm(prow.get("call_gate_debug_json")) or _norm(prow.get("debug_json"))
                    try:
                        dbg = json.loads(dbg_raw) if dbg_raw else {}
                    except Exception:
                        dbg = {}
                    scen_state = _norm(dbg.get("scenario_state"))
                    if scen_state:
                        pullback_not_called_scenario_states[scen_state] += 1
                # scan stats for early_return / computed paths
                if cp in ("early_return", "computed"):
                    pullback_scan_rows += 1
                    ap = _norm(prow.get("anchor_present"))
                    if ap != "":
                        pullback_anchor_present_total += 1
                        if ap.lower() in ("1", "true", "yes", "y"):  # best-effort truthy
                            pullback_anchor_present_hits += 1
                    sp = _norm(prow.get("swing_ref_present"))
                    if sp != "":
                        pullback_swing_present_total += 1
                        if sp.lower() in ("1", "true", "yes", "y"):
                            pullback_swing_present_hits += 1
                    sd = _norm(prow.get("scan_drop_reason_top"))
                    if sd:
                        pullback_scan_drop_counts[sd] += 1
                    try:
                        cf = prow.get("scan_candidates_found")
                        if cf not in (None, ""):
                            pullback_scan_candidates_found += int(float(cf))
                    except Exception:
                        pass
                    try:
                        cat = prow.get("scan_candidates_after_threshold")
                        if cat not in (None, ""):
                            pullback_scan_candidates_after_threshold += int(float(cat))
                    except Exception:
                        pass
                if len(pb_probe_examples) < max_examples and cp in ("not_called", "early_return"):
                    pb_probe_examples.append(
                        {
                            "ts_utc": _norm(prow.get("ts_utc")),
                            "decision_id": _norm(prow.get("decision_id")),
                            "symbol": _norm(prow.get("symbol")),
                            "candidate_path": cp,
                            "prereq_fail_code": pf,
                            "call_gate_code": call_gate,
                            "no_candidate_stage": nc_stage,
                            "debug_json": _norm(prow.get("debug_json")),
                        }
                    )

        # pullback scan stats (primary source if present)
        if scan_rows:
            pb_probe_run_ids.append(summary.get("run_id", ""))
            for srow in scan_rows:
                pullback_scan_rows += 1
                side_val = _norm(srow.get("side_expected"))
                pullback_side_present_total += 1
                if side_val:
                    pullback_side_present_hits += 1
                else:
                    smr = _norm(srow.get("side_missing_reason"))
                    if smr:
                        pullback_side_missing_reason_counts[smr] += 1
                    else:
                        pullback_side_missing_reason_counts["unknown"] += 1
                fa = _norm(srow.get("fallback_attempted"))
                if fa != "":
                    pullback_fallback_attempted_total += 1
                    try:
                        if int(float(fa)) != 0:
                            pullback_fallback_attempted_hits += 1
                    except Exception:
                        pass
                fe = _norm(srow.get("side_fallback_eligible"))
                if fe != "":
                    pullback_side_fallback_eligible_total += 1
                    try:
                        if int(float(fe)) != 0:
                            pullback_side_fallback_eligible_hits += 1
                    except Exception:
                        pass
                sfr = _norm(srow.get("side_fallback_rejected_reason"))
                if sfr:
                    pullback_side_fallback_rejected_reasons[sfr] += 1
                fu = _norm(srow.get("fallback_used"))
                if fu != "":
                    try:
                        if int(float(fu)) != 0:
                            pullback_fallback_used_hits += 1
                    except Exception:
                        pass
                ba = _norm(srow.get("bias_available"))
                if ba != "":
                    pullback_bias_total += 1
                    try:
                        if int(float(ba)) != 0:
                            pullback_bias_available_hits += 1
                    except Exception:
                        pass
                bval_raw = _norm(srow.get("bias_value"))
                if bval_raw not in ("", None):
                    try:
                        bval_num = float(bval_raw)
                        if bval_num != 0:
                            pullback_bias_nonzero_hits += 1
                    except Exception:
                        pass
                bsrc = _norm(srow.get("bias_source"))
                if bsrc:
                    pullback_bias_source_counts[bsrc] += 1
                ap = _norm(srow.get("anchor_present"))
                if ap != "":
                    pullback_anchor_present_total += 1
                    if ap.lower() in ("1", "true", "yes", "y"):
                        pullback_anchor_present_hits += 1
                sp = _norm(srow.get("swing_ref_present"))
                if sp != "":
                    pullback_swing_present_total += 1
                    if sp.lower() in ("1", "true", "yes", "y"):
                        pullback_swing_present_hits += 1
                sd = _norm(srow.get("scan_drop_reason_top"))
                if sd:
                    pullback_scan_drop_counts[sd] += 1
                try:
                    found = float(srow.get("scan_candidates_found") or 0)
                except Exception:
                    found = 0.0
                try:
                    anchor_val = float(srow.get("anchor_present") or 0)
                except Exception:
                    anchor_val = 0.0
                if sd:
                    if found > 0:
                        pullback_scan_drop_counts_found[sd] += 1
                        pullback_scan_drop_examples.setdefault(sd, [])
                        if len(pullback_scan_drop_examples[sd]) < 5:
                            pullback_scan_drop_examples[sd].append(_norm(srow.get("trace_id")))
                    if anchor_val > 0:
                        pullback_scan_drop_counts_anchor[sd] += 1
                fix_b_flag = _norm(srow.get("fix_b_applied"))
                if fix_b_flag and fix_b_flag not in ("0", "false", "False", ""):
                    pullback_fix_b_applied_count += 1
                try:
                    cf = srow.get("scan_candidates_found")
                    if cf not in (None, ""):
                        pullback_scan_candidates_found += int(float(cf))
                except Exception:
                    pass
                try:
                    cat = srow.get("scan_candidates_after_threshold")
                    if cat not in (None, ""):
                        pullback_scan_candidates_after_threshold += int(float(cat))
                except Exception:
                    pass
        if confirm_trace_rows:
            for crow in confirm_trace_rows:
                confirm_trace_total += 1
                exit_reason = _norm(crow.get("confirm_exit_reason"))
                if exit_reason:
                    confirm_exit_reasons[exit_reason] += 1
                    confirm_exit_examples.setdefault(exit_reason, [])
                    if len(confirm_exit_examples[exit_reason]) < 5:
                        confirm_exit_examples[exit_reason].append(_norm(crow.get("trace_id")))
                    if exit_reason == "side_mismatch":
                        confirm_side_mismatch_hits += 1
                    if exit_reason == "no_data":
                        confirm_no_data_hits += 1
                fn_called = _norm(crow.get("confirm_fn_called"))
                if fn_called not in ("", "0", "false", "False"):
                    confirm_trace_called_hits += 1
                pf = _norm(crow.get("confirm_pattern_found"))
                if pf not in ("", "0", "false", "False"):
                    confirm_pattern_found_hits += 1
                cp = _norm(crow.get("confirm_call_path"))
                if cp:
                    confirm_exit_reasons[cp] += 0  # ensure presence
                pb_pass = _norm(crow.get("pullback_passed"))
                if pb_pass not in ("", "0", "false", "False"):
                    pullback_passed_total += 1
                    if cp != "called":
                        pullback_passed_not_called += 1
                gr_id = _norm(crow.get("guard_return_id"))
                if gr_id:
                    guard_return_counts[gr_id] += 1
                    guard_examples.setdefault(gr_id, [])
                    if len(guard_examples[gr_id]) < 5:
                        guard_examples[gr_id].append(_norm(crow.get("trace_id")))
                gr_stage = _norm(crow.get("guard_return_stage"))
                if gr_stage:
                    guard_stage_counts[gr_stage] += 1
                gr_reason = _norm(crow.get("guard_return_reason"))
                if gr_reason:
                    guard_reason_counts[gr_reason] += 1
        if confirm_dispatch_rows:
            for drow in confirm_dispatch_rows:
                dispatch_total += 1
                reason = _norm(drow.get("dispatch_not_seen_reason"))
                if reason:
                    dispatch_not_seen_counts[reason] += 1
                    dispatch_examples.setdefault(reason, [])
                    if len(dispatch_examples[reason]) < 5:
                        dispatch_examples[reason].append(_norm(drow.get("trace_id")))
                if _norm(drow.get("confirm_detector_called")) not in ("", "0", "false", "False"):
                    dispatch_detector_called += 1
                if _norm(drow.get("confirm_detector_returned_any")) not in ("", "0", "false", "False"):
                    dispatch_detector_returned += 1
                has_field = _norm(drow.get("has_confirm_signal_field"))
                if has_field in ("", "0", "false", "False"):
                    dispatch_expected_missing += 1
        if confirm_detector_rows:
            for drow in confirm_detector_rows:
                confirm_detector_rows_total += 1
                reason = _norm(drow.get("return_none_reason"))
                if reason:
                    confirm_return_none_counts[reason] += 1
                    confirm_return_examples.setdefault(reason, [])
                    if len(confirm_return_examples[reason]) < 5:
                        confirm_return_examples[reason].append(
                            f"{_norm(drow.get('trace_id'))}|{_norm(drow.get('ts_utc'))}"
                        )
                if reason == "no_pattern":
                    pattern_component_rows += 1
                    sig = _norm(drow.get("pattern_components_signature"))
                    if sig:
                        component_signature_counts[sig] += 1
                    comp_json = _norm(drow.get("pattern_components_json"))
                    if comp_json:
                        try:
                            comp_obj = json.loads(comp_json)
                            hit_map = comp_obj.get("hit") or {}
                            for comp, val in hit_map.items():
                                try:
                                    val_int = int(val)
                                except Exception:
                                    val_int = 1 if val else 0
                                if val_int:
                                    component_hit_counts[comp] += 1
                                else:
                                    component_miss_counts[comp] += 1
                        except Exception:
                            pass
                ap = _norm(drow.get("confirm_anchor_present"))
                if ap != "":
                    anchor_present_total += 1
                    if ap not in ("0", "false", "False"):
                        anchor_present_hits += 1
                sp = _norm(drow.get("confirm_swing_ref_present"))
                if sp != "":
                    if sp not in ("0", "false", "False"):
                        swing_present_hits += 1
                src = _norm(drow.get("confirm_anchor_source"))
                if src:
                    anchor_source_counts[src] += 1
        if execution_rows:
            for erow in execution_rows:
                if _norm(erow.get("executed_action")) == "OPEN_EXECUTED":
                    if len(ready_examples) < 5:
                        ready_examples.append(_norm(erow.get("decision_id")))
                pc = _norm(srow.get("primary_candidate_present"))
                if pc != "":
                    pullback_primary_candidate_total += 1
                    if pc.lower() in ("1", "true", "yes", "y"):
                        pullback_primary_candidate_hits += 1
                fr = _norm(srow.get("fallback_reject_reason"))
                if fr:
                    pullback_fallback_b2_reject_reasons[fr] += 1
                    pullback_fallback_b2_rejected_hits += 1
                frp = _norm(srow.get("fallback_retrace_pct"))
                if frp:
                    pullback_fallback_b2_reject_reasons["fallback_retrace_recorded"] += 0  # marker only
                fu = _norm(srow.get("fallback_used"))
                if fu != "":
                    try:
                        if int(float(fu)) != 0:
                            pullback_fallback_used_hits += 1
                            pullback_fallback_b2_used_hits += 1
                    except Exception:
                        pass

        total_not_ready = sum(reason_counter.values())
        for reason, cnt in reason_counter.items():
            breakdown_rows.append(
                {
                    "run_id": summary.get("run_id", ""),
                    "window": window,
                    "symbol": symbol,
                    "entry_reason": reason,
                    "count": cnt,
                    "ratio": (cnt / total_not_ready) if total_not_ready else 0,
                }
            )
        overall_reasons.update(reason_counter)

        for scen, cnts in scenario_entry_counts.items():
            ready = cnts.get("READY", 0) + cnts.get("WAIT", 0)
            not_ready = sum(cnts.values()) - ready
            matrix_rows.append(
                {
                    "run_id": summary.get("run_id", ""),
                    "window": window,
                    "symbol": symbol,
                    "scenario_state": scen,
                    "entry_ready_count": ready,
                    "entry_not_ready_count": not_ready,
                    "ready_ratio": (ready / (ready + not_ready)) if (ready + not_ready) else 0,
                }
            )
            if ready + not_ready:
                by_run_ratio.append(
                    {
                        "window": window,
                        "symbol": symbol,
                        "scenario_state": scen,
                        "not_ready_ratio": not_ready / (ready + not_ready),
                    }
                )

    # write outputs
    def write_csv(name: str, rows: List[Dict[str, Any]], header: List[str]) -> None:
        with (out_dir / name).open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=header)
            w.writeheader()
            for r in rows:
                w.writerow(r)

    side_missing_rows = [
        {"reason": k, "count": v, "ratio": (v / pullback_side_present_total) if pullback_side_present_total else 0}
        for k, v in pullback_side_missing_reason_counts.items()
    ]

    write_csv(
        "entry_stage_breakdown.csv",
        breakdown_rows,
        ["run_id", "window", "symbol", "entry_reason", "count", "ratio"],
    )
    write_csv(
        "entry_vs_scenario_matrix.csv",
        matrix_rows,
        ["run_id", "window", "symbol", "scenario_state", "entry_ready_count", "entry_not_ready_count", "ready_ratio"],
    )
    write_csv(
        "side_missing_reason_breakdown.csv",
        side_missing_rows,
        ["reason", "count", "ratio"],
    )
    write_csv(
        "entry_not_ready_examples.csv",
        example_rows[:max_examples],
        ["ts_utc", "symbol", "window", "scenario_state", "htf_state", "entry_reason", "confidence_base", "confidence_final", "conf_drivers"],
    )
    total_nr = sum(overall_reasons.values())
    if confirm_fail_codes:
        write_csv(
            "confirm_failcode_breakdown.csv",
            [{"confirm_fail_code": k, "count": v, "ratio": v / total_nr if total_nr else 0} for k, v in confirm_fail_codes.items()],
            ["confirm_fail_code", "count", "ratio"],
        )
        write_csv(
            "confirm_fail_examples.csv",
            example_rows[:max_examples],
            ["ts_utc", "symbol", "window", "scenario_state", "htf_state", "entry_reason", "confidence_base", "confidence_final", "conf_drivers"],
        )
    if confirm_missing_reasons:
        total_cm = sum(confirm_missing_reasons.values())
        write_csv(
            "confirm_missing_breakdown.csv",
            [{"confirm_missing_reason": k, "count": v, "ratio": v / total_cm if total_cm else 0} for k, v in confirm_missing_reasons.items()],
            ["confirm_missing_reason", "count", "ratio"],
        )
        write_csv(
            "confirm_missing_examples.csv",
            confirm_missing_examples[:max_examples],
            ["ts_utc", "symbol", "window", "confirm_missing_reason", "confirm_fail_code", "confirm_debug", "confirm_debug_flags_json", "confirm_age_bars", "confirm_limit_bars"],
        )
    if component_miss_counts or component_hit_counts:
        total_pc = pattern_component_rows or 1
        all_components = set(component_miss_counts.keys()) | set(component_hit_counts.keys())
        rows_pc = []
        for comp in all_components:
            miss = component_miss_counts.get(comp, 0)
            hit = component_hit_counts.get(comp, 0)
            rows_pc.append({"component": comp, "miss": miss, "hit": hit, "miss_ratio": miss / total_pc})
        rows_pc = sorted(rows_pc, key=lambda r: r["miss"], reverse=True)[:10]
        rows_pc_for_verdict = rows_pc
        write_csv(
            "confirm_pattern_components.csv",
            rows_pc,
            ["component", "miss", "hit", "miss_ratio"],
        )
    if component_signature_counts:
        total_sig = pattern_component_rows or 1
        sig_rows = [
            {"signature": k, "count": v, "ratio": v / total_sig} for k, v in component_signature_counts.most_common(10)
        ]
        write_csv("confirm_pattern_signatures.csv", sig_rows, ["signature", "count", "ratio"])
    if pullback_fail_codes:
        total_pfc = sum(pullback_fail_codes.values())
        write_csv(
            "pullback_failcode_breakdown.csv",
            [{"pullback_fail_code": k, "count": v, "ratio": v / total_pfc if total_pfc else 0} for k, v in pullback_fail_codes.items()],
            ["pullback_fail_code", "count", "ratio"],
        )
        write_csv(
            "pullback_fail_examples.csv",
            pullback_fail_examples[:max_examples],
            ["ts_utc", "symbol", "window", "pullback_fail_code", "pullback_candidate_type", "pullback_strength", "pullback_threshold", "pullback_debug_flags_json"],
        )
    if pullback_probe_path_counts:
        total_pb = sum(pullback_probe_path_counts.values())
        write_csv(
            "pullback_probe_path_breakdown.csv",
            [{"candidate_path": k, "count": v, "ratio": v / total_pb if total_pb else 0} for k, v in pullback_probe_path_counts.items()],
            ["candidate_path", "count", "ratio"],
        )
    if pullback_probe_fail_counts:
        total_pf = sum(pullback_probe_fail_counts.values())
        write_csv(
            "pullback_probe_prereq_breakdown.csv",
            [{"prereq_fail_code": k, "count": v, "ratio": v / total_pf if total_pf else 0} for k, v in pullback_probe_fail_counts.items()],
            ["prereq_fail_code", "count", "ratio"],
        )
    if pb_probe_examples:
        write_csv(
            "pullback_probe_examples.csv",
            pb_probe_examples,
            [
                "ts_utc",
                "decision_id",
                "symbol",
                "candidate_path",
                "prereq_fail_code",
                "call_gate_code",
                "no_candidate_stage",
                "debug_json",
            ],
        )

    # report
    report = []
    report.append(
        f"READY FLOW ready={ready_total} open_attempt={open_attempt_total} open_exec={open_executed_total} open_exec_ratio={open_exec_ratio_total:.2f} phantom_trades={phantom_trades}"
    )
    if ready_examples:
        report.append(f"READY examples decision_id: {ready_examples[:5]}")
    top_reason = overall_reasons.most_common(1)
    top_reason_str = f"{top_reason[0][0]} ({top_reason[0][1]/total_nr:.2f})" if top_reason else "n/a"
    parsed_ratio = 1.0 if total_nr else 0.0
    blocked_by_cov = (blocked_by_hits / blocked_by_total) if blocked_by_total else 0.0
    timing_ref_name_top = timing_ref_names.most_common(1)
    cfc_top = confirm_fail_codes.most_common(1)
    cmr_top = confirm_missing_reasons.most_common(1)
    pfc_top = pullback_fail_codes.most_common(1)
    pb_probe_top = pullback_probe_path_counts.most_common(1)
    pb_prereq_top = pullback_probe_fail_counts.most_common(1)
    def _pct(values: List[int], pct: float) -> float:
        if not values:
            return 0.0
        vals = sorted(values)
        k = max(0, min(len(vals) - 1, int(len(vals) * pct)))
        return float(vals[k])
    timing_p50 = _pct(timing_ref_ages, 0.5)
    timing_p90 = _pct(timing_ref_ages, 0.9)
    timing_pmax = max(timing_ref_ages) if timing_ref_ages else 0.0
    timing_limit_used = max(timing_ref_limits) if timing_ref_limits else 0

    worst_runs = sorted(by_run_ratio, key=lambda x: x["not_ready_ratio"], reverse=True)[:3]
    scen_ready = sum(r["entry_ready_count"] for r in matrix_rows)
    scen_total = sum(r["entry_ready_count"] + r["entry_not_ready_count"] for r in matrix_rows)
    entry_stricter = scen_total > 0 and scen_ready < scen_total * 0.5

    report.append(f"ENTRY INSPECT: runs={len(set([r['window'] for r in matrix_rows]))}")
    if schema_missing_fields:
        uniq_missing = sorted(set(missing_fields))
        report.append(f"WARNING: schema_missing_fields=true missing={','.join(uniq_missing)}")
        report.append("Top entry blocker may be unreliable until why_not_v2 is present.")
    report.append(f"Top entry blocker: {top_reason_str}")
    report.append(f"Subreason coverage: parsed={total_nr} total_not_ready={total_nr} ratio={parsed_ratio:.2f}")
    report.append(f"Blocked_by coverage: {blocked_by_cov:.2f}")
    if worst_runs:
        report.append("Worst entry_not_ready ratios:")
        for w in worst_runs:
            report.append(f"  {w['window']} {w['symbol']} scenario={w['scenario_state']} not_ready_ratio={w['not_ready_ratio']:.3f}")
    report.append(f"Is entry stricter than scenario? {'YES' if entry_stricter else 'NO'} (ready={scen_ready}, total={scen_total})")
    if timing_ref_name_top:
        report.append(
            f"Timing ref: top_name={timing_ref_name_top[0][0]} "
            f"age_p50={timing_p50:.1f} age_p90={timing_p90:.1f} age_max={timing_pmax:.1f} "
            f"limit_used={timing_limit_used}"
        )
    if cfc_top:
        report.append(f"Top confirm_fail_code: {cfc_top[0][0]} ({cfc_top[0][1]/total_nr:.2f})")
    report.append(f"confirm_fail_code coverage: { (sum(confirm_fail_codes.values())/total_nr) if total_nr else 0.0:.2f}")
    if cmr_top:
        cm_total = sum(confirm_missing_reasons.values())
        report.append(f"Top confirm_missing_reason: {cmr_top[0][0]} ({cmr_top[0][1]/(cm_total or 1):.2f})")
        report.append(f"confirm_missing_reason coverage: { (cm_total/total_nr) if total_nr else 0.0:.2f}")
    if pfc_top:
        pfc_total = sum(pullback_fail_codes.values())
        report.append(f"Top pullback_fail_code: {pfc_top[0][0]} ({pfc_top[0][1]/(pfc_total or 1):.2f})")
        report.append(f"pullback_failcode coverage: { (pfc_total/total_nr) if total_nr else 0.0:.2f}")
    if pullback_seen_vals or pullback_ages or pullback_limits:
        seen_ratio = sum(1 for v in pullback_seen_vals if v) / len(pullback_seen_vals) if pullback_seen_vals else 0.0
        cand_ratio = sum(1 for v in pullback_candidate_seen_vals if v) / len(pullback_candidate_seen_vals) if pullback_candidate_seen_vals else 0.0
        def _pct_list(vals, pct):
            if not vals:
                return 0.0
            vals = sorted(vals)
            k = max(0, min(len(vals) - 1, int(len(vals) * pct)))
            return float(vals[k])
        report.append(f"Pullback seen ratio: {seen_ratio:.2f}")
        report.append(f"Pullback candidate seen ratio: {cand_ratio:.2f}")
        if pullback_ages:
            report.append(
                f"Pullback age bars: p50={_pct_list(pullback_ages,0.5):.1f} p90={_pct_list(pullback_ages,0.9):.1f} max={max(pullback_ages):.1f}"
            )
        if pullback_limits:
            report.append(f"Pullback limit bars used: {max(pullback_limits)}")
    else:
        report.append("Pullback metrics: pullback_age_missing_all_rows=true")
    # write probe verdict artifact (even if no probe)
    pb_tot = sum(pullback_probe_path_counts.values())
    not_called = pullback_probe_path_counts.get("not_called", 0)
    early_ret = pullback_probe_path_counts.get("early_return", 0)
    probe_class = "NO_PROBE"
    if pb_tot:
        # align with L2-J branching: NOT_INVOKED / EARLY_RETURN / MIXED
        if not_called / pb_tot >= 0.9:
            probe_class = "NOT_INVOKED"
        elif early_ret / pb_tot >= 0.9:
            probe_class = "EARLY_RETURN"
        else:
            probe_class = "MIXED"
    top2_paths = pullback_probe_path_counts.most_common(2)
    top2_prereq = pullback_probe_fail_counts.most_common(2)
    top2_call_gate = pullback_call_gate_counts.most_common(2)
    top2_no_cand_stage = pullback_no_candidate_stage_counts.most_common(2)
    top_scan_drop = pullback_scan_drop_counts.most_common(1)
    scenario_state_nc_top = pullback_not_called_scenario_states.most_common(1)
    side_missing_top = pullback_side_missing_reason_counts.most_common(1)
    anchor_ratio = (pullback_anchor_present_hits / pullback_anchor_present_total) if pullback_anchor_present_total else 0.0
    swing_ratio = (pullback_swing_present_hits / pullback_swing_present_total) if pullback_swing_present_total else 0.0
    scan_found_ratio = (pullback_scan_candidates_found / pullback_scan_rows) if pullback_scan_rows else 0.0
    scan_after_thr_ratio = (pullback_scan_candidates_after_threshold / pullback_scan_rows) if pullback_scan_rows else 0.0
    side_present_ratio = (pullback_side_present_hits / pullback_side_present_total) if pullback_side_present_total else 0.0
    fallback_attempted_ratio = (pullback_fallback_attempted_hits / pullback_fallback_attempted_total) if pullback_fallback_attempted_total else 0.0
    fallback_used_ratio = (pullback_fallback_used_hits / pullback_scan_rows) if pullback_scan_rows else 0.0
    bias_available_ratio_calc = (pullback_bias_available_hits / pullback_bias_total) if pullback_bias_total else 0.0
    bias_nonzero_ratio_calc = (pullback_bias_nonzero_hits / pullback_bias_total) if pullback_bias_total else 0.0
    if bias_summary_rows_total > 0:
        bias_available_ratio_override = (bias_summary_probe_hits / bias_summary_rows_total) if bias_summary_rows_total else None
        probe_bias_available_ratio_override = bias_available_ratio_override
        if bias_summary_nonzero_seen:
            bias_nonzero_ratio_override = bias_summary_nonzero_hits / bias_summary_rows_total
        if top_bias_unavail_override is None:
            top_bias_unavail_override = "n/a"
    bias_available_ratio = float(bias_available_ratio_override) if bias_available_ratio_override is not None else bias_available_ratio_calc
    bias_nonzero_ratio = float(bias_nonzero_ratio_override) if bias_nonzero_ratio_override is not None else bias_nonzero_ratio_calc
    bias_zero_ratio = max(0.0, bias_available_ratio - bias_nonzero_ratio)
    side_fallback_eligible_ratio = (
        pullback_side_fallback_eligible_hits / pullback_side_fallback_eligible_total if pullback_side_fallback_eligible_total else 0.0
    )
    top_bias_source = pullback_bias_source_counts.most_common(1)
    top_bias_unavail = pullback_bias_unavail_reasons.most_common(1)
    top_side_fallback_rejected = pullback_side_fallback_rejected_reasons.most_common(1)
    # simple conclusion for bias pipeline health
    conclusion = "OK"
    if bias_available_ratio < 0.5:
        conclusion = "BIAS_PIPELINE_MISSING"
    elif bias_nonzero_ratio < 0.15:
        conclusion = "BIAS_MOSTLY_ZERO"
    elif side_fallback_eligible_ratio > 0.2 and side_present_ratio < 0.2:
        conclusion = "WIRING_BUG_SUSPECT"
    if probe_bias_available_ratio_override is not None and float(probe_bias_available_ratio_override) > 0.80:
        if conclusion == "BIAS_PIPELINE_MISSING":
            conclusion = "OK"
    top_bias_unavailable_reason = top_bias_unavail_override if top_bias_unavail_override is not None else (top_bias_unavail[0][0] if top_bias_unavail else "")
    top_scan_drop_reason = ""
    top_scan_drop_reason_ratio = 0.0
    top_scan_drop_stage = "scan"
    top_scan_drop_examples: list[str] = []
    drop_den = sum(c for r, c in pullback_scan_drop_counts_found.items() if r)
    if drop_den > 0:
        top_scan_drop_reason, top_scan_drop_count = pullback_scan_drop_counts_found.most_common(1)[0]
        top_scan_drop_reason_ratio = top_scan_drop_count / drop_den if drop_den else 0.0
        top_scan_drop_examples = pullback_scan_drop_examples.get(top_scan_drop_reason, [])[:5]
    primary_candidate_ratio = (pullback_primary_candidate_hits / pullback_primary_candidate_total) if pullback_primary_candidate_total else 0.0
    fallback_used_ratio_b2 = (pullback_fallback_b2_used_hits / pullback_scan_rows) if pullback_scan_rows else 0.0
    fallback_rejected_ratio_b2 = (pullback_fallback_b2_rejected_hits / pullback_scan_rows) if pullback_scan_rows else 0.0
    top_fallback_reject_reason = pullback_fallback_b2_reject_reasons.most_common(1)[0][0] if pullback_fallback_b2_reject_reasons else ""
    confirm_block_ratio = (confirm_block_hits / confirm_block_total) if confirm_block_total else 0.0
    top_confirm_fail_code = confirm_fail_codes.most_common(1)[0][0] if confirm_fail_codes else ""
    top_confirm_missing_reason = confirm_missing_reasons.most_common(1)[0][0] if confirm_missing_reasons else ""
    confirm_signal_found_ratio = (confirm_signal_found_hits / confirm_signal_found_total) if confirm_signal_found_total else 0.0
    confirm_signal_too_old_ratio = (confirm_signal_too_old_hits / confirm_block_total) if confirm_block_total else 0.0
    confirm_conflict_side_ratio = (confirm_conflict_side_hits / confirm_block_total) if confirm_block_total else 0.0
    confirm_fn_called_ratio = (confirm_trace_called_hits / confirm_trace_total) if confirm_trace_total else 0.0
    confirm_pattern_found_ratio = (confirm_pattern_found_hits / confirm_trace_total) if confirm_trace_total else 0.0
    top_confirm_exit_reason = confirm_exit_reasons.most_common(1)[0][0] if confirm_exit_reasons else ""
    top_confirm_exit_examples = confirm_exit_examples.get(top_confirm_exit_reason, []) if top_confirm_exit_reason else []
    side_mismatch_ratio = (confirm_side_mismatch_hits / confirm_trace_total) if confirm_trace_total else 0.0
    no_data_ratio = (confirm_no_data_hits / confirm_trace_total) if confirm_trace_total else 0.0
    pullback_passed_but_not_called_ratio = (pullback_passed_not_called / pullback_passed_total) if pullback_passed_total else 0.0
    top_guard_return_id = guard_return_counts.most_common(1)[0][0] if guard_return_counts else ""
    top_guard_return_id_ratio = (guard_return_counts.most_common(1)[0][1] / confirm_trace_total) if (guard_return_counts and confirm_trace_total) else 0.0
    top_guard_return_stage = guard_stage_counts.most_common(1)[0][0] if guard_stage_counts else ""
    top_guard_return_reason = guard_reason_counts.most_common(1)[0][0] if guard_reason_counts else ""
    top_guard_examples = guard_examples.get(top_guard_return_id, []) if top_guard_return_id else []
    dispatch_not_seen_top = dispatch_not_seen_counts.most_common(1)[0][0] if dispatch_not_seen_counts else ""
    dispatch_not_seen_top_ratio = (dispatch_not_seen_counts.most_common(1)[0][1] / dispatch_total) if (dispatch_not_seen_counts and dispatch_total) else 0.0
    confirm_detector_called_ratio = (dispatch_detector_called / dispatch_total) if dispatch_total else 0.0
    confirm_detector_returned_any_ratio = (dispatch_detector_returned / dispatch_total) if dispatch_total else 0.0
    expected_field_missing_ratio = (dispatch_expected_missing / dispatch_total) if dispatch_total else 0.0
    top_return_none_reason = confirm_return_none_counts.most_common(1)[0][0] if confirm_return_none_counts else ""
    top_return_none_reason_ratio = (
        (confirm_return_none_counts.most_common(1)[0][1] / confirm_detector_rows_total) if (confirm_return_none_counts and confirm_detector_rows_total) else 0.0
    )
    no_pattern_ratio = (confirm_return_none_counts.get("no_pattern", 0) / confirm_detector_rows_total) if confirm_detector_rows_total else 0.0
    insufficient_bars_ratio = (confirm_return_none_counts.get("insufficient_bars", 0) / confirm_detector_rows_total) if confirm_detector_rows_total else 0.0
    ref_missing_ratio = (confirm_return_none_counts.get("ref_missing", 0) / confirm_detector_rows_total) if confirm_detector_rows_total else 0.0
    conflict_side_ratio = (confirm_return_none_counts.get("conflict_side", 0) / confirm_detector_rows_total) if confirm_detector_rows_total else 0.0
    other_unknown_ratio = (confirm_return_none_counts.get("unknown", 0) / confirm_detector_rows_total) if confirm_detector_rows_total else 0.0
    top_miss_component = component_miss_counts.most_common(1)[0][0] if component_miss_counts else ""
    top_miss_component_ratio = (
        (component_miss_counts.most_common(1)[0][1] / pattern_component_rows) if (component_miss_counts and pattern_component_rows) else 0.0
    )
    top_signature = component_signature_counts.most_common(1)[0][0] if component_signature_counts else ""
    top_signature_ratio = (
        (component_signature_counts.most_common(1)[0][1] / pattern_component_rows) if (component_signature_counts and pattern_component_rows) else 0.0
    )
    confirm_anchor_present_ratio = (anchor_present_hits / anchor_present_total) if anchor_present_total else 0.0
    confirm_swing_ref_present_ratio = (swing_present_hits / anchor_present_total) if anchor_present_total else 0.0
    anchor_source_top = anchor_source_counts.most_common(1)[0][0] if anchor_source_counts else ""
    open_exec_ratio_total = (open_executed_total / open_attempt_total) if open_attempt_total else 0.0
    phantom_trades = int(open_executed_total > ready_total)
    verdict = {
        "class": probe_class,
        "called_ratio": (pb_tot - not_called) / pb_tot if pb_tot else 0.0,
        "early_return_ratio": early_ret / pb_tot if pb_tot else 0.0,
        "top_candidate_path": pb_probe_top[0][0] if pb_probe_top else "",
        "top_prereq_fail_code": pb_prereq_top[0][0] if pb_prereq_top else "",
        "top_prereq_fail_ratio": (pb_prereq_top[0][1] / pb_tot) if (pb_tot and pb_prereq_top) else 0.0,
        "top2_candidate_paths": [(p, c / pb_tot) for p, c in top2_paths] if pb_tot else [],
        "top2_prereq_fail_codes": [(p, c / pb_tot) for p, c in top2_prereq] if pb_tot else [],
        "top2_call_gate_codes": [(p, c / pb_tot) for p, c in top2_call_gate] if pb_tot else [],
        "top_no_candidate_stage": (top2_no_cand_stage[0][0], top2_no_cand_stage[0][1] / pb_tot) if (pb_tot and top2_no_cand_stage) else ("", 0.0),
        "top_scan_drop_reason": top_scan_drop[0][0] if top_scan_drop else "",
        "anchor_present_ratio": anchor_ratio,
        "swing_ref_present_ratio": swing_ratio,
        "scan_candidates_found_ratio": scan_found_ratio,
        "scan_candidates_after_threshold_ratio": scan_after_thr_ratio,
        "side_present_ratio": side_present_ratio,
        "fallback_attempted_ratio": fallback_attempted_ratio,
        "fallback_used_ratio": fallback_used_ratio_b2,
        "bias_available_ratio": bias_available_ratio,
        "bias_nonzero_ratio": bias_nonzero_ratio,
        "bias_zero_ratio": bias_zero_ratio,
        "side_fallback_eligible_ratio": side_fallback_eligible_ratio,
        "top_bias_source": top_bias_source[0][0] if top_bias_source else "",
        "top_bias_unavailable_reason": top_bias_unavailable_reason,
        "top_side_fallback_rejected_reason": top_side_fallback_rejected[0][0] if top_side_fallback_rejected else "",
        "conclusion": conclusion,
        "scenario_state_counts_not_called": dict(pullback_not_called_scenario_states),
        "top_side_missing_reason": {
            "reason": side_missing_top[0][0] if side_missing_top else "",
            "ratio": (side_missing_top[0][1] / pullback_side_present_total) if (side_missing_top and pullback_side_present_total) else 0.0,
        },
        "rows": pb_tot,
        "runs": pb_probe_run_ids,
        "bias_ratios_source": bias_ratios_source,
        "top_scan_drop_reason": top_scan_drop_reason,
        "top_scan_drop_reason_ratio": top_scan_drop_reason_ratio,
        "top_scan_drop_stage": top_scan_drop_stage,
        "top_scan_drop_examples": top_scan_drop_examples,
        "fix_b_applied_count": pullback_fix_b_applied_count,
        "primary_candidate_ratio": primary_candidate_ratio,
        "fallback_used_ratio": fallback_used_ratio_b2,
        "fallback_rejected_ratio": fallback_rejected_ratio_b2,
        "top_fallback_reject_reason": top_fallback_reject_reason,
        "confirm_block_ratio": confirm_block_ratio,
        "top_confirm_fail_code": top_confirm_fail_code,
        "top_confirm_missing_reason": top_confirm_missing_reason,
        "confirm_signal_found_ratio": confirm_signal_found_ratio,
        "confirm_signal_too_old_ratio": confirm_signal_too_old_ratio,
        "confirm_conflict_side_ratio": confirm_conflict_side_ratio,
        "confirm_fn_called_ratio": confirm_fn_called_ratio,
        "confirm_pattern_found_ratio": confirm_pattern_found_ratio,
        "top_confirm_exit_reason": top_confirm_exit_reason,
        "top_confirm_exit_examples": top_confirm_exit_examples,
        "side_mismatch_ratio": side_mismatch_ratio,
        "no_data_ratio": no_data_ratio,
        "pullback_passed_but_not_called_ratio": pullback_passed_but_not_called_ratio,
        "top_guard_return_id": top_guard_return_id,
        "top_guard_return_id_ratio": top_guard_return_id_ratio,
        "top_guard_return_stage": top_guard_return_stage,
        "top_guard_return_reason": top_guard_return_reason,
        "top_guard_examples": top_guard_examples,
        "dispatch_not_seen_top1": dispatch_not_seen_top,
        "dispatch_not_seen_top1_ratio": dispatch_not_seen_top_ratio,
        "confirm_detector_called_ratio": confirm_detector_called_ratio,
        "confirm_detector_returned_any_ratio": confirm_detector_returned_any_ratio,
        "expected_field_missing_ratio": expected_field_missing_ratio,
        "ready_count": ready_total,
        "open_attempt_count": open_attempt_total,
        "open_executed_count": open_executed_total,
        "open_exec_ratio": open_exec_ratio_total,
        "phantom_trades": phantom_trades,
    }
    (pack_path / "pullback_probe_verdict.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")

    detector_verdict = {
        "top_return_none_reason": top_return_none_reason,
        "top_return_none_reason_ratio": top_return_none_reason_ratio,
        "no_pattern_ratio": no_pattern_ratio,
        "insufficient_bars_ratio": insufficient_bars_ratio,
        "ref_missing_ratio": ref_missing_ratio,
        "conflict_side_ratio": conflict_side_ratio,
        "other_unknown_ratio": other_unknown_ratio,
        "top_miss_component": top_miss_component,
        "top_miss_ratio": top_miss_component_ratio,
        "top_signature": top_signature,
        "top_signature_ratio": top_signature_ratio,
        "confirm_anchor_present_ratio": confirm_anchor_present_ratio,
        "confirm_swing_ref_present_ratio": confirm_swing_ref_present_ratio,
        "confirm_anchor_source_top1": anchor_source_top,
        "examples_top_reason": confirm_return_examples.get(top_return_none_reason, []) if top_return_none_reason else [],
    }
    (pack_path / "confirm_detector_none_verdict.json").write_text(json.dumps(detector_verdict, ensure_ascii=False, indent=2), encoding="utf-8")

    pattern_verdict = {
        "top_miss_component": top_miss_component,
        "top_miss_ratio": top_miss_component_ratio,
        "top_signature": top_signature,
        "top_signature_ratio": top_signature_ratio,
        "components_top10": rows_pc_for_verdict,
    }
    (pack_path / "confirm_pattern_verdict.json").write_text(json.dumps(pattern_verdict, ensure_ascii=False, indent=2), encoding="utf-8")

    anchor_supply_verdict = {
        "confirm_anchor_present_ratio": confirm_anchor_present_ratio,
        "confirm_swing_ref_present_ratio": confirm_swing_ref_present_ratio,
        "confirm_anchor_source_top1": anchor_source_top,
        "pattern_found_ratio": confirm_pattern_found_ratio,
        "top_miss_component": top_miss_component,
        "other_unknown": other_unknown_ratio,
    }
    (pack_path / "confirm_anchor_supply_verdict.json").write_text(json.dumps(anchor_supply_verdict, ensure_ascii=False, indent=2), encoding="utf-8")

    if pb_probe_top:
        report.append(
            f"PULLBACK PROBE: class={probe_class} top_path={pb_probe_top[0][0]} ({pb_probe_top[0][1]/(pb_tot or 1):.2f}) "
            f"prereq_top={pb_prereq_top[0][0] if pb_prereq_top else 'n/a'}"
        )
        if probe_class == "MIXED":
            report.append(
                f"PULLBACK PROBE MIXED split: paths={top2_paths} prereq={top2_prereq} "
                f"call_gate={top2_call_gate} no_cand_stage={top2_no_cand_stage}"
            )
        if pullback_scan_rows:
            report.append(
                f"SCAN stats: anchor_present_ratio={anchor_ratio:.2f} swing_ref_present_ratio={swing_ratio:.2f} "
                f"candidates_found_ratio={scan_found_ratio:.2f} after_thr_ratio={scan_after_thr_ratio:.2f} "
                f"scan_drop_top={top_scan_drop[0] if top_scan_drop else 'n/a'}"
            )
            report.append(
                f"COVERAGE: side_present={side_present_ratio:.2f} fallback_attempted={fallback_attempted_ratio:.2f} "
                f"fallback_used={fallback_used_ratio_b2:.2f} bias_available={bias_available_ratio:.2f} "
                f"bias_nonzero={bias_nonzero_ratio:.2f} side_fallback_eligible={side_fallback_eligible_ratio:.2f}"
            )
        if pullback_side_missing_reason_counts:
            report.append(
                f"SIDE missing top: {side_missing_top[0][0] if side_missing_top else 'n/a'} "
                f"({(side_missing_top[0][1]/pullback_side_present_total) if (side_missing_top and pullback_side_present_total) else 0:.2f})"
            )
        if pullback_not_called_scenario_states:
            report.append(
                f"NOT_CALLED scenario_state split: {pullback_not_called_scenario_states.most_common(3)}"
            )
    else:
        report.append("PULLBACK PROBE: no probe data")
    report.append(f"BIAS conclusion: {conclusion}")
    report.append("Next allowed action:")
    report.append("  Evaluate loosening the top blocker condition in replay-only (no core change yet).")

    (out_dir / "inspect_entry_report.txt").write_text("\n".join(report), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Inspect entry readiness blockers in replay pack.")
    ap.add_argument("--pack", required=True, help="Path to replay pack folder")
    ap.add_argument("--out", help="Output folder for inspection outputs")
    ap.add_argument("--max_examples", type=int, default=50)
    args = ap.parse_args()

    pack_path = Path(args.pack)
    if not pack_path.exists():
        raise SystemExit(f"pack path not found: {pack_path}")
    out_dir = Path(args.out) if args.out else pack_path / "inspect_entry"
    inspect(pack_path, out_dir, args.max_examples)
    print(f"[ENTRY INSPECT] done. Results in {out_dir}")


if __name__ == "__main__":
    main()
