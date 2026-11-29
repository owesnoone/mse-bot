"""Run isolated startup guard and equity fallback verification in a temporary directory."""

from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.smoke_runner import smoke_equity_update, smoke_guard


def main() -> None:
    checkout = Path.cwd()
    with TemporaryDirectory(prefix="mse-bot-verify-") as directory:
        os.chdir(directory)
        try:
            snapshot = Path("account-snapshot.json")
            snapshot.write_text(
                json.dumps({
                    "account_id": "primary",
                    "market": "USD-M Futures",
                    "equity": 1000,
                    "free_margin": 900,
                    "positions_count": 0,
                    "open_orders_count": 0,
                    "can_trade": True,
                    "ts_utc": datetime.now(timezone.utc).isoformat(),
                }),
                encoding="utf-8",
            )
            smoke_guard("unused.yaml", "primary", str(snapshot))
            smoke_guard("unused.yaml", "primary")
            smoke_equity_update("unused.yaml")

            with Path("logs/events_unified.csv").open(encoding="utf-8", newline="") as journal:
                events = list(csv.DictReader(journal))
        finally:
            os.chdir(checkout)

    decisions = [
        event for event in events
        if event["event_type"] in {
            "LIVE_LITE_GUARD_OK", "LIVE_LITE_GUARD_FAIL", "EQUITY_UPDATE",
        }
    ]
    expected = ["LIVE_LITE_GUARD_OK", "LIVE_LITE_GUARD_FAIL", "EQUITY_UPDATE"]
    if [event["event_type"] for event in decisions] != expected:
        raise SystemExit("Unexpected startup verification decisions")
    if decisions[-1]["source"] != "FALLBACK":
        raise SystemExit("Expected fallback equity with no persisted account snapshot")

    print("MSE Bot | Startup Guard & Equity Verification")
    for event in decisions:
        detail = event["reason"] or event["source"] or "fresh account snapshot accepted"
        print(f'{event["event_type"]:<22} {detail}')


if __name__ == "__main__":
    main()
