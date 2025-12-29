from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Tuple


def _run_cmd(cmd: list[str]) -> None:
    print("[AB] running:", " ".join(cmd))
    res = subprocess.run(cmd, text=True)
    if res.returncode != 0:
        raise SystemExit(f"command failed: {' '.join(cmd)}")


def _find_run_dir(pack_dir: Path) -> Path | None:
    """Find the single run dir inside a pack (there is only one for A/B)."""
    candidates = []
    for p in pack_dir.iterdir():
        if not p.is_dir():
            continue
        if (p / "decision_log.csv").exists() or (p / "why_not_v2.csv").exists() or (p / "why_not.csv").exists():
            candidates.append(p)
    if len(candidates) == 1:
        return candidates[0]
    return candidates[0] if candidates else None


def _read_meta(run_dir: Path) -> Tuple[int | None, str | None]:
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return None, None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        val = meta.get("entry_params", {}).get("max_signal_age_bars")
        src = "run_meta" if val is not None else None
        return val, src
    except Exception:
        return None, None


def _read_why_not_timing(run_dir: Path) -> Tuple[int | None, int | None, str | None]:
    wn_path = run_dir / "why_not_v2.csv"
    if not wn_path.exists():
        return None, None, None
    try:
        import csv

        with wn_path.open(encoding="utf-8") as f:
            rdr = csv.DictReader(f)
            for row in rdr:
                age = row.get("timing_ref_age_bars")
                limit = row.get("timing_ref_limit_bars")
                ref_name = (row.get("timing_ref_name") or "").strip() or None
                age_i = int(age) if age and str(age).strip() != "" else None
                limit_i = int(limit) if limit and str(limit).strip() != "" else None
                if limit_i is None and age_i is None and not ref_name:
                    continue
                return age_i, limit_i, ref_name
    except Exception:
        return None, None, None
    return None, None, None


def _inspect_result(pack_dir: Path) -> Dict[str, Any]:
    report_path = pack_dir / "inspect_entry" / "inspect_entry_report.txt"
    breakdown_path = pack_dir / "inspect_entry" / "entry_stage_breakdown.csv"
    ready = total = 0
    timing_ratio = 0.0
    other_unknown = 0
    if report_path.exists():
        txt = report_path.read_text(encoding="utf-8").splitlines()
        for line in txt:
            if line.lower().startswith("subreason coverage"):
                # already parsed below
                pass
        # ready/total not in report, read matrix instead
    if breakdown_path.exists():
        import csv

        rows = list(csv.DictReader(breakdown_path.open(encoding="utf-8")))
        total = sum(int(r.get("count", 0) or 0) for r in rows)
        for r in rows:
            reason = (r.get("entry_reason") or "").strip().lower()
            cnt = int(r.get("count", 0) or 0)
            if reason == "timing_window_missed":
                timing_ratio = cnt / total if total else 0.0
            if reason == "other_unknown":
                other_unknown = cnt
    matrix_path = pack_dir / "inspect_entry" / "entry_vs_scenario_matrix.csv"
    if matrix_path.exists():
        import csv

        rows = list(csv.DictReader(matrix_path.open(encoding="utf-8")))
        ready = sum(int(r.get("entry_ready_count", 0) or 0) for r in rows)
        total = sum(
            (int(r.get("entry_ready_count", 0) or 0) + int(r.get("entry_not_ready_count", 0) or 0))
            for r in rows
        )
    return {"ready": ready, "total": total, "timing_ratio": timing_ratio, "other_unknown": other_unknown}


def main() -> None:
    ap = argparse.ArgumentParser(description="A/B runner for entry.max_signal_age_bars (baseline vs tweak)")
    ap.add_argument("--baseline", required=True, help="Baseline config path (no or lower max_signal_age_bars)")
    ap.add_argument("--tweak", required=True, help="Tweak config path (e.g., max_signal_age_bars=16)")
    ap.add_argument("--windows", required=True, help="Windows yaml")
    ap.add_argument("--symbol", default="BTC/USDT")
    ap.add_argument("--out", default="logs/replay_pack")
    ap.add_argument("--policy_mode", default="RESEARCH")
    ap.add_argument("--sanity_only", help="Skip running pack, only compute sanity on existing packs", action="store_true")
    args = ap.parse_args()

    base_pack = f"pack_ab_baseline_{Path(args.windows).stem}"
    tweak_pack = f"pack_ab_tweak_{Path(args.windows).stem}"

    base_pack_dir = Path(args.out) / f"pack_{base_pack}"
    tweak_pack_dir = Path(args.out) / f"pack_{tweak_pack}"

    if not args.sanity_only:
        base_cmd = [
            sys.executable,
            "-m",
            "tools.replay_pack",
            "--config",
            args.baseline,
            "--out",
            args.out,
            "--policy_mode",
            args.policy_mode,
            "--pack_id",
            base_pack,
            "--preset",
            "full",
            "--symbols",
            args.symbol,
            "--windows",
            args.windows,
            "--max_runs",
            "1",
        ]
        tweak_cmd = [
            sys.executable,
            "-m",
            "tools.replay_pack",
            "--config",
            args.tweak,
            "--out",
            args.out,
            "--policy_mode",
            args.policy_mode,
            "--pack_id",
            tweak_pack,
            "--preset",
            "full",
            "--symbols",
            args.symbol,
            "--windows",
            args.windows,
            "--max_runs",
            "1",
        ]

        _run_cmd(base_cmd)
        _run_cmd(tweak_cmd)

    # run inspectors
    _run_cmd([sys.executable, "-m", "tools.inspect_entry_readiness", "--pack", str(base_pack_dir)])
    _run_cmd([sys.executable, "-m", "tools.inspect_entry_readiness", "--pack", str(tweak_pack_dir)])

    # read results
    base_res = _inspect_result(base_pack_dir)
    tweak_res = _inspect_result(tweak_pack_dir)

    # apply sanity
    base_run_dir = _find_run_dir(base_pack_dir)
    tweak_run_dir = _find_run_dir(tweak_pack_dir)
    base_meta_age, base_src = _read_meta(base_run_dir) if base_run_dir else (None, None)
    tweak_meta_age, tweak_src = _read_meta(tweak_run_dir) if tweak_run_dir else (None, None)
    _, tweak_limit, limit_src = _read_why_not_timing(tweak_run_dir) if tweak_run_dir else (None, None, None)

    apply_ok = tweak_meta_age is not None and tweak_limit is not None and str(tweak_meta_age) == str(tweak_limit)

    timing_improved = False
    if base_res["timing_ratio"] > 0:
        timing_improved = (base_res["timing_ratio"] - tweak_res["timing_ratio"]) / base_res["timing_ratio"] >= 0.3
    decision = "REVERT"
    if tweak_res["ready"] > 0 and timing_improved and tweak_res["other_unknown"] == 0 and apply_ok:
        decision = "KEEP"

    ab_decision = {
        "baseline_pack": base_pack,
        "tweak_pack": tweak_pack,
        "param": "entry.max_signal_age_bars",
        "baseline": base_meta_age,
        "tweak": tweak_meta_age,
        "apply": {
            "baseline": {"value": base_meta_age, "source": base_src},
            "tweak": {"value": tweak_meta_age, "source": tweak_src},
            "limit_bars_baseline": {"value": base_meta_age, "source": base_src},
            "limit_bars_tweak": {"value": tweak_limit, "source": limit_src or "why_not_v2"},
        },
        "dod": {
            "ready_gt_0": tweak_res["ready"] > 0,
            "timing_missed_down_30pct": bool(timing_improved),
            "other_unknown_ok": tweak_res["other_unknown"] == 0,
            "apply_sanity_ok": apply_ok,
        },
        "decision": decision,
        "metrics": {
            "baseline": base_res,
            "tweak": tweak_res,
        },
    }
    (tweak_pack_dir / "ab_decision.json").write_text(json.dumps(ab_decision, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[AB] decision:", decision)
    print(json.dumps(ab_decision, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
