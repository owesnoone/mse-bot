from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml
import hashlib
from tg.tg_notify import TGNotifier


def collect_pack_audits(pack_dir: Path) -> List[Dict[str, Any]]:
    """Collect all replay_audit.json from sub-runs."""
    audits = []
    for run_dir in pack_dir.iterdir():
        if run_dir.is_dir():
            audit_file = run_dir / 'replay_audit.json'
            if audit_file.exists():
                try:
                    with open(audit_file, 'r') as f:
                        audit = json.load(f)
                        audit['run_dir'] = str(run_dir)
                        audits.append(audit)
                except Exception as e:
                    print(f"Warning: failed to load audit from {audit_file}: {e}")
    return audits


def summarize_pack_audits(audits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Summarize pack audits."""
    if not audits:
        return {"verdict": "NO_RUNS", "runs_total": 0, "go_count": 0, "no_go_count": 0, "insuff_count": 0}

    total = len(audits)
    go_count = sum(1 for a in audits if a['verdict'] == 'GO')
    no_go_count = sum(1 for a in audits if a['verdict'] == 'NO_GO')
    insuff_count = sum(1 for a in audits if a['verdict'] in ['INSUFFICIENT_SAMPLE', 'NO_DATA_EXECUTED'])

    # Overall verdict
    if go_count > no_go_count and go_count > insuff_count:
        verdict = "PACK_GO"
    elif no_go_count > go_count:
        verdict = "PACK_NO_GO"
    else:
        verdict = "PACK_MIXED"

    # Best/worst
    valid_audits = [a for a in audits if a['verdict'] in ['GO', 'NO_GO']]
    best_run = max(valid_audits, key=lambda x: x.get('total_return_pct', 0)) if valid_audits else None
    worst_dd_run = max(valid_audits, key=lambda x: x.get('max_dd_pct', 0)) if valid_audits else None

    # Top fail reasons
    fail_reasons = []
    for a in audits:
        if a['verdict'] == 'NO_GO':
            fail_reasons.extend(a.get('fail_reasons', []))
    top_fails = Counter(fail_reasons).most_common(3)

    return {
        "verdict": verdict,
        "runs_total": total,
        "go_count": go_count,
        "no_go_count": no_go_count,
        "insuff_count": insuff_count,
        "best_total_pct": best_run.get('total_return_pct', 0) if best_run else 0,
        "best_run_id": best_run.get('run_id', '') if best_run else '',
        "worst_dd_pct": worst_dd_run.get('max_dd_pct', 0) if worst_dd_run else 0,
        "worst_dd_run_id": worst_dd_run.get('run_id', '') if worst_dd_run else '',
        "top_fail_reasons": top_fails,
        "generated_ts_utc": datetime.now(timezone.utc).isoformat()
    }


def print_pack_audit_summary(summary: Dict[str, Any]):
    """Print pack audit summary to stdout."""
    print(f"PACK_AUDIT verdict={summary['verdict']} runs={summary['runs_total']} "
          f"GO={summary['go_count']} NO_GO={summary['no_go_count']} INSUFF={summary['insuff_count']} "
          f"best_total={summary.get('best_total_pct', 0):.1f}% best_run={summary.get('best_run_id', '')} "
          f"worst_dd={summary.get('worst_dd_pct', 0):.1f}% worst_run={summary.get('worst_dd_run_id', '')} "
          f"top_fails={','.join([f'{r}({c})' for r,c in summary.get('top_fail_reasons', [])])}")


# Default windows (name, from, to)
WINDOWS: List[Tuple[str, str, str]] = [
    ("BTC_2023_09_01_05", "2023-09-01", "2023-09-05"),
    ("BTC_2023_10_01_20", "2023-10-01", "2023-10-20"),
    ("BTC_2024_02_01_15", "2024-02-01", "2024-02-15"),
    ("ETH_2023_10_01_20", "2023-10-01", "2023-10-20"),
    ("ETH_2024_02_01_15", "2024-02-01", "2024-02-15"),
]

SYMBOLS_DEFAULT = ["BTC/USDT", "ETH/USDT"]


def _utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _load_cfg(path: Path) -> Dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _dump_cfg(cfg: Dict[str, Any], path: Path) -> None:
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _file_sha1(path: Path) -> str:
    h = hashlib.sha1()
    h.update(path.read_bytes())
    return h.hexdigest()


def _load_windows_arg(arg: str | None) -> List[Tuple[str, str, str]]:
    if not arg:
        return WINDOWS
    # If arg is a file path, try to read json/yaml list of windows
    p = Path(arg)
    if p.exists():
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8"))
            # support both {"windows":[...]} and plain list
            if isinstance(data, dict) and "windows" in data:
                data = data.get("windows") or []
            out = []
            for item in data or []:
                if isinstance(item, (list, tuple)) and len(item) >= 3:
                    out.append((str(item[0]), str(item[1]), str(item[2])))
                elif isinstance(item, dict):
                    out.append((str(item.get("name", "")), str(item.get("from", "")), str(item.get("to", ""))))
            if not out:
                raise ValueError("windows list empty")
            return out
        except Exception as e:
            raise SystemExit(f"Failed to load --windows file {arg}: {e}")
    # otherwise treat arg as comma-separated names and filter defaults
    wanted = {n.strip() for n in arg.split(",") if n.strip()}
    selected = [w for w in WINDOWS if w[0] in wanted]
    if not selected:
        raise SystemExit(f"--windows argument '{arg}' produced no matches and no file found; refusing fallback")
    return selected


def _make_run_key(
    *,
    cfg_sha1: str,
    window_name: str,
    symbol: str,
    date_from: str,
    date_to: str,
    policy_mode: str,
    replay_cfg: Dict[str, Any],
) -> str:
    parts = [
        cfg_sha1,
        window_name,
        symbol,
        date_from,
        date_to,
        policy_mode,
        str(replay_cfg.get("auto_open")),
        str(replay_cfg.get("force_paper")),
        str(replay_cfg.get("permissive")),
        str(replay_cfg.get("ignore_policy")),
        replay_cfg.get("override_mode", "PAPER"),
    ]
    raw = "|".join(parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _select_symbols(arg: str | None) -> List[str]:
    if not arg:
        return SYMBOLS_DEFAULT
    return [s.strip() for s in arg.split(",") if s.strip()]


def _apply_replay_overrides(cfg: Dict[str, Any], *, policy_mode: str, permissive: bool) -> Dict[str, Any]:
    out = dict(cfg)
    policy_cfg = out.get("policy", {}) or {}
    policy_cfg["mode"] = policy_mode
    out["policy"] = policy_cfg

    replay_cfg = out.get("replay", {}) or {}
    replay_cfg.update(
        {
            "enabled": True,
            "out_dir": "logs/replay",
            "force_logs": True,
            "summary_enabled": True,
            "force_paper": True,
            "auto_open": True,
            "override_mode": "PAPER",
            "why_not_enabled": True,
            "why_not_log_every_n_bars": replay_cfg.get("why_not_log_every_n_bars", 50),
            "ignore_policy": False,
            "permissive": permissive,
        }
    )
    out["replay"] = replay_cfg
    return out


def _load_run_meta(path: Path) -> Dict[str, Any]:
    meta_path = path / "run_meta.json"
    if not meta_path.exists():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_run_meta(path: Path, meta: Dict[str, Any]) -> None:
    meta_path = path / "run_meta.json"
    existing: Dict[str, Any] = {}
    if meta_path.exists():
        try:
            existing = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    merged = existing.copy()
    merged.update(meta)
    # Ensure run_id is always populated (prefer existing non-empty)
    run_id_val = merged.get("run_id") or existing.get("run_id") or path.name
    merged["run_id"] = run_id_val
    meta_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")


def _run_replay(
    base_cfg_path: Path,
    symbol: str,
    window: Tuple[str, str, str],
    pack_dir: Path,
    policy_mode: str,
    permissive: bool,
    reuse: bool = False,
    cfg_sha1: str = "",
) -> Tuple[Path, bool]:
    cfg = _load_cfg(base_cfg_path)
    cfg_over = _apply_replay_overrides(cfg, policy_mode=policy_mode, permissive=permissive)
    tmp_cfg_path = pack_dir / f"cfg_{symbol.replace('/', '')}_{window[0]}.yaml"
    _dump_cfg(cfg_over, tmp_cfg_path)

    run_out = pack_dir / f"{window[0]}__{symbol.replace('/', '')}"
    if not reuse and run_out.exists():
        # ensure clean run outputs (avoid mixing old logs)
        import shutil
        shutil.rmtree(run_out)
    run_out.mkdir(parents=True, exist_ok=True)

    # run_key for smart reuse
    replay_cfg = cfg_over.get("replay", {}) or {}
    rk = _make_run_key(
        cfg_sha1=cfg_sha1,
        window_name=window[0],
        symbol=symbol,
        date_from=window[1],
        date_to=window[2],
        policy_mode=policy_mode,
        replay_cfg=replay_cfg,
    )
    meta = _load_run_meta(run_out)
    if reuse:
        if meta.get("run_key") == rk:
            print(f"[PACK] reuse summary for {window[0]} {symbol} run_key={rk}")
            return run_out, True
        # backward compatibility: if summary exists and config sha matches, reuse
        summary_path = run_out / "replay_summary.json"
        if summary_path.exists() and meta.get("config_sha1", cfg_sha1) == cfg_sha1:
            print(f"[PACK] reuse summary (no run_key match) for {window[0]} {symbol}")
            return run_out, True

    cmd = [
        sys.executable,
        "-m",
        "tools.replay",
        "--config",
        str(tmp_cfg_path),
        "--symbol",
        symbol,
        "--from",
        window[1],
        "--to",
        window[2],
        "--out",
        str(run_out),
    ]
    if args.audit:
        cmd.extend(["--audit"])
    print(f"[PACK] running: {' '.join(cmd)}")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"[PACK] replay failed for {window[0]} {symbol}: {res.stderr}")
    else:
        if res.stdout:
            print(res.stdout.strip())
    # write meta
    entry_params = cfg_over.get("entry", {}) or {}
    _write_run_meta(
        run_out,
        {
            "run_id": window[0],
            "run_key": rk,
            "symbol": symbol,
            "from": window[1],
            "to": window[2],
            "policy_mode": policy_mode,
            "config_sha1": cfg_sha1,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "entry_params": entry_params,
        },
    )
    return run_out, False


def _extract_summary(run_dir: Path) -> Dict[str, Any]:
    summary_path = run_dir / "replay_summary.json"
    if not summary_path.exists():
        return {}
    try:
        return json.loads(summary_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _pullback_probe_stats(run_dir: Path) -> Dict[str, Any]:
    path = run_dir / "pullback_probe.csv"
    if not path.exists():
        return {
            "pb_probe_called_ratio": 0.0,
            "pb_probe_early_return_ratio": 0.0,
            "pb_probe_top_prereq_fail": "",
            "pb_probe_top_prereq_fail_ratio": 0.0,
        }
    try:
        with path.open(encoding="utf-8") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
    except Exception:
        rows = []
    total = len(rows)
    if total == 0:
        return {
            "pb_probe_called_ratio": 0.0,
            "pb_probe_early_return_ratio": 0.0,
            "pb_probe_top_prereq_fail": "",
            "pb_probe_top_prereq_fail_ratio": 0.0,
        }
    path_counts = Counter()
    prereq_counts = Counter()
    for r in rows:
        cp = (r.get("candidate_path") or "").strip().lower()
        if cp:
            path_counts[cp] += 1
        pf = (r.get("prereq_fail_code") or "").strip().lower()
        if pf:
            prereq_counts[pf] += 1
    called = total - path_counts.get("not_called", 0)
    early = path_counts.get("early_return", 0)
    top_prereq = prereq_counts.most_common(1)
    top_pf = top_prereq[0][0] if top_prereq else ""
    top_pf_ratio = (top_prereq[0][1] / total) if top_prereq else 0.0
    return {
        "pb_probe_called_ratio": called / total if total else 0.0,
        "pb_probe_early_return_ratio": early / total if total else 0.0,
        "pb_probe_top_prereq_fail": top_pf,
        "pb_probe_top_prereq_fail_ratio": top_pf_ratio,
    }


def _pullback_probe_counts(run_dir: Path) -> tuple[Counter, Counter]:
    """
    Returns (path_counts, prereq_counts) for pullback probe.
    """
    path = run_dir / "pullback_probe.csv"
    path_counts: Counter = Counter()
    prereq_counts: Counter = Counter()
    if not path.exists():
        return path_counts, prereq_counts
    try:
        with path.open(encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for r in reader:
                cp = (r.get("candidate_path") or "").strip().lower()
                if cp:
                    path_counts[cp] += 1
                pf = (r.get("prereq_fail_code") or "").strip().lower()
                if pf:
                    prereq_counts[pf] += 1
    except Exception:
        return Counter(), Counter()
    return path_counts, prereq_counts


def _first_top(lst: list, key: str, val: str) -> str:
    if not lst:
        return ""
    item = lst[0]
    if isinstance(item, dict):
        return str(item.get(val, ""))
    return str(item)


def _aggregate_overall(runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    agg_htf = Counter()
    agg_src = Counter()
    for r in runs:
        for t in r.get("coverage_top_htf_states", []):
            agg_htf[t.get("state", "")] += t.get("count", 0)
        for k, v in r.get("decision_source_counts", {}).items():
            agg_src[k] += v
    return {
        "top_htf_states_overall": agg_htf.most_common(5),
        "top_decision_sources_overall": agg_src.most_common(5),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="Base config path")
    parser.add_argument("--out", default="logs/replay_pack", help="Pack output root")
    parser.add_argument("--symbols", help="Comma-separated symbols (default BTC/USDT,ETH/USDT)")
    parser.add_argument("--windows", help="Comma-separated window names or path to yaml/json list (default all)")
    parser.add_argument("--policy_mode", default="RESEARCH", help="STRICT or RESEARCH for pack runs")
    parser.add_argument("--permissive", action="store_true", help="Use permissive=true for replay runs")
    parser.add_argument("--max_runs", type=int, help="Limit number of runs (for debug)")
    parser.add_argument("--pack_id", help="Optional pack id; default timestamp")
    parser.add_argument("--reuse", action="store_true", help="Reuse existing run_dir if summary exists")
    parser.add_argument("--preset", default="fast", choices=["fast", "full"], help="fast limits windows/symbols to 2x2")
    parser.add_argument("--focus", choices=["best", "worst", "both"], help="Run full replay for selected runs")
    parser.add_argument("--focus_n", type=int, default=1, help="How many best/worst to re-run in full")
    parser.add_argument("--audit", action="store_true", default=True, help="Enable pack audit")
    parser.add_argument("--audit_tg_mode", choices=["none", "run", "pack"], default="pack", help="TG notification mode")
    args = parser.parse_args()

    base_cfg = Path(args.config).absolute()
    cfg = _load_cfg(base_cfg)
    out_root = Path(args.out)
    pack_id = args.pack_id or _utc_now_str()
    pack_dir = out_root / f"pack_{pack_id}"
    pack_dir.mkdir(parents=True, exist_ok=True)

    # Initialize TG notifier
    tg_cfg = cfg.get('telegram', {})
    notifier = TGNotifier(
        token=tg_cfg.get('token'),
        chat_id=tg_cfg.get('chat_id'),
        enabled=bool(tg_cfg.get('token') and tg_cfg.get('chat_id'))
    )

    cfg_sha1 = _file_sha1(base_cfg)

    sel_windows = _load_windows_arg(args.windows)
    sel_symbols = _select_symbols(args.symbols)
    preset = args.preset.lower()
    if preset == "fast":
        sel_windows = sel_windows[:2]
        sel_symbols = sel_symbols[:2]
    planned_runs = len(sel_windows) * len(sel_symbols)
    if args.max_runs is not None:
        planned_runs = min(planned_runs, args.max_runs)
    expected_pairs = []
    for name, date_from, date_to in sel_windows:
        for sym in sel_symbols:
            expected_pairs.append((name, sym, date_from, date_to))
    if args.max_runs is not None:
        expected_pairs = expected_pairs[: args.max_runs]

    run_results = []
    completed_keys = []
    reuse_hits = 0
    reuse_misses = 0
    table_rows: List[Dict[str, Any]] = []
    overall_probe_path_counts: Counter = Counter()
    overall_probe_prereq_counts: Counter = Counter()
    for i, (name, sym, date_from, date_to) in enumerate(expected_pairs, start=1):
        rd, reused = _run_replay(
            base_cfg_path=base_cfg,
            symbol=sym,
            window=(name, date_from, date_to),
            pack_dir=pack_dir,
            policy_mode=args.policy_mode.upper(),
            permissive=args.permissive,
            reuse=args.reuse,
            cfg_sha1=cfg_sha1,
        )
        summary = _extract_summary(rd)
        run_results.append(summary | {"run_dir": str(rd), "window_name": name, "symbol": sym})
        meta = _load_run_meta(rd)
        table_rows.append(
            {
                "run_id": meta.get("run_id", name),
                "symbol": meta.get("symbol", sym),
                "from": meta.get("from", date_from),
                "to": meta.get("to", date_to),
                "ltf_bars_loaded": meta.get("ltf_bars_loaded", 0),
                "window_in_range": meta.get("window_in_range", False),
                "decision_count": meta.get("decision_count", 0),
                "ready_count": meta.get("ready_count", 0),
                "open_executed_count": meta.get("open_executed_count", 0),
                "close_executed_count": meta.get("close_executed_count", 0),
                "verdict_cause": meta.get("verdict_cause", ""),
                "top_blocked_by": meta.get("top_blocked_by", ""),
                "top_risk_reason": meta.get("top_risk_reason", ""),
                "top_timing_reason": meta.get("top_timing_reason", ""),
                "timing_blocked_count": meta.get("timing_blocked_count", 0),
                "timing_relax_enabled": meta.get("timing_relax_enabled", False),
                "timing_relax_mode": meta.get("timing_relax_mode", ""),
                "timing_relax_pct": meta.get("timing_relax_pct", ""),
                "timing_bypass_prob": meta.get("timing_bypass_prob", ""),
                "timing_bypass_used_count": meta.get("timing_bypass_used_count", 0),
                "entry_max_signal_age_bars_base": meta.get("entry_max_signal_age_bars_base", ""),
                "entry_max_signal_age_bars_effective": meta.get("entry_max_signal_age_bars_effective", ""),
                "attempt_to_exec_ratio": meta.get("attempt_to_exec_ratio", 0),
                "ready_to_exec_ratio": meta.get("ready_to_exec_ratio", 0),
                "top_blocked_by_2": meta.get("top_blocked_by_2", ""),
            }
        )
        completed_keys.append((name, sym))
        if reused:
            reuse_hits += 1
        else:
            reuse_misses += 1
        print(f"[PACK] progress {i}/{len(expected_pairs)} done")

    # pack_table.csv
    table_path = pack_dir / "pack_table.csv"
    with table_path.open("w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "run_id",
            "symbol",
            "from",
            "to",
            "ltf_bars_loaded",
            "window_in_range",
            "decision_count",
            "ready_count",
            "open_executed_count",
            "close_executed_count",
            "verdict_cause",
            "top_blocked_by",
            "top_risk_reason",
            "top_timing_reason",
            "timing_blocked_count",
            "timing_relax_enabled",
            "timing_relax_mode",
            "timing_relax_pct",
            "timing_bypass_prob",
            "timing_bypass_used_count",
            "entry_max_signal_age_bars_base",
            "entry_max_signal_age_bars_effective",
            "attempt_to_exec_ratio",
            "ready_to_exec_ratio",
            "top_blocked_by_2",
        ]
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for row in table_rows:
            w.writerow(row)

    top_cause = ""
    cause_counts = Counter([r.get("verdict_cause", "") for r in table_rows if r])
    if cause_counts:
        top_cause = cause_counts.most_common(1)[0][0]
    best_row = None
    best_close = -1
    for r in table_rows:
        ce = r.get("close_executed_count", 0) or 0
        if ce > best_close:
            best_close = ce
            best_row = r
    best_run_id = best_row.get("run_id", "") if best_row else ""
    print(
        f"PACK_VERDICT top_cause={top_cause} | runs={len(table_rows)} | best_close_exec={best_close} | best_run_id={best_run_id}"
    )

    # pack_summary.json
    summary_runs = [r for r in run_results if r]
    agg = _aggregate_overall(summary_runs)
    # helper
    def _safe_float(x):
        try:
            return float(x)
        except Exception:
            return None

    # by symbol/window aggregation + range share
    runs_by_symbol: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {
            "runs_total": 0,
            "runs_with_trades": 0,
            "trades": 0,
            "avg_r_list": [],
            "max_dd_list": [],
            "return_list": [],
            "range_runs": 0,
        }
    )
    runs_by_window: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {
            "runs_total": 0,
            "runs_with_trades": 0,
            "trades": 0,
            "avg_r_list": [],
            "max_dd_list": [],
            "return_list": [],
            "range_runs": 0,
            "htf_top1_counts": Counter(),
        }
    )

    range_runs = 0
    trade_runs_total = 0
    range_dominate_examples = []
    top_policy_overall = Counter()
    top_scenario_overall = Counter()
    top_entry_overall = Counter()

    for r in summary_runs:
        sym = r.get("symbol", "")
        tr = r.get("metrics", {}).get("trades", 0) or 0
        avg_r_val = _safe_float(r.get("metrics", {}).get("avg_r"))
        max_dd_val = _safe_float(r.get("metrics", {}).get("max_dd_pct"))
        ret_val = _safe_float(r.get("metrics", {}).get("return_pct"))
        htf_top = r.get("coverage_top_htf_states", [])
        htf_top_state = htf_top[0].get("state", "") if htf_top else ""
        bars_total = r.get("bars_processed_total", 0) or 0
        htf_top_ratio = (_safe_float(htf_top[0].get("count", 0)) or 0) / bars_total if bars_total and htf_top else 0

        runs_by_symbol[sym]["runs_total"] += 1
        runs_by_symbol[sym]["trades"] += tr
        if tr > 0:
            runs_by_symbol[sym]["runs_with_trades"] += 1
        if avg_r_val is not None:
            runs_by_symbol[sym]["avg_r_list"].append(avg_r_val)
        if max_dd_val is not None:
            runs_by_symbol[sym]["max_dd_list"].append(max_dd_val)
        if ret_val is not None:
            runs_by_symbol[sym]["return_list"].append(ret_val)
        if htf_top_state == "RANGE":
            runs_by_symbol[sym]["range_runs"] += 1

        wname = Path(r.get("run_dir", "")).name
        runs_by_window[wname]["runs_total"] += 1
        runs_by_window[wname]["trades"] += tr
        if tr > 0:
            runs_by_window[wname]["runs_with_trades"] += 1
        if avg_r_val is not None:
            runs_by_window[wname]["avg_r_list"].append(avg_r_val)
        if max_dd_val is not None:
            runs_by_window[wname]["max_dd_list"].append(max_dd_val)
        if ret_val is not None:
            runs_by_window[wname]["return_list"].append(ret_val)
        if htf_top_state == "RANGE":
            runs_by_window[wname]["range_runs"] += 1
        if htf_top_state:
            runs_by_window[wname]["htf_top1_counts"][htf_top_state] += 1

        if tr > 0:
            trade_runs_total += 1
            if htf_top_state == "RANGE":
                range_runs += 1
                if len(range_dominate_examples) < 3:
                    src_top = ""
                    if r.get("decision_source_counts"):
                        src_top = max(r["decision_source_counts"].items(), key=lambda kv: kv[1])[0]
                    range_dominate_examples.append(
                        {
                            "window_name": wname,
                            "symbol": sym,
                            "trades": tr,
                            "htf_top1_ratio": htf_top_ratio,
                            "top_source1": src_top,
                            "avg_r": avg_r_val or 0,
                            "max_dd_pct": max_dd_val or 0,
                            "return_pct": ret_val or 0,
                        }
                    )

        # overall policy/scenario/entry top
        for pr in r.get("policy_top_reasons", []):
            reason = pr.get("reason", "")
            if reason and "allowed" not in reason:
                top_policy_overall[reason] += pr.get("count", 0) or 0
        sc_top = r.get("coverage_top_scenario_states", [])
        if sc_top:
            top_scenario_overall[sc_top[0].get("state", "")] += sc_top[0].get("count", 0) or 0
        en_top = r.get("coverage_top_entry_raw", [])
        if en_top:
            top_entry_overall[en_top[0].get("entry_raw", "")] += en_top[0].get("count", 0) or 0

    runs_by_symbol_out = {}
    for k, v in runs_by_symbol.items():
        runs_by_symbol_out[k] = {
            "runs_total": v["runs_total"],
            "runs_with_trades": v["runs_with_trades"],
            "avg_trades": v["trades"] / v["runs_total"] if v["runs_total"] else 0,
            "avg_r_mean": sum(v["avg_r_list"]) / len(v["avg_r_list"]) if v["avg_r_list"] else 0,
            "max_dd_pct_max": max(v["max_dd_list"]) if v["max_dd_list"] else 0,
            "return_pct_sum": sum(v["return_list"]) if v["return_list"] else 0,
            "share_htf_range": (v["range_runs"] / v["runs_total"]) if v["runs_total"] else 0,
        }

    runs_by_window_out = {}
    for k, v in runs_by_window.items():
        htf_top1 = ""
        if v["htf_top1_counts"]:
            htf_top1 = v["htf_top1_counts"].most_common(1)[0][0]
        runs_by_window_out[k] = {
            "runs": v["runs_total"],
            "runs_with_trades": v["runs_with_trades"],
            "trades_total": v["trades"],
            "avg_trades": v["trades"] / v["runs_total"] if v["runs_total"] else 0,
            "avg_r_mean": sum(v["avg_r_list"]) / len(v["avg_r_list"]) if v["avg_r_list"] else 0,
            "max_dd_pct_max": max(v["max_dd_list"]) if v["max_dd_list"] else 0,
            "return_pct_sum": sum(v["return_list"]) if v["return_list"] else 0,
            "share_htf_range": (v["range_runs"] / v["runs_total"]) if v["runs_total"] else 0,
            "htf_top1": htf_top1,
        }

    share_range_trade_runs = (range_runs / trade_runs_total) if trade_runs_total else 0
    note_range_dominates = share_range_trade_runs >= 0.80

    # focus full runs (based on fast results)
    focused_full_runs: list[dict[str, Any]] = []
    if args.focus:
        focus_mode = args.focus
        focus_n = max(1, args.focus_n or 1)

        def _score(r: Dict[str, Any]) -> float:
            v = _safe_float(r.get("metrics", {}).get("return_pct"))
            if v is None:
                v = _safe_float(r.get("metrics", {}).get("avg_r"))
            return v if v is not None else 0.0

        sorted_runs = sorted([r for r in summary_runs if r], key=_score, reverse=True)
        best_runs = sorted_runs[:focus_n]
        worst_runs = list(reversed(sorted_runs))[:focus_n]
        targets = []
        if focus_mode in ("best", "both"):
            targets.extend([("best", r) for r in best_runs])
        if focus_mode in ("worst", "both"):
            targets.extend([("worst", r) for r in worst_runs])

        focus_dir = pack_dir / "focused_full"
        focus_dir.mkdir(exist_ok=True)
        for t_type, r in targets:
            wname = r.get("window_name") or Path(r.get("run_dir", "")).name
            sym = r.get("symbol", "")
            date_from = r.get("from", "")
            date_to = r.get("to", "")
            rd, _ = _run_replay(
                base_cfg_path=base_cfg,
                symbol=sym,
                window=(wname, date_from, date_to),
                pack_dir=focus_dir,
                policy_mode=args.policy_mode.upper(),
                permissive=args.permissive,
                reuse=False,
                cfg_sha1=cfg_sha1,
            )
            full_summary = _extract_summary(rd)
            fast_ret = _safe_float(r.get("metrics", {}).get("return_pct"))
            full_ret = _safe_float(full_summary.get("metrics", {}).get("return_pct")) if full_summary else None
            focused_full_runs.append(
                {
                    "type": t_type,
                    "window": wname,
                    "symbol": sym,
                    "fast_return_pct": fast_ret,
                    "full_return_pct": full_ret,
                }
            )

    # overall metrics
    overall_avg_r_list = []
    overall_max_dd_list = []
    overall_return_list = []
    for r in summary_runs:
        overall_avg_r_val = _safe_float(r.get("metrics", {}).get("avg_r"))
        overall_max_dd_val = _safe_float(r.get("metrics", {}).get("max_dd_pct"))
        overall_ret_val = _safe_float(r.get("metrics", {}).get("return_pct"))
        if overall_avg_r_val is not None:
            overall_avg_r_list.append(overall_avg_r_val)
        if overall_max_dd_val is not None:
            overall_max_dd_list.append(overall_max_dd_val)
        if overall_ret_val is not None:
            overall_return_list.append(overall_ret_val)

    # range paradox stats
    trades_in_range_runs = 0
    avg_r_range_runs = []
    avg_r_non_range_runs = []
    for r in summary_runs:
        tr = r.get("metrics", {}).get("trades", 0) or 0
        avg_r_val = _safe_float(r.get("metrics", {}).get("avg_r"))
        htf_top = r.get("coverage_top_htf_states", [])
        htf_top_state = htf_top[0].get("state", "") if htf_top else ""
        if htf_top_state == "RANGE":
            trades_in_range_runs += tr
            if avg_r_val is not None:
                avg_r_range_runs.append(avg_r_val)
        else:
            if avg_r_val is not None:
                avg_r_non_range_runs.append(avg_r_val)

    range_trade_paradox = {
        "range_dominates": note_range_dominates,
        "runs_range_top1": range_runs,
        "runs_total": trade_runs_total,
        "trades_in_range_runs": trades_in_range_runs,
        "avg_r_in_range_runs": (sum(avg_r_range_runs) / len(avg_r_range_runs)) if avg_r_range_runs else 0,
        "avg_r_in_non_range_runs": (sum(avg_r_non_range_runs) / len(avg_r_non_range_runs))
        if avg_r_non_range_runs
        else 0,
        "note": "RANGE is top1 in trade runs" if note_range_dominates else "",
    }

    # executed open sanity
    violations = []
    total_opens = 0
    total_trades = 0
    for r in summary_runs:
        trades = r.get("metrics", {}).get("trades", 0) or 0
        opens = r.get("opens_executed_count", 0) or trades
        total_trades += trades
        total_opens += opens
        if trades != opens or trades > opens:
            violations.append(
                {
                    "run_dir": r.get("run_dir", ""),
                    "trades": trades,
                    "opens_executed": opens,
                }
            )
    executed_open_sanity = {
        "opens_executed_total": total_opens,
        "trades_total": total_trades,
        "violations": violations,
    }

    # best/worst runs by return_pct (fallback to avg_r)
    def _score_run(r: Dict[str, Any]) -> float:
        v = _safe_float(r.get("metrics", {}).get("return_pct"))
        if v is None:
            v = _safe_float(r.get("metrics", {}).get("avg_r"))
        return v if v is not None else 0

    sorted_runs = sorted(
        [r for r in summary_runs if r],
        key=lambda r: _score_run(r),
    )
    worst_runs = sorted_runs[:3]
    best_runs = list(reversed(sorted_runs))[:3]

    def _run_brief(r: Dict[str, Any]) -> Dict[str, Any]:
        htf_top = r.get("coverage_top_htf_states", [])
        htf_top_state = htf_top[0].get("state", "") if htf_top else ""
        htf_top_ratio = 0.0
        bars_total = r.get("bars_processed_total", 0) or 0
        if htf_top:
            htf_top_ratio = (_safe_float(htf_top[0].get("count", 0)) or 0) / bars_total if bars_total else 0
        src_top = ""
        if r.get("decision_source_counts"):
            src_top = max(r["decision_source_counts"].items(), key=lambda kv: kv[1])[0]
        pol_reason = ""
        if r.get("policy_top_reasons"):
            pol_reason = r["policy_top_reasons"][0].get("reason", "")
        metrics = r.get("metrics", {}) or {}
        return {
            "window_name": Path(r.get("run_dir", "")).name,
            "symbol": r.get("symbol", ""),
            "trades": metrics.get("trades", 0),
            "htf_top1": htf_top_state,
            "htf_top1_ratio": htf_top_ratio,
            "top_source1": src_top,
            "policy_soft_top1_reason": pol_reason,
            "avg_r": _safe_float(metrics.get("avg_r")) or 0,
            "max_dd_pct": _safe_float(metrics.get("max_dd_pct")) or 0,
            "return_pct": _safe_float(metrics.get("return_pct")) or 0,
        }

    expected_count = len(expected_pairs)
    missing_runs = [f"{w}_{s}" for (w, s, _df, _dt) in expected_pairs if (w, s) not in completed_keys]
    opens_eq_all = len(violations) == 0

    pack_summary = {
        "pack_id": pack_id,
        "runs_total": len(summary_runs),
        "runs_with_trades": sum(1 for r in summary_runs if r.get("metrics", {}).get("trades", 0) > 0),
        "avg_trades_per_run": (
            sum(r.get("metrics", {}).get("trades", 0) for r in summary_runs) / len(summary_runs)
            if summary_runs
            else 0
        ),
        "top_htf_states_overall": agg["top_htf_states_overall"],
        "top_decision_sources_overall": agg["top_decision_sources_overall"],
        "runs_by_symbol": runs_by_symbol_out,
        "runs_by_window": runs_by_window_out,
        "share_htf_range_in_trade_runs": share_range_trade_runs,
        "note_if_range_dominates_trade_runs": note_range_dominates,
        "range_dominance_examples": range_dominate_examples,
        "top_policy_reasons_overall": top_policy_overall.most_common(10),
        "top_scenario_states_overall": top_scenario_overall.most_common(5),
        "top_entry_raw_overall": top_entry_overall.most_common(5),
        "overall_metrics": {
            "avg_r_mean": sum(overall_avg_r_list) / len(overall_avg_r_list) if overall_avg_r_list else 0,
            "max_dd_pct_max": max(overall_max_dd_list) if overall_max_dd_list else 0,
            "return_pct_sum": sum(overall_return_list) if overall_return_list else 0,
        },
        "range_trade_paradox": range_trade_paradox,
        "executed_open_sanity": executed_open_sanity,
        "top_loss_examples": [_run_brief(r) for r in worst_runs],
        "top_gain_examples": [_run_brief(r) for r in best_runs],
        "probe_class_counts": overall_probe_path_counts.most_common(5),
        "probe_top_prereq_overall": overall_probe_prereq_counts.most_common(5),
        "sanity_checks": {
            "runs_expected": expected_count,
            "runs_actual": len(summary_runs),
            "missing_runs": missing_runs,
            "opens_executed_total": total_opens,
            "trades_total": total_trades,
            "opens_eq_trades_everywhere": opens_eq_all,
        },
        "reuse_hits": reuse_hits,
        "reuse_misses": reuse_misses,
        "reuse_hit_ratio": (reuse_hits / expected_count) if expected_count else 0,
        "preset": preset,
        "planned_runs": planned_runs,
        "executed_runs": len(summary_runs),
        "fast_rules": {"max_windows": 2, "max_symbols": 2} if preset == "fast" else {},
    }
    if focused_full_runs:
        pack_summary["focused_full"] = {
            "mode": args.focus,
            "focus_n": args.focus_n,
            "runs": focused_full_runs,
        }
    (pack_dir / "pack_summary.json").write_text(json.dumps(pack_summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # Text report
    report_lines = []
    report_lines.append(f"PACK_ID: {pack_id}")
    report_lines.append(f"runs_total={pack_summary['runs_total']}, runs_with_trades={pack_summary['runs_with_trades']}")
    report_lines.append(
        f"share_htf_range_in_trade_runs={pack_summary['share_htf_range_in_trade_runs']:.4f} "
        f"note_range_dom={pack_summary['note_if_range_dominates_trade_runs']}"
    )
    report_lines.append(f"range_trade_paradox: {pack_summary['range_trade_paradox']}")
    report_lines.append(f"top_decision_sources_overall: {pack_summary['top_decision_sources_overall']}")
    if pack_summary["top_policy_reasons_overall"]:
        report_lines.append(f"top_policy_reasons_overall: {pack_summary['top_policy_reasons_overall']}")
    report_lines.append(f"top_scenario_states_overall: {pack_summary['top_scenario_states_overall']}")
    report_lines.append(f"top_entry_raw_overall: {pack_summary['top_entry_raw_overall']}")
    report_lines.append(f"executed_open_sanity: {pack_summary['executed_open_sanity']}")
    if pack_summary["top_gain_examples"]:
        report_lines.append("Top gain runs:")
        for ex in pack_summary["top_gain_examples"]:
            report_lines.append(f"  {ex}")
    if pack_summary["top_loss_examples"]:
        report_lines.append("Top loss runs:")
        for ex in pack_summary["top_loss_examples"]:
            report_lines.append(f"  {ex}")
    # Next actions (3 bullets)
    dom_blocker = ""
    dom_blocker_share = 0.0
    if pack_summary["top_decision_sources_overall"]:
        total_src = sum(c for _, c in pack_summary["top_decision_sources_overall"])
        dom_blocker = pack_summary["top_decision_sources_overall"][0][0]
        dom_blocker_share = (
            pack_summary["top_decision_sources_overall"][0][1] / total_src if total_src else 0.0
        )
    range_note = (
        f"RANGE share in trade runs={pack_summary['share_htf_range_in_trade_runs']:.2f}"
        f" dom_note={pack_summary['note_if_range_dominates_trade_runs']}"
    )
    best_focus = ""
    if pack_summary["top_gain_examples"]:
        g = pack_summary["top_gain_examples"][0]
        best_focus = f"{g.get('window_name','')} {g.get('symbol','')} trades={g.get('trades',0)} htf={g.get('htf_top1','')}"
    report_lines.append("NEXT ACTIONS:")
    report_lines.append(
        f"1) DOMINANT BLOCKER: {dom_blocker} ({dom_blocker_share:.2f}) -> next: inspect blocker stage"
    )
    report_lines.append(f"2) RANGE DOMINANCE: {range_note} -> check range-trade profitability")
    report_lines.append(f"3) BEST WINDOW/SYMBOL: {best_focus} -> focus further breakdown")
    (pack_dir / "pack_report.txt").write_text("\n".join(report_lines), encoding="utf-8")

    # PACK AUDIT: write canonical artifact to logs/pack_audit_summary.json
    # Run: python3 tools/replay_pack.py --config config/replay/config_replay_edge_accept.yaml --symbols ETH/USDT --preset fast --out_dir logs
    audits = collect_pack_audits(pack_dir)
    pack_audit = summarize_pack_audits(audits)
    
    # Canonical pack audit schema for pre_live_check discovery
    canonical_audit = {
        "verdict": pack_audit.get('verdict', 'AUDIT_ERROR'),
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "pack_run_id": pack_id,
        "pack_table_path": str(pack_table_path) if pack_table_path and pack_table_path.exists() else None,
        "audit_version": 1,
        "metrics": {
            "runs_total": pack_audit.get('runs_total', 0),
            "runs_with_trades": pack_audit.get('runs_with_trades', 0),
            "avg_trades_per_run": pack_audit.get('avg_trades_per_run', 0),
            "go_count": pack_audit.get('go_count', 0),
            "no_go_count": pack_audit.get('no_go_count', 0),
            "best_total_pct": pack_audit.get('best_total_pct', 0),
            "worst_dd_pct": pack_audit.get('worst_dd_pct', 0)
        },
        "reasons": [f"{reason}" for reason, _count in pack_audit.get('top_fail_reasons', [])],
        "config_hash": args.config_hash if hasattr(args, 'config_hash') else "",
        "symbol_scope": args.symbols or []
    }
    
    # Write to logs/pack_audit_summary.json (canonical location for pre_live_check)
    audit_out_dir = Path(args.out_dir) if hasattr(args, 'out_dir') else Path('logs')
    audit_out_dir.mkdir(parents=True, exist_ok=True)
    audit_file = audit_out_dir / 'pack_audit_summary.json'
    # Atomic write: tmp + rename
    tmp_file = audit_file.with_suffix('.json.tmp')
    with open(tmp_file, 'w', encoding='utf-8', newline='') as f:
        json.dump(canonical_audit, f, indent=2, ensure_ascii=False)
    tmp_file.replace(audit_file)
    
    print_pack_audit_summary(pack_audit)
    print(f"PACK_AUDIT_WRITTEN path={audit_file} verdict={canonical_audit['verdict']}")
    
    # Also write full pack_summary.json to pack_dir for reference
    summary_file = pack_dir / 'pack_summary.json'
    with open(summary_file, 'w', encoding='utf-8') as f:
        json.dump(pack_audit, f, indent=2, ensure_ascii=False)

    # TG notification
    if args.audit_tg_mode == "pack" and notifier.enabled:
        tg_msg = f"📦 PACK AUDIT\nruns={pack_summary['runs_total']}\nGO={pack_summary['go_count']} NO_GO={pack_summary['no_go_count']} INSUFF={pack_summary['insuff_count']}\n"
        if pack_summary.get('best_run_id'):
            tg_msg += f"best_total=+{pack_summary['best_total_pct']:.1f}% best_run={pack_summary['best_run_id']}\n"
        if pack_summary.get('worst_dd_run_id'):
            tg_msg += f"worst_dd={pack_summary['worst_dd_pct']:.1f}% worst_run={pack_summary['worst_dd_run_id']}\n"
        top_fails = pack_summary.get('top_fail_reasons', [])
        if top_fails:
            tg_msg += f"top_fail={', '.join([f'{r}({c})' for r,c in top_fails])}"
        notifier.send_alert({"type": "PACK_AUDIT", "verdict": pack_summary['verdict'], "details": tg_msg})

    print(f"[PACK] completed pack_id={pack_id}, dir={pack_dir}")


if __name__ == "__main__":
    main()
