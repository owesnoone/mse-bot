# tools/pipeline.py - Full analytics pipeline
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from tools.common_io import safe_write_json


def run_command(cmd: List[str]) -> bool:
    """Run command and return success."""
    try:
        subprocess.check_call(cmd)
        return True
    except subprocess.CalledProcessError:
        return False


def run_pipeline(
    config: str,
    symbols: List[str],
    from_date: str = None,
    to_date: str = None,
    out_root: str = "logs/pipeline",
) -> Dict[str, Any]:
    """Run full pipeline."""
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(out_root) / run_id
    replay_root = out_dir / "replays"
    agg_dir = out_dir / "aggregate"
    policy_dir = out_dir / "policy"
    report_dir = out_dir / "report"

    os.makedirs(replay_root, exist_ok=True)
    os.makedirs(agg_dir, exist_ok=True)
    os.makedirs(policy_dir, exist_ok=True)
    os.makedirs(report_dir, exist_ok=True)

    results = {
        "run_id": run_id,
        "replays": [],
        "aggregate": None,
        "policy": None,
        "report": None,
        "errors": [],
    }

    # Run replays
    for symbol in symbols:
        replay_out = replay_root / f"{symbol.replace('/', '')}"
        cmd = [
            sys.executable, "-m", "tools.replay",
            "--config", config,
            "--symbol", symbol,
        ]
        if from_date:
            cmd.extend(["--from", from_date])
        if to_date:
            cmd.extend(["--to", to_date])
        cmd.extend(["--out", str(replay_out)])

        if run_command(cmd):
            results["replays"].append(str(replay_out))
            # Run breakdown
            breakdown_cmd = [
                sys.executable, "-m", "tools.breakdown",
                "--run", str(replay_out),
            ]
            run_command(breakdown_cmd)
        else:
            results["errors"].append(f"Replay failed for {symbol}")

    # Aggregate
    agg_cmd = [
        sys.executable, "-m", "tools.aggregate",
        "--root", str(replay_root),
        "--out", str(agg_dir),
    ]
    if run_command(agg_cmd):
        results["aggregate"] = str(agg_dir)
    else:
        results["errors"].append("Aggregate failed")

    # Policy
    policy_cmd = [
        sys.executable, "-m", "tools.policy",
        "--agg", str(agg_dir),
        "--out", str(policy_dir),
    ]
    if run_command(policy_cmd):
        results["policy"] = str(policy_dir)
    else:
        results["errors"].append("Policy failed")

    # Report
    report_cmd = [
        sys.executable, "-m", "tools.report",
        "--agg", str(agg_dir),
        "--policy", str(policy_dir),
        "--out", str(report_dir),
    ]
    if run_command(report_cmd):
        results["report"] = str(report_dir)
    else:
        results["errors"].append("Report failed")

    # Save results
    safe_write_json(out_dir / "pipeline_results.json", results)

    print(f"Pipeline complete: {results}")
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--from", dest="from_date")
    parser.add_argument("--to", dest="to_date")
    parser.add_argument("--out", default="logs/pipeline")
    args = parser.parse_args()

    run_pipeline(args.config, args.symbols, args.from_date, args.to_date, args.out)


if __name__ == "__main__":
    main()
<parameter name="filePath">c:\mse_tg_bot\tools\pipeline.py