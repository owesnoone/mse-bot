# tools/aggregate.py - Aggregate analytics from replay runs
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

from tools.common_io import (
    list_run_dirs,
    safe_read_json,
    safe_read_csv,
    safe_write_json,
    safe_write_csv,
    normalize_metrics,
    extract_run_metadata,
)


def aggregate_runs(
    root: str,
    out_dir: str,
    pattern: str = "*",
    min_trades: int = 10,
    strict: bool = False,
) -> Dict[str, Any]:
    """Aggregate data from all runs in root directory."""
    runs = list_run_dirs(root, pattern)
    if not runs:
        return {"error": "No runs found"}

    runs_data = []
    summary = {
        "total_runs": len(runs),
        "processed_runs": 0,
        "skipped_runs": 0,
        "reasons": {},
        "total_trades": 0,
        "warnings": [],
    }

    for run_dir in runs:
        run_meta = extract_run_metadata(run_dir)
        run_id = run_meta["run_id"]

        # Read metrics_money.json
        metrics_path = run_dir / "metrics_money.json"
        metrics = safe_read_json(metrics_path)
        if not metrics:
            if strict:
                summary["reasons"][run_id] = "missing metrics_money.json"
                summary["skipped_runs"] += 1
                continue
            else:
                summary["warnings"].append(f"Missing metrics for {run_id}")
                metrics = {}

        normalized = normalize_metrics(metrics)
        trades = normalized.get("trades", 0) or 0

        sample_flag = "OK"
        if trades < min_trades:
            sample_flag = "LOW_SAMPLE"

        run_data = {
            "run_id": run_id,
            "symbol": run_meta["symbol"],
            "from_utc": run_meta["from_utc"],
            "to_utc": run_meta["to_utc"],
            "trades": trades,
            "winrate_pct": normalized.get("winrate_pct"),
            "avg_r": normalized.get("avg_r"),
            "expectancy_r": normalized.get("expectancy_r"),
            "return_pct": normalized.get("return_pct"),
            "max_dd_pct": normalized.get("max_dd_pct"),
            "profit_factor": normalized.get("profit_factor"),
            "fees_paid_usd": normalized.get("fees_paid_usd"),
            "sample_flag": sample_flag,
        }
        runs_data.append(run_data)
        summary["processed_runs"] += 1
        summary["total_trades"] += trades

        # Optional: breakdown_summary.json
        breakdown = safe_read_json(run_dir / "breakdown_summary.json")
        if breakdown:
            # Could aggregate breakdown data here
            pass

    # Create DataFrames
    runs_df = pd.DataFrame(runs_data)

    # runs_index.csv
    safe_write_csv(Path(out_dir) / "runs_index.csv", runs_df)

    # summary_by_symbol.csv
    if "symbol" in runs_df.columns:
        symbol_summary = runs_df.groupby("symbol").agg({
            "run_id": "count",
            "trades": "sum",
            "return_pct": ["mean", "median"],
            "max_dd_pct": "mean",
            "avg_r": "mean",
        }).reset_index()
        symbol_summary.columns = ["symbol", "runs_count", "trades_total", "avg_return_pct", "median_return_pct", "avg_max_dd_pct", "avg_avg_r"]
        # Fill NaN values
        symbol_summary = symbol_summary.fillna(0)
        # Simple stability score
        symbol_summary["stability_score"] = 50  # Placeholder
        safe_write_csv(Path(out_dir) / "summary_by_symbol.csv", symbol_summary)

    # Placeholder for other summaries
    # summary_by_period.csv, summary_by_marketstate.csv, etc.
    # For now, create empty or minimal

    # top_setups.json and bad_setups.json
    top_setups = []  # Placeholder
    bad_setups = []  # Placeholder
    safe_write_json(Path(out_dir) / "top_setups.json", top_setups)
    safe_write_json(Path(out_dir) / "bad_setups.json", bad_setups)

    # aggregate_summary.json
    safe_write_json(Path(out_dir) / "aggregate_summary.json", summary)

    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="logs/replay")
    parser.add_argument("--out", required=True)
    parser.add_argument("--pattern", default="*")
    parser.add_argument("--min_trades", type=int, default=10)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    os.makedirs(args.out, exist_ok=True)
    result = aggregate_runs(args.root, args.out, args.pattern, args.min_trades, args.strict)
    print(f"Aggregation complete: {result}")


if __name__ == "__main__":
    main()