from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict


def _load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"file not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # pragma: no cover - defensive
        raise RuntimeError(f"failed to parse json {path}: {e}") from e


def select_fix(verdict: Dict[str, Any]) -> Dict[str, Any]:
    """Return fix decision dict without changing configs/running replays."""
    called_ratio = float(verdict.get("called_ratio") or 0.0)
    early_ratio = float(verdict.get("early_return_ratio") or 0.0)
    top_prereq = ""
    if verdict.get("top_prereq_fail_code"):
        top_prereq = str(verdict["top_prereq_fail_code"])
    top_scan_drop = str(verdict.get("top_scan_drop_reason") or "")
    anchor_ratio = float(verdict.get("anchor_present_ratio") or 0.0)
    swing_ratio = float(verdict.get("swing_ref_present_ratio") or 0.0)
    scan_found_ratio = float(verdict.get("scan_candidates_found_ratio") or 0.0)
    scan_after_thr_ratio = float(verdict.get("scan_candidates_after_threshold_ratio") or 0.0)

    # Default: no change
    selected_fix = "NONE"
    selected_reason = "no_safe_fix_selected"

    # Case A: anchor supply issue
    if anchor_ratio < 0.20 and scan_found_ratio < 0.05:
        selected_fix = "FIX_A_ANCHOR_SUPPLY"
        selected_reason = "anchor_present_ratio_low_and_no_scan_candidates"

    # Case B: candidates exist but thresholds kill all
    elif scan_found_ratio >= 0.10 and scan_after_thr_ratio < 0.05:
        selected_fix = "FIX_B_THRESHOLD_LOOSEN"
        selected_reason = f"candidates_found_but_filtered (drop={top_scan_drop})"

    # Case C (no_side scenario dominates not_called) -> treat as no-op here
    scenario_nc = verdict.get("scenario_state_counts_not_called") or {}
    not_called_ratio = 1.0 - called_ratio if (called_ratio <= 1.0) else 0.0
    if selected_fix == "NONE" and not_called_ratio >= 0.30:
        none_share = 0.0
        try:
            total_nc = sum(scenario_nc.values())
            none_share = (scenario_nc.get("NONE") or scenario_nc.get("none") or 0) / total_nc if total_nc else 0.0
        except Exception:
            none_share = 0.0
        if none_share >= 0.90:
            selected_fix = "NONE"
            selected_reason = "not_called_due_to_scenario_none (expected, no fix)"

    return {
        "selected_fix": selected_fix,
        "reason": selected_reason,
        "metrics": {
            "called_ratio": called_ratio,
            "early_return_ratio": early_ratio,
            "top_prereq_fail_code": top_prereq,
            "top_scan_drop_reason": top_scan_drop,
            "anchor_present_ratio": anchor_ratio,
            "swing_ref_present_ratio": swing_ratio,
            "scan_candidates_found_ratio": scan_found_ratio,
            "scan_candidates_after_threshold_ratio": scan_after_thr_ratio,
            "not_called_ratio": not_called_ratio,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Select minimal pullback fix (no execution).")
    ap.add_argument("--pack_dir", required=True, help="Path to pack directory (contains pullback_probe_verdict.json)")
    ap.add_argument("--out", help="Where to write pullback_fix_decision.json (default: pack_dir)")
    args = ap.parse_args()

    pack_dir = Path(args.pack_dir)
    if not pack_dir.exists():
        raise SystemExit(f"pack_dir not found: {pack_dir}")
    verdict_path = pack_dir / "pullback_probe_verdict.json"
    verdict = _load_json(verdict_path)

    decision = select_fix(verdict)
    out_path = Path(args.out) if args.out else pack_dir
    out_path.mkdir(parents=True, exist_ok=True)
    decision_path = out_path / "pullback_fix_decision.json"
    decision_path.write_text(json.dumps(decision, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"FIX_DECISION selected_fix={decision['selected_fix']} "
        f"reason={decision['reason']} pack_dir={pack_dir}"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # pragma: no cover - fail fast
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
