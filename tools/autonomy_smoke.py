#!/usr/bin/env python3
"""Autonomy Phase 1 smoke test (no trading, no network).

- Initializes AutonomyManager with temp project_dir
- Runs tick() to produce stats_latest.json
- Prints outcome and exits 0 on success
"""
import os
import json
from pathlib import Path
from core.autonomy import AutonomyManager


def main():
    project_dir = Path('.').absolute().as_posix()
    # Ensure runtime exists
    Path('runtime').mkdir(exist_ok=True)
    # Create a tiny ledger if not present (optional)
    # For minimal smoke we allow NO_DATA

    mgr = AutonomyManager(project_dir=project_dir, run_id='SMOKE_RUN', emit_event_fn=lambda e: None)
    mgr.tick()
    out = Path('runtime/stats_latest.json')
    if out.exists():
        data = json.loads(out.read_text())
        state = data.get('state') or data.get('status')
        print(f"Smoke: stats_latest.json present, state={state}")
        return 0
    else:
        print("Smoke: stats_latest.json missing")
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
