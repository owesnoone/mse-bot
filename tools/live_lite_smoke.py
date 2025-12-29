#!/usr/bin/env python3
"""
LIVE-LITE SMOKE TEST: Automated validation of LIVE-lite launch sequence.
"""

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Dict, Any

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

def run_command(cmd: List[str], timeout: int = 30) -> tuple[int, str, str]:
    """Run command and return exit code, stdout, stderr."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "Timeout"

def check_config_integrity() -> bool:
    """Step 1: config_integrity --verify"""
    print("Step 1: Checking config integrity...")
    exit_code, stdout, stderr = run_command([
        sys.executable, 'tools/config_integrity.py',
        '--config', 'config.yaml',
        '--verify'
    ])
    if exit_code == 0:
        print("✓ Config integrity OK")
        return True
    else:
        print(f"✗ Config integrity FAIL: {stderr}")
        return False

def check_account_probe() -> bool:
    """Step 2: account_probe"""
    print("Step 2: Running account probe...")
    exit_code, stdout, stderr = run_command([
        sys.executable, 'tools/run_service.py',
        '--config', 'config.yaml',
        '--account_probe'
    ])
    if exit_code == 0 and 'ACCOUNT_PROBE_OK' in stdout:
        print("✓ Account probe OK")
        return True
    else:
        print(f"✗ Account probe FAIL: {stdout} {stderr}")
        return False

def run_live_lite_service(duration_sec: int = 120) -> tuple[bool, str]:
    """Step 3: Run run_service in live_lite mode for duration"""
    print(f"Step 3: Running LIVE-lite service for {duration_sec}s...")
    proc = subprocess.Popen([
        sys.executable, 'tools/run_service.py',
        '--config', 'config.yaml',
        '--live_lite'
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    time.sleep(10)  # Let it start

    # Create pause
    Path('runtime/pause').touch()
    time.sleep(5)
    if not Path('runtime/pause').exists():
        return False, "Pause not created or auto-removed"

    # Remove pause
    Path('runtime/pause').unlink()
    time.sleep(5)
    if Path('runtime/pause').exists():
        return False, "Pause not removed"

    # Wait for service to run
    time.sleep(duration_sec - 20)

    # Kill service
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()

    stdout, stderr = proc.communicate()
    return True, f"Service ran, pause/resume tested"

def check_events() -> tuple[bool, str]:
    """Check events_unified.csv for required events and no duplicates"""
    print("Step 4: Checking events...")
    events_file = Path('logs/events_unified.csv')
    if not events_file.exists():
        return False, "events_unified.csv missing"

    events = {}
    with open(events_file, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            event_type = row.get('event_type', '')
            if event_type in events:
                events[event_type] += 1
            else:
                events[event_type] = 1

    required_events = ['CONFIG_HASH', 'ACCOUNT_SNAPSHOT', 'HEARTBEAT', 'PAUSE', 'RESUME']
    missing = [e for e in required_events if e not in events]
    if missing:
        return False, f"Missing events: {missing}"

    if events.get('OPEN_EXECUTED', 0) > 1:
        return False, f"Duplicate OPEN_EXECUTED: {events['OPEN_EXECUTED']}"

    return True, f"Events OK: {events}"

def run_pre_live_check() -> bool:
    """Step 5: Run pre_live_check"""
    print("Step 5: Running pre-live check...")
    exit_code, stdout, stderr = run_command([
        sys.executable, 'tools/pre_live_check.py',
        '--config', 'config.yaml'
    ])
    if exit_code == 0 and 'GO' in stdout:
        print("✓ Pre-live check GO")
        return True
    else:
        print(f"✗ Pre-live check FAIL: {stdout}")
        return False

def main():
    parser = argparse.ArgumentParser(description='LIVE-Lite Smoke Test')
    parser.add_argument('--duration', type=int, default=120, help='Service run duration')
    args = parser.parse_args()

    results = []
    reasons = []

    # Step 1
    if not check_config_integrity():
        results.append(False)
        reasons.append("config_integrity")

    # Step 2
    if not check_account_probe():
        results.append(False)
        reasons.append("account_probe")

    # Step 3
    success, msg = run_live_lite_service(args.duration)
    if not success:
        results.append(False)
        reasons.append(f"service_run: {msg}")

    # Step 4
    success, msg = check_events()
    if not success:
        results.append(False)
        reasons.append(f"events: {msg}")

    # Step 5
    if not run_pre_live_check():
        results.append(False)
        reasons.append("pre_live_check")

    # Summary
    if all(results):
        print("🎉 LIVE-LITE SMOKE TEST: PASS")
        sys.exit(0)
    else:
        print(f"❌ LIVE-LITE SMOKE TEST: FAIL reasons={','.join(reasons)}")
        sys.exit(1)

if __name__ == '__main__':
    main()