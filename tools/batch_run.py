# tools/batch_run.py - Batch run MSE analysis for multiple symbols/epochs/psy modes
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import List

# Epochs definition
EPOCHS = {
    "bull": ("20210101", "20210430"),  # Bull run
    "bear": ("20220501", "20220831"),  # Bear market
    "flat": ("20220901", "20221231"),  # Sideways
    "vol": ("20200301", "20200630"),   # High volatility
    "trans": ("20230301", "20230630"), # Transition
}

# Symbols
SYMBOLS_BASE = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
SYMBOLS_PSY = ["BTCUSDT", "ETHUSDT"]  # Only BTC/ETH for psy testing

def run_replay(symbol: str, epoch_key: str, psy: int, config: str) -> bool:
    """Run single replay."""
    from_date, to_date = EPOCHS[epoch_key]
    run_id = f"{symbol}__{from_date}-{to_date}__psy{psy}"
    out_dir = f"logs/replay/{run_id}"

    config_file = "config/replay/config_psy.yaml" if psy == 1 else config

    cmd = [
        sys.executable, "-m", "tools.replay",
        "--config", config_file,
        "--symbol", symbol,
        "--from", from_date,
        "--to", to_date,
        "--out", out_dir,
        "--events",
    ]

    print(f"Running replay: {run_id} with config {config_file}")
    try:
        subprocess.check_call(cmd)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Replay failed for {run_id}: {e}")
        return False

def run_breakdown(run_dir: str) -> bool:
    """Run breakdown on run directory."""
    cmd = [
        sys.executable, "-m", "tools.breakdown",
        "--run", run_dir,
    ]

    print(f"Running breakdown: {run_dir}")
    try:
        subprocess.check_call(cmd)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Breakdown failed for {run_dir}: {e}")
        return False

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--skip_replay", action="store_true")
    parser.add_argument("--skip_breakdown", action="store_true")
    args = parser.parse_args()

    total_runs = 0
    success_runs = 0

    # Base runs: all symbols, all epochs, psy=0
    for symbol in SYMBOLS_BASE:
        for epoch_key in EPOCHS:
            total_runs += 1
            if not args.skip_replay:
                if run_replay(symbol, epoch_key, 0, args.config):
                    success_runs += 1
                else:
                    continue

            run_dir = f"logs/replay/{symbol}__{EPOCHS[epoch_key][0]}-{EPOCHS[epoch_key][1]}__psy0"
            if not args.skip_breakdown:
                run_breakdown(run_dir)

    # Psy runs: BTC/ETH, all epochs, psy=1
    for symbol in SYMBOLS_PSY:
        for epoch_key in EPOCHS:
            total_runs += 1
            if not args.skip_replay:
                if run_replay(symbol, epoch_key, 1, args.config):
                    success_runs += 1
                else:
                    continue

            run_dir = f"logs/replay/{symbol}__{EPOCHS[epoch_key][0]}-{EPOCHS[epoch_key][1]}__psy1"
            if not args.skip_breakdown:
                run_breakdown(run_dir)

    print(f"Batch complete: {success_runs}/{total_runs} runs successful")

if __name__ == "__main__":
    main()