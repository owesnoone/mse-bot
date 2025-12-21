# tools/edge_report.py
from __future__ import annotations

import csv
import os
from collections import defaultdict
from datetime import datetime
from statistics import mean, median


DECISION_PATH = os.getenv("DECISION_LOG", "logs/decision_log.csv")
OUTCOME_PATH = os.getenv("OUTCOME_LOG", "logs/outcome_log.csv")


def _read_csv(path: str) -> list[dict[str, str]]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _parse_dt(s: str) -> datetime | None:
    try:
        if not s:
            return None
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _bucket_conf(x: float) -> str:
    if x < 55:
        return "<55"
    if x < 60:
        return "55-59"
    if x < 70:
        return "60-69"
    if x < 80:
        return "70-79"
    return "80+"


def _safe_float(s: str) -> float | None:
    try:
        if s is None:
            return None
        ss = str(s).strip()
        if not ss:
            return None
        return float(ss)
    except Exception:
        return None


def main():
    drows = _read_csv(DECISION_PATH)
    orows = _read_csv(OUTCOME_PATH)

    decisions = {}
    for r in drows:
        did = (r.get("decision_id") or "").strip()
        if did:
            decisions[did] = r

    finals = {}
    for r in orows:
        did = (r.get("decision_id") or "").strip()
        status = (r.get("status") or "").strip().upper()
        if did and status in {"TP1", "TP2", "SL", "EXPIRED", "STALE"}:
            finals[did] = r

    print("=== EDGE REPORT ===")
    print(f"Decisions: {len(decisions)}")
    print(f"Finalized outcomes: {len(finals)}")
    if decisions:
        print(f"Finalized rate: {len(finals)/len(decisions)*100:.2f}%")
    print()

    # Frequency per day
    per_day = defaultdict(int)
    for r in decisions.values():
        dt = _parse_dt(r.get("ts_utc", ""))
        if not dt:
            continue
        k = dt.date().isoformat()
        per_day[k] += 1

    if per_day:
        days = sorted(per_day.items(), key=lambda x: x[0])
        print("Decisions per day:")
        for k, v in days:
            print(f"  {k}: {v}")
        print()

    # Status distribution
    dist = defaultdict(int)
    for r in finals.values():
        dist[(r.get("status") or "").strip().upper()] += 1
    if dist:
        print("Final status distribution:")
        for k in sorted(dist.keys()):
            print(f"  {k}: {dist[k]}")
        print()

    # Expectancy by state/conf buckets
    by_state_bucket = defaultdict(list)
    by_symbol_bucket = defaultdict(list)

    for did, o in finals.items():
        d = decisions.get(did)
        if not d:
            continue
        state = (d.get("state") or "").strip().upper()
        sym = (d.get("symbol") or "").strip().upper()
        conf = _safe_float(d.get("confidence_final", ""))
        rm = _safe_float(o.get("r_multiple", ""))
        if conf is None or rm is None:
            continue
        b = _bucket_conf(conf)
        by_state_bucket[(state, b)].append(rm)
        by_symbol_bucket[(sym, b)].append(rm)

    def print_group(title: str, grp: dict):
        if not grp:
            return
        print(title)
        items = sorted(grp.items(), key=lambda x: (x[0][0], x[0][1]))
        for (k1, k2), vals in items:
            print(f"  {k1:12s} {k2:6s}  n={len(vals):4d}  avgR={mean(vals):.3f}  medR={median(vals):.3f}")
        print()

    print_group("Expectancy by STATE x CONF bucket:", by_state_bucket)
    print_group("Expectancy by SYMBOL x CONF bucket:", by_symbol_bucket)

    # MAE/MFE medians (finals only)
    maes = []
    mfes = []
    for o in finals.values():
        mae = _safe_float(o.get("mae_pct", ""))
        mfe = _safe_float(o.get("mfe_pct", ""))
        if mae is not None:
            maes.append(mae)
        if mfe is not None:
            mfes.append(mfe)

    if maes:
        print(f"MAE% median: {median(maes):.3f}")
    if mfes:
        print(f"MFE% median: {median(mfes):.3f}")


if __name__ == "__main__":
    main()
