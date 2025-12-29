# tools/regress.py - Regression analysis by epochs from existing runs
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Dict, List

from tools.common_io import safe_read_json, safe_read_csv


def parse_run_id(run_id: str) -> Dict[str, Any]:
    """Parse run_id to extract symbol, epoch, psy."""
    parts = run_id.split("__")
    if len(parts) != 3:
        return {}
    symbol = parts[0]
    date_range = parts[1]
    psy_str = parts[2]
    from_date, to_date = date_range.split("-")
    psy = int(psy_str.replace("psy", ""))

    # Map date ranges to epoch names
    epoch_map = {
        "20231001-20231215": "trend_up",
        "20220801-20221015": "trend_down",
        "20230801-20230930": "flat",
        "20220501-20220715": "chaos",
        "20231216-20240229": "transition",
    }
    epoch = epoch_map.get(date_range, "unknown")

    return {
        "symbol": symbol,
        "epoch": epoch,
        "from_date": from_date,
        "to_date": to_date,
        "psy": psy,
    }


def run_regress(root_dir: str, out_dir: str) -> Dict[str, Any]:
    """Run regression analysis on existing runs."""
    root_path = Path(root_dir)
    if not root_path.exists():
        return {"error": "Root directory not found"}

    runs_data = []
    for run_dir in root_path.glob("*"):
        if not run_dir.is_dir():
            continue

        run_id = run_dir.name
        meta = parse_run_id(run_id)
        if not meta:
            continue

        metrics = safe_read_json(run_dir / "metrics_money.json")
        if not metrics:
            continue

        run_data = {
            "run_id": run_id,
            **meta,
            "trades": metrics.get("trades", 0),
            "winrate_pct": metrics.get("winrate_pct"),
            "avg_r": metrics.get("avg_r"),
            "return_pct": metrics.get("return_pct"),
            "max_dd_pct": metrics.get("max_dd_pct"),
            "profit_factor": metrics.get("profit_factor"),
            "fees_paid_usd": metrics.get("fees_paid_usd"),
        }
        runs_data.append(run_data)

    # Group by symbol, epoch, psy
    summary = {
        "total_runs": len(runs_data),
        "per_symbol": {},
        "per_epoch": {},
        "psy_comparison": {},
    }

    # Per symbol
    from collections import defaultdict
    symbol_data = defaultdict(list)
    for run in runs_data:
        symbol_data[run["symbol"]].append(run)

    for symbol, runs in symbol_data.items():
        summary["per_symbol"][symbol] = {
            "total_runs": len(runs),
            "epochs": {},
            "psy0_avg": {},
            "psy1_avg": {},
        }
        for run in runs:
            epoch = run["epoch"]
            if epoch not in summary["per_symbol"][symbol]["epochs"]:
                summary["per_symbol"][symbol]["epochs"][epoch] = []
            summary["per_symbol"][symbol]["epochs"][epoch].append(run)

        # Calculate averages
        psy0_runs = [r for r in runs if r["psy"] == 0]
        psy1_runs = [r for r in runs if r["psy"] == 1]
        if psy0_runs:
            summary["per_symbol"][symbol]["psy0_avg"] = {
                "avg_return_pct": sum(r["return_pct"] or 0 for r in psy0_runs) / len(psy0_runs),
                "avg_max_dd_pct": sum(r["max_dd_pct"] or 0 for r in psy0_runs) / len(psy0_runs),
                "avg_avg_r": sum(r["avg_r"] or 0 for r in psy0_runs) / len(psy0_runs),
            }
        if psy1_runs:
            summary["per_symbol"][symbol]["psy1_avg"] = {
                "avg_return_pct": sum(r["return_pct"] or 0 for r in psy1_runs) / len(psy1_runs),
                "avg_max_dd_pct": sum(r["max_dd_pct"] or 0 for r in psy1_runs) / len(psy1_runs),
                "avg_avg_r": sum(r["avg_r"] or 0 for r in psy1_runs) / len(psy1_runs),
            }

    # Per epoch
    epoch_data = defaultdict(list)
    for run in runs_data:
        epoch_data[run["epoch"]].append(run)

    for epoch, runs in epoch_data.items():
        summary["per_epoch"][epoch] = {
            "total_runs": len(runs),
            "avg_return_pct": sum(r["return_pct"] or 0 for r in runs) / len(runs),
            "avg_max_dd_pct": sum(r["max_dd_pct"] or 0 for r in runs) / len(runs),
            "avg_avg_r": sum(r["avg_r"] or 0 for r in runs) / len(runs),
            "profitable_runs": sum(1 for r in runs if (r["return_pct"] or 0) > 0),
        }

    # Psy comparison (only for BTC/ETH)
    for symbol in ["BTCUSDT", "ETHUSDT"]:
        if symbol in summary["per_symbol"]:
            psy0 = summary["per_symbol"][symbol].get("psy0_avg", {})
            psy1 = summary["per_symbol"][symbol].get("psy1_avg", {})
            if psy0 and psy1:
                summary["psy_comparison"][symbol] = {
                    "return_delta": psy1.get("avg_return_pct", 0) - psy0.get("avg_return_pct", 0),
                    "dd_delta": psy1.get("avg_max_dd_pct", 0) - psy0.get("avg_max_dd_pct", 0),
                    "expectancy_delta": psy1.get("avg_avg_r", 0) - psy0.get("avg_avg_r", 0),
                }

    # Save results
    os.makedirs(out_dir, exist_ok=True)
    with open(Path(out_dir) / "regress_summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="logs/replay")
    parser.add_argument("--out", default="logs/regress")
    args = parser.parse_args()

    result = run_regress(args.root, args.out)
    print(f"Regression complete: {result}")


if __name__ == "__main__":
    main()
