# tools/regress.py (NEW FILE)
from __future__ import annotations

import os, sys, argparse, json, subprocess
from datetime import datetime, timezone
from typing import Any, Dict, List

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    cfg = yaml.safe_load(open(args.config, "r", encoding="utf-8"))
    reg = cfg.get("regress", {}) or {}
    epochs = reg.get("epochs") or []

    if not epochs:
        epochs = [
            {"name": "mixed_2023_2024", "from": "2023-01-01", "to": "2024-12-31"},
            {"name": "chop_2022", "from": "2022-01-01", "to": "2022-12-31"},
            {"name": "trend_2020_2021", "from": "2020-01-01", "to": "2021-12-31"},
        ]

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = args.out or os.path.join("logs", "regress", run_id)
    os.makedirs(out_dir, exist_ok=True)

    results: List[Dict[str, Any]] = []
    for ep in epochs:
        name = str(ep.get("name") or "epoch")
        date_from = str(ep.get("from"))
        date_to = str(ep.get("to"))
        ep_out = os.path.join(out_dir, name)
        os.makedirs(ep_out, exist_ok=True)

        cmd = [
            sys.executable, os.path.join(ROOT, "tools", "replay.py"),
            "--config", args.config,
            "--symbol", args.symbol,
            "--from", date_from,
            "--to", date_to,
            "--out", ep_out,
        ]
        print("RUN:", " ".join(cmd))
        subprocess.check_call(cmd)

        metrics_path = os.path.join(ep_out, "metrics_money.json")
        if os.path.exists(metrics_path):
            with open(metrics_path, "r", encoding="utf-8") as f:
                m = json.load(f)
        else:
            m = {}

        results.append({
            "name": name,
            "from": date_from,
            "to": date_to,
            "trades": m.get("trades"),
            "winrate": m.get("winrate"),
            "expectancy_r": m.get("expectancy_r"),
            "equity_end_usd": m.get("equity_end_usd"),
            "max_dd_pct": m.get("max_dd_pct"),
            "profit_factor": m.get("profit_factor"),
            "fees_paid_usd": m.get("fees_paid_usd"),
        })

    with open(os.path.join(out_dir, "regress_summary.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print("\nSUMMARY:")
    for r in results:
        print(
            f"- {r['name']}: trades={r['trades']} WR={r['winrate']} E={r['expectancy_r']} "
            f"end={r['equity_end_usd']} maxDD%={r['max_dd_pct']} PF={r['profit_factor']}"
        )

    print(f"\nOK: {out_dir}")

if __name__ == "__main__":
    main()
