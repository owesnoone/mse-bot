"""Check a saved MSE account snapshot without connecting to an exchange."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from tools.live_lite_guard import account_state_failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="Path to an account snapshot JSON file.")
    parser.add_argument("--max-age-seconds", type=int, default=120)
    args = parser.parse_args()
    if args.max_age_seconds < 1:
        parser.error("--max-age-seconds must be positive")
    try:
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
        if not isinstance(snapshot, dict):
            raise ValueError("expected a JSON object")
    except (OSError, ValueError) as error:
        parser.error(f"cannot read account snapshot: {error}")

    failures = account_state_failures(snapshot, datetime.now(timezone.utc), args.max_age_seconds)
    print(json.dumps({"status": "blocked" if failures else "passed", "reasons": failures}))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
