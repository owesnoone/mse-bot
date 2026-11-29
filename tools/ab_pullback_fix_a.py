"""
AB runner for pullback FIX-A (fallback swing supply) in replay research mode.

Usage:
python -m tools.ab_pullback_fix_a \
  --baseline_config config/replay/config_replay_research_baseline.yaml \
  --tweak_config config/replay/config_replay_research.yaml \
  --windows config/windows/windows_2023_10_01_10.yaml \
  --symbols BTC/USDT \
  --out logs/replay_pack \
  --policy_mode RESEARCH \
  --pack_id ab_fix_a_test

This script:
1) Runs replay_pack twice (baseline, tweak) without reuse.
2) Reads pullback scan/probe stats from each pack.
3) Writes pullback_fix_decision.json into the tweak pack dir with KEEP/REVERT decision.
"""

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Dict, Tuple

import pandas as pd


def _pack_dir(out_dir: Path, pack_id: str) -> Path:
    candidates = [out_dir / f"pack_{pack_id}", out_dir / pack_id]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _run_pack(config: Path, out_dir: Path, policy_mode: str, pack_id: str, windows: Path, symbols: str) -> Path:
    pack_dir = _pack_dir(out_dir, pack_id)
    cmd = [
        "python",
        "-m",
        "tools.replay_pack",
        "--config",
        str(config),
        "--out",
        str(out_dir),
        "--policy_mode",
        policy_mode,
        "--pack_id",
        pack_id,
        "--preset",
        "fast",
        "--windows",
        str(windows),
        "--symbols",
        symbols,
    ]
    print(f"[AB] running pack: {' '.join(cmd)}")
    subprocess.check_call(cmd)
    pack_dir = _pack_dir(out_dir, pack_id)
    if not pack_dir.exists():
        raise RuntimeError(f"pack_dir not found after run: {pack_dir}")
    return pack_dir


def _scan_metrics(pack_dir: Path) -> Dict[str, float]:
    run_dirs = [p for p in pack_dir.iterdir() if p.is_dir()]
    if not run_dirs:
        return {}
    run_dir = run_dirs[0]
    scan_path = run_dir / "pullback_scan_stats.csv"
    why_not_path = run_dir / "why_not_v2.csv"
    metrics = {
        "anchor_present_ratio": 0.0,
        "swing_ref_present_ratio": 0.0,
        "scan_candidates_found_ratio": 0.0,
        "missing_pullback_ratio": 0.0,
        "rows": 0,
    }
    if scan_path.exists():
        df = pd.read_csv(scan_path)
        if not df.empty:
            metrics["rows"] = len(df)
            metrics["anchor_present_ratio"] = (df["anchor_present"] > 0).mean()
            metrics["swing_ref_present_ratio"] = (df["swing_ref_present"] > 0).mean()
            metrics["scan_candidates_found_ratio"] = (df["scan_candidates_found"] > 0).mean()
    if why_not_path.exists():
        dfw = pd.read_csv(why_not_path)
        if not dfw.empty:
            metrics["missing_pullback_ratio"] = (dfw.get("entry_blocked_by") == "ltf_pullback_missing").mean()
    return metrics


def decide(baseline: Dict[str, float], tweak: Dict[str, float]) -> Tuple[str, Dict]:
    keep = (
        baseline.get("anchor_present_ratio", 0) == 0
        and tweak.get("anchor_present_ratio", 0) >= 0.20
        and tweak.get("scan_candidates_found_ratio", 0) > 0.05
        and tweak.get("missing_pullback_ratio", 1) <= baseline.get("missing_pullback_ratio", 1) * 0.7
    )
    return ("KEEP" if keep else "REVERT"), {
        "delta_anchor_present": tweak.get("anchor_present_ratio", 0) - baseline.get("anchor_present_ratio", 0),
        "delta_scan_candidates_found": tweak.get("scan_candidates_found_ratio", 0)
        - baseline.get("scan_candidates_found_ratio", 0),
        "delta_missing_pullback": tweak.get("missing_pullback_ratio", 0) - baseline.get("missing_pullback_ratio", 0),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline_config", required=True)
    ap.add_argument("--tweak_config", required=True)
    ap.add_argument("--windows", required=True)
    ap.add_argument("--symbols", default="BTC/USDT")
    ap.add_argument("--out", default="logs/replay_pack")
    ap.add_argument("--policy_mode", default="RESEARCH")
    ap.add_argument("--pack_id", default="ab_fix_a")
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    baseline_id = f"{args.pack_id}_baseline"
    tweak_id = f"{args.pack_id}_tweak"

    base_dir = _run_pack(Path(args.baseline_config), out_dir, args.policy_mode, baseline_id, Path(args.windows), args.symbols)
    tweak_dir = _run_pack(Path(args.tweak_config), out_dir, args.policy_mode, tweak_id, Path(args.windows), args.symbols)

    base_metrics = _scan_metrics(base_dir)
    tweak_metrics = _scan_metrics(tweak_dir)
    if not base_metrics or not tweak_metrics:
        decision = "ERROR"
        delta = {}
    else:
        decision, delta = decide(base_metrics, tweak_metrics)

    decision_payload = {
        "selected_fix": "FIX_A_replay_fallback_swing",
        "keep_or_revert": decision,
        "baseline_pack": str(base_dir),
        "tweak_pack": str(tweak_dir),
        "baseline": base_metrics,
        "tweak": tweak_metrics,
        "delta": delta,
        "error": "metrics_missing" if decision == "ERROR" else "",
    }
    out_path = tweak_dir / "pullback_fix_decision.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(decision_payload, f, ensure_ascii=False, indent=2)
    print(f"[AB] decision={decision} written to {out_path}")


if __name__ == "__main__":
    main()
