from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple


STAGE_ORDER = [
    "scenario_none",
    "scenario_building",
    "scenario_confirmed",
    "entry_not_ready",
    "entry_ready",
    "do_nothing",
]


def _load_rows(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        sample = f.readline()
        if not sample:
            return []
        f.seek(0)
        reader = csv.reader(f)
        base_header = next(reader)
        rows_raw = [list(r) for r in reader if any(r)]

    extras_len = 0
    for r in rows_raw:
        extras_len = max(extras_len, len(r) - len(base_header))
    expected_extras = [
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
    extras = expected_extras[:extras_len] if extras_len else []
    header = base_header + extras

    rows: List[Dict[str, Any]] = []
    for orig in rows_raw:
        row = orig[: len(base_header)]
        extra_vals = orig[len(base_header) :]
        row += [""] * (len(header) - len(row))
        # Map tail values into expected extras (align from start of extras list)
        for idx, val in enumerate(extra_vals[: len(extras)]):
            row[len(base_header) + idx] = val
        # Additional safeguard: if we still have more tail values, map the last elements to known fields.
        if extra_vals:
            tail = extra_vals
            if len(extras) >= 1:
                row[-1] = tail[-1]
            if len(extras) >= 4:
                row[len(base_header) + 0] = tail[0] if len(tail) > 0 else row[len(base_header) + 0]
                if len(extras) > 1 and len(tail) > 1:
                    row[len(base_header) + 1] = tail[1]
                if len(extras) > 2 and len(tail) > 2:
                    row[len(base_header) + 2] = tail[2]
                if len(extras) > 3 and len(tail) > 3:
                    row[len(base_header) + 3] = tail[3]
        rows.append(dict(zip(header, row)))
    return rows


def _stage_from_row(row: Dict[str, Any]) -> str:
    decision_source = (
        row.get("decision_source")
        or row.get("decision_source_extra")
        or ""
    ).lower()
    scenario_state = (
        row.get("scenario_state")
        or row.get("scenario_state_extra")
        or row.get("state")
        or ""
    ).upper()
    entry_raw = (row.get("entry_raw") or "").upper()
    decision_action = (row.get("decision_action") or "").upper()

    if decision_source == "scenario_none":
        return "scenario_none"
    if decision_source == "entry_not_ready":
        return "entry_not_ready"
    if decision_source == "no_data":
        return "do_nothing"
    if scenario_state in ("NONE", ""):
        return "scenario_none"
    if scenario_state in ("BUILDING", "WEAK", "FORMING"):
        return "scenario_building"
    if scenario_state in ("ACTIVE", "CONFIRMED", "STRONG"):
        return "scenario_confirmed"
    if entry_raw in ("READY", "WAIT"):
        return "entry_ready"
    if decision_action in ("DO_NOTHING", "NONE", ""):
        return "do_nothing"
    return "entry_not_ready"


def _reason_bucket(row: Dict[str, Any]) -> str:
    htf = (row.get("htf_state") or row.get("market_state") or "").lower()
    decision_source = (
        row.get("decision_source")
        or row.get("decision_source_extra")
        or ""
    ).lower()
    scenario_reason = (row.get("scenario_reason") or "").lower()
    gate_reasons = (row.get("gate_reasons") or row.get("block_reasons") or "").lower()
    notes = (row.get("notes") or "").lower()

    if decision_source == "no_data" or "warmup" in notes or "missing" in scenario_reason:
        return "warmup_or_data_gap"
    if "range" in htf:
        return "htf_gate_range"
    if "conflict" in scenario_reason or "structure" in scenario_reason:
        return "structure_conflict"
    if "impulse" in scenario_reason or "momentum" in scenario_reason:
        return "insufficient_impulse"
    if "vol" in scenario_reason or "vol" in gate_reasons:
        return "volatility_block"
    return "other_unknown"


def _count_and_ratio(counter: Counter, total: int) -> List[Tuple[str, int, float]]:
    out = []
    for key, cnt in counter.items():
        ratio = (cnt / total) if total else 0
        out.append((key, cnt, ratio))
    return sorted(out, key=lambda x: x[1], reverse=True)


def _write_csv(path: Path, headers: List[str], rows: Iterable[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def inspect_pack(pack_path: Path, out_dir: Path, max_examples: int = 50) -> None:
    runs = [
        p
        for p in pack_path.iterdir()
        if p.is_dir()
        and not p.name.startswith("focused_full")
        and (
            (p / "why_not.csv").exists()
            or (p / "decision_log.csv").exists()
            or (p / "replay_summary.json").exists()
        )
        and p.name != "inspect"
    ]
    stage_rows: List[Dict[str, Any]] = []
    none_reason_rows: List[Dict[str, Any]] = []
    example_rows: List[Dict[str, Any]] = []
    overall_stage = Counter()
    overall_none_reasons = Counter()
    run_none_ratio: List[Tuple[str, float]] = []

    for run_dir in runs:
        summary_path = run_dir / "replay_summary.json"
        replay_summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
        window_name = Path(run_dir).name
        symbol = replay_summary.get("symbol") or ""

        why_not_path = run_dir / "why_not.csv"
        rows = _load_rows(why_not_path)
        if not rows:
            # fallback to decision_log.csv
            rows = _load_rows(run_dir / "decision_log.csv")

        total_rows = len(rows)
        if total_rows == 0:
            continue

        stage_counter = Counter()
        none_reason_counter = Counter()
        scenario_none_count = 0
        for r in rows:
            stage = _stage_from_row(r)
            stage_counter[stage] += 1
            if stage == "scenario_none":
                scenario_none_count += 1
                bucket = _reason_bucket(r)
                none_reason_counter[bucket] += 1
                if len(example_rows) < max_examples:
                    example_rows.append(
                        {
                            "ts_utc": r.get("ts_utc", ""),
                            "symbol": r.get("symbol", symbol),
                            "window": window_name,
                            "htf_state": r.get("htf_state") or r.get("market_state") or "",
                            "confidence_base": r.get("confidence_base") or "",
                            "confidence_final": r.get("confidence_final") or "",
                            "conf_drivers": r.get("conf_drivers") or "",
                            "entry_state": r.get("entry_raw") or "",
                            "policy_id": r.get("policy_id") or "",
                        }
                    )

        # stage breakdown for this run
        stage_rows.extend(
            {
                "run_id": replay_summary.get("run_id", ""),
                "window": window_name,
                "symbol": symbol,
                "stage": st,
                "count": cnt,
                "ratio": (cnt / total_rows) if total_rows else 0,
            }
            for st, cnt in stage_counter.items()
        )
        none_total = scenario_none_count or 1  # avoid zero division below
        none_reason_rows.extend(
            {
                "run_id": replay_summary.get("run_id", ""),
                "window": window_name,
                "symbol": symbol,
                "reason_bucket": rb,
                "count": cnt,
                "ratio": (cnt / scenario_none_count) if scenario_none_count else 0,
            }
            for rb, cnt in none_reason_counter.items()
        )

        overall_stage.update(stage_counter)
        overall_none_reasons.update(none_reason_counter)
        run_none_ratio.append((window_name, scenario_none_count / total_rows if total_rows else 0))

    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(
        out_dir / "scenario_stage_breakdown.csv",
        ["run_id", "window", "symbol", "stage", "count", "ratio"],
        stage_rows,
    )
    _write_csv(
        out_dir / "scenario_none_reasons.csv",
        ["run_id", "window", "symbol", "reason_bucket", "count", "ratio"],
        none_reason_rows,
    )
    _write_csv(
        out_dir / "scenario_none_examples.csv",
        ["ts_utc", "symbol", "window", "htf_state", "confidence_base", "confidence_final", "conf_drivers", "entry_state", "policy_id"],
        example_rows[:max_examples],
    )

    # Report
    report_lines: List[str] = []
    total_rows = sum(overall_stage.values())
    top_stage = overall_stage.most_common(1)
    top_stage_str = f"{top_stage[0][0]} ({top_stage[0][1]/total_rows:.2f})" if top_stage else "n/a"
    top_reason = overall_none_reasons.most_common(1)
    top_reason_str = f"{top_reason[0][0]} ({top_reason[0][1]})" if top_reason else "n/a"
    worst_runs = sorted(run_none_ratio, key=lambda x: x[1], reverse=True)[:3]

    report_lines.append(f"INSPECT: runs={len(runs)}, rows_total={total_rows}")
    report_lines.append(f"Top failure stage: {top_stage_str}")
    report_lines.append(f"Top scenario_none reason: {top_reason_str}")
    if worst_runs:
        report_lines.append("Worst scenario_none ratio runs:")
        for w, r in worst_runs:
            report_lines.append(f"  {w}: {r:.3f}")
    report_lines.append("Next probe suggestion:")
    if top_stage and top_stage[0][0] == "scenario_none":
        report_lines.append("  Scenario stage dominates -> inspect reason_bucket top and HTF gate.")
    elif top_stage and top_stage[0][0] == "entry_not_ready":
        report_lines.append("  Entry readiness dominates -> log entry conditions/thresholds.")
    else:
        report_lines.append("  Mixed blockers -> slice by window/symbol for targeted probes.")

    (out_dir / "inspect_report.txt").write_text("\n".join(report_lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect scenario/entry blockers in replay pack.")
    parser.add_argument("--pack", required=True, help="Path to replay pack folder (e.g., logs/replay_pack/pack_xxx)")
    parser.add_argument("--out", help="Output folder for inspection results")
    parser.add_argument("--max_examples", type=int, default=50)
    args = parser.parse_args()

    pack_path = Path(args.pack)
    if not pack_path.exists():
        raise SystemExit(f"pack path not found: {pack_path}")
    out_dir = Path(args.out) if args.out else (pack_path / "inspect")
    inspect_pack(pack_path, out_dir, max_examples=args.max_examples)
    print(f"[INSPECT] done. Results in {out_dir}")


if __name__ == "__main__":
    main()
