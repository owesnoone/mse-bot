#!/usr/bin/env python3
"""
Executed-Stats v1
-----------------
Generates metrics from executed, closed trades only.

Inputs (auto-detected):
- ledger.csv (executed ledger)
- events_unified.csv (optional validation)
- equity_curve.csv (optional for MaxDD)

Outputs:
- reports/executed_stats_v1.json
- reports/executed_stats_v1.txt

Behavior:
- If no data files found → status = NO_DATA with suggestions
- If N_closed = 0 → status = NO_EXECUTED_TRADES_YET
- Else → status = OK and metrics populated
"""
import os
import csv
import json
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, timezone


def _detect_paths(project_dir: str) -> Dict[str, Optional[str]]:
    candidates_ledger = [
        os.path.join(project_dir, 'runtime', 'ledger.csv'),
        os.path.join(project_dir, 'logs', 'ledger.csv'),
        os.path.join(project_dir, 'ledger.csv'),
        os.path.join(project_dir, 'logs', 'executed_ledger.csv'),
        os.path.join(project_dir, 'runtime', 'executed_ledger.csv'),
    ]
    candidates_events = [
        os.path.join(project_dir, 'runtime', 'events_unified.csv'),
        os.path.join(project_dir, 'logs', 'events_unified.csv'),
        os.path.join(project_dir, 'events_unified.csv'),
    ]
    candidates_equity = [
        os.path.join(project_dir, 'runtime', 'equity_curve.csv'),
        os.path.join(project_dir, 'logs', 'equity_curve.csv'),
        os.path.join(project_dir, 'equity_curve.csv'),
    ]

    def first_existing(paths: List[str]) -> Optional[str]:
        for p in paths:
            if os.path.exists(p):
                return p
        return None

    return {
        'ledger': first_existing(candidates_ledger),
        'events': first_existing(candidates_events),
        'equity': first_existing(candidates_equity),
    }


def _is_closed_row(row: Dict[str, str]) -> bool:
    # Consider various fields indicating closure
    values = {k.lower(): (row.get(k) or '').strip().lower() for k in row.keys()}
    # Direct flags
    if values.get('close_executed') in ('1', 'true', 'yes', 'y'): 
        return True
    # Status/outcome
    if values.get('status') in ('closed', 'close_executed'):
        return True
    if values.get('outcome') in ('tp', 'sl', 'expired', 'close_executed', 'closed'):
        return True
    # Presence of close timestamp/id
    if values.get('close_time') or values.get('closed_at'):
        return True
    # If an explicit R is present, assume closed
    for key in ('R', 'r', 'rr', 'pnl_r', 'profit_r'):
        if key in row:
            try:
                float(row[key])
                return True
            except Exception:
                pass
    return False


def _extract_r(row: Dict[str, str]) -> Optional[float]:
    for key in ('R', 'r', 'rr', 'pnl_r', 'profit_r'):
        if key in row:
            try:
                return float(row[key])
            except Exception:
                return None
    return None


def _extract_fee(row: Dict[str, str]) -> float:
    for key in ('fee', 'fees', 'commission'):
        if key in row:
            try:
                return float(row[key])
            except Exception:
                return 0.0
    return 0.0


def _extract_slippage(row: Dict[str, str]) -> float:
    for key in ('slippage',):
        if key in row:
            try:
                return float(row[key])
            except Exception:
                return 0.0
    return 0.0


def _read_ledger(ledger_path: str) -> List[Dict[str, Any]]:
    trades: List[Dict[str, Any]] = []
    with open(ledger_path, newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not _is_closed_row(row):
                continue
            R = _extract_r(row)
            if R is None:
                # Skip if R not available; v1 requires R in ledger
                continue
            trade = {
                'r': R,
                'fee': _extract_fee(row),
                'slippage': _extract_slippage(row),
            }
            trades.append(trade)
    return trades


def _read_equity_curve(equity_path: str) -> Optional[List[float]]:
    try:
        equity: List[float] = []
        with open(equity_path, newline='') as f:
            reader = csv.DictReader(f)
            # Try common column names
            col = None
            if reader.fieldnames:
                for candidate in ('equity', 'balance', 'value'):
                    if candidate in reader.fieldnames:
                        col = candidate
                        break
            for row in reader:
                v = row.get(col) if col else None
                if v is None:
                    # Try first numeric
                    for k in (reader.fieldnames or []):
                        try:
                            v = float(row.get(k))
                            break
                        except Exception:
                            continue
                try:
                    equity.append(float(v))
                except Exception:
                    continue
        return equity if equity else None
    except Exception:
        return None


def _max_drawdown_from_series(series: List[float]) -> float:
    max_peak = float('-inf')
    max_dd = 0.0
    for x in series:
        if x > max_peak:
            max_peak = x
        dd = max_peak - x
        if dd > max_dd:
            max_dd = dd
    return max_dd


def _streaks(rs: List[float]) -> Tuple[int, int]:
    max_win = 0
    max_loss = 0
    cur_win = 0
    cur_loss = 0
    for r in rs:
        if r > 0:
            cur_win += 1
            cur_loss = 0
        elif r < 0:
            cur_loss += 1
            cur_win = 0
        else:
            # zero breaks both streaks
            cur_win = 0
            cur_loss = 0
        if cur_win > max_win:
            max_win = cur_win
        if cur_loss > max_loss:
            max_loss = cur_loss
    return max_win, max_loss


def _summarize(trades: List[Dict[str, Any]], equity_curve: Optional[List[float]]) -> Dict[str, Any]:
    rs = [t['r'] for t in trades]
    n_closed = len(rs)
    if n_closed == 0:
        return {
            'status': 'NO_EXECUTED_TRADES_YET',
            'n_closed': 0,
        }

    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]

    expectancy = sum(rs) / n_closed if n_closed else 0.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss_mag = abs(sum(losses) / len(losses)) if losses else 0.0
    ratio = (avg_win / avg_loss_mag) if avg_loss_mag > 0 else None
    win_rate = (len(wins) / n_closed) if n_closed else 0.0

    # Fees/slippage
    total_fees = sum(t.get('fee', 0.0) for t in trades)
    total_slippage = sum(t.get('slippage', 0.0) for t in trades)

    # MaxDD
    if equity_curve and len(equity_curve) > 1:
        max_dd = _max_drawdown_from_series(equity_curve)
        dd_basis = 'equity_curve'
    else:
        # cumulative R
        cum = []
        s = 0.0
        for r in rs:
            s += r
            cum.append(s)
        max_dd = _max_drawdown_from_series(cum)
        dd_basis = 'cumulative_r'

    max_win_streak, max_loss_streak = _streaks(rs)

    return {
        'status': 'OK',
        'n_closed': n_closed,
        'window_n': n_closed,
        'expectancy_r': round(expectancy, 6),
        'avg_win_r': round(avg_win, 6),
        'avg_loss_r': round(avg_loss_mag, 6),
        'avg_win_over_avg_loss': round(ratio, 6) if ratio is not None else None,
        'win_rate': round(win_rate, 6),
        'max_dd': round(max_dd, 6),
        'max_dd_basis': dd_basis,
        'max_win_streak': max_win_streak,
        'max_loss_streak': max_loss_streak,
        'total_fees': round(total_fees, 6),
        'total_slippage': round(total_slippage, 6),
    }


def compute_stats(project_dir: str,
                  ledger_path: Optional[str] = None,
                  events_path: Optional[str] = None,
                  equity_path: Optional[str] = None) -> Dict[str, Any]:
    """Compute executed-only stats without writing reports.

    Returns a dict suitable for runtime/stats_latest.json with:
    - status: OK | NO_DATA | NO_EXECUTED_TRADES_YET
    - metrics and meta paths
    """
    autodetected = _detect_paths(project_dir)
    provided_ledger = ledger_path
    ledger_path = ledger_path or autodetected.get('ledger')
    events_path = events_path or autodetected.get('events')
    equity_path = equity_path or autodetected.get('equity')

    if not ledger_path:
        return {
            'status': 'NO_DATA',
            'notes': f"Ledger not found (provide --ledger or [stats] ledger_path). Tried: {autodetected}",
            'meta': {
                'ledger_path': provided_ledger,
                'events_path': events_path,
                'equity_path': equity_path,
                'autodetect_used': True
            },
            'n_closed': 0,
            'window_n': 0,
        }

    trades = _read_ledger(ledger_path)
    equity_curve = _read_equity_curve(equity_path) if equity_path else None
    summary = _summarize(trades, equity_curve)

    meta = {
        'ledger_path': ledger_path,
        'events_path': events_path,
        'equity_path': equity_path,
        'autodetect_used': provided_ledger is None,
    }
    summary['meta'] = meta
    return summary


def generate_reports(project_dir: str,
                     ledger_path: Optional[str] = None,
                     events_path: Optional[str] = None,
                     equity_path: Optional[str] = None,
                     output_dir: Optional[str] = None) -> Dict[str, Any]:
    autodetected = _detect_paths(project_dir)
    provided_ledger = ledger_path
    provided_events = events_path
    provided_equity = equity_path
    ledger_path = ledger_path or autodetected.get('ledger')
    events_path = events_path or autodetected.get('events')
    equity_path = equity_path or autodetected.get('equity')

    reports_dir = os.path.join(project_dir, output_dir or 'reports')
    Path(reports_dir).mkdir(parents=True, exist_ok=True)
    json_path = os.path.join(reports_dir, 'executed_stats_v1.json')
    txt_path = os.path.join(reports_dir, 'executed_stats_v1.txt')

    # If a ledger was explicitly provided but missing, try fallback to autodetect
    if provided_ledger and not os.path.exists(provided_ledger):
        fallback_ledger = autodetected.get('ledger')
        if fallback_ledger and os.path.exists(fallback_ledger):
            ledger_path = fallback_ledger
        else:
            ledger_path = None

    if not ledger_path:
        message = 'Ledger not found. Provide via --ledger or [stats] ledger_path in launcher.ini. '
        message += 'Autodetect tried: runtime/ledger.csv, logs/ledger.csv, ledger.csv, logs/executed_ledger.csv, runtime/executed_ledger.csv.'
        if provided_ledger:
            message = f"Provided ledger not found: {provided_ledger}. " + message
        payload = {
            'status': 'NO_DATA',
            'message': message,
            'json_path': None,
            'txt_path': None,
            'used_paths': {
                'provided': {
                    'ledger': provided_ledger,
                    'events': provided_events,
                    'equity': provided_equity,
                    'output_dir': output_dir,
                },
                'autodetected': autodetected,
            },
        }
        return payload

    trades = _read_ledger(ledger_path)
    equity_curve = _read_equity_curve(equity_path) if equity_path else None

    summary = _summarize(trades, equity_curve)

    # Add metadata
    now_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    meta = {
        'timestamp_utc': now_utc,
        'ledger_path': ledger_path,
        'events_path': events_path,
        'equity_path': equity_path,
    }
    summary['meta'] = meta

    # Write JSON
    try:
        with open(json_path, 'w') as jf:
            json.dump(summary, jf, indent=2)
    except Exception:
        pass

    # Write TXT
    try:
        lines = []
        lines.append(f"EXECUTED-STATS v1\n")
        lines.append(f"Timestamp: {now_utc}\n")
        lines.append(f"Ledger:    {ledger_path}\n")
        if events_path:
            lines.append(f"Events:    {events_path}\n")
        if equity_path:
            lines.append(f"Equity:    {equity_path}\n")
        lines.append("\n")
        status = summary.get('status')
        if status == 'NO_EXECUTED_TRADES_YET':
            lines.append("NO_EXECUTED_TRADES_YET\n")
        elif status == 'OK':
            lines.append(f"N_closed:          {summary['n_closed']}\n")
            lines.append(f"Expectancy (R):    {summary['expectancy_r']}\n")
            lines.append(f"AvgWin (R):        {summary['avg_win_r']}\n")
            lines.append(f"AvgLoss (R):       {summary['avg_loss_r']}\n")
            lines.append(f"AvgWin/AvgLoss:    {summary['avg_win_over_avg_loss']}\n")
            lines.append(f"WinRate:           {summary['win_rate']}\n")
            lines.append(f"MaxDD ({summary['max_dd_basis']}): {summary['max_dd']}\n")
            lines.append(f"Max Win Streak:    {summary['max_win_streak']}\n")
            lines.append(f"Max Loss Streak:   {summary['max_loss_streak']}\n")
            lines.append(f"Fees:              {summary['total_fees']}\n")
            lines.append(f"Slippage:          {summary['total_slippage']}\n")
        else:
            lines.append("NO_DATA\n")
            lines.append("Hint: provide executed ledger at runtime/ledger.csv or logs/ledger.csv.\n")
        with open(txt_path, 'w') as tf:
            tf.write(''.join(lines))
    except Exception:
        pass

    payload = {
        'status': summary.get('status'),
        'message': None,
        'json_path': json_path,
        'txt_path': txt_path,
        'used_paths': paths,
    }
    return payload


if __name__ == '__main__':
    # Standalone run (optional)
    proj = os.path.dirname(os.path.dirname(__file__))
    res = generate_reports(proj)
    print(json.dumps(res, indent=2))
