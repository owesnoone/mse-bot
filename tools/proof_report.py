import csv
import json
import os
import sys
from datetime import datetime


def load_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)


def make_report(run_dir: str) -> dict:
    hb_path = os.path.join(run_dir, "proof_heartbeat.csv")
    ev_path = os.path.join(run_dir, "proof_events.csv")
    err_path = os.path.join(run_dir, "proof_errors.csv")
    hb = load_rows(hb_path)
    ev = load_rows(ev_path)
    err = load_rows(err_path)

    counters = {}
    for row in ev:
        et = row.get("event_type", "")
        counters[et] = counters.get(et, 0) + 1

    blocked_reasons = {}
    for row in ev:
        if row.get("event_type") == "BLOCKED":
            reason = row.get("reason", "")
            blocked_reasons[reason] = blocked_reasons.get(reason, 0) + 1

    started_at = hb[0]["ts_utc"] if hb else ""
    finished_at = hb[-1]["ts_utc"] if hb else ""

    report = {
        "run_dir": run_dir,
        "started_at": started_at,
        "finished_at": finished_at,
        "heartbeats": len(hb),
        "events": counters,
        "blocked_reasons": sorted(blocked_reasons.items(), key=lambda x: x[1], reverse=True),
        "errors_total": max(0, len(err)),
    }
    return report


def main():
    if len(sys.argv) < 2:
        print("Usage: python -m tools.proof_report <proof_run_dir>")
        sys.exit(1)
    run_dir = sys.argv[1]
    rep = make_report(run_dir)
    json_path = os.path.join(run_dir, "proof_report.json")
    txt_path = os.path.join(run_dir, "proof_report.txt")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=2)
    txt = (
        f"PROOF REPORT {run_dir}\n"
        f"started: {rep.get('started_at')}\n"
        f"finished: {rep.get('finished_at')}\n"
        f"heartbeats: {rep.get('heartbeats')}\n"
        f"events: {rep.get('events')}\n"
        f"blocked_top: {rep.get('blocked_reasons')}\n"
        f"errors: {rep.get('errors_total')}"
    )
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(txt)
    print(txt)


if __name__ == "__main__":
    main()
