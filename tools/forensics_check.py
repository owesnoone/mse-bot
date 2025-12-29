#!/usr/bin/env python3
"""
MSE FORENSICS CHECK - Post-Run Invariant Validator

Validates historical log integrity (events, ledger, equity).
Detects: phantom trades, duplicate actions, overlapping positions,
ledger rewrites, config changes during LIVE.

Usage:
    python tools/forensics_check.py --events logs/events_unified.csv \\
        --ledger logs/ledger.csv --equity logs/equity_curve.csv \\
        --run_id LIVE_20251229_150144

Output:
    - logs/forensics_report.json
    - unified event: FORENSICS_REPORT
    - stdout summary

Exit codes:
    0: PASS (no violations)
    1: FAIL (violations detected)
    2: ERROR (cannot perform check)
"""

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Any, Optional, Set, Tuple


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso() -> str:
    return utc_now().isoformat()


def emit_event(event: Dict[str, Any], events_file: str = 'logs/events_unified.csv') -> None:
    """Emit unified event."""
    Path('logs').mkdir(exist_ok=True)
    header = [
        "ts_utc", "run_id", "symbol", "decision_id", "action_id", "event_type",
        "side", "price", "qty", "r_multiple", "equity", "confidence_final",
        "market_state", "fsm_state", "reason", "source", "payload",
    ]
    exists = Path(events_file).exists()
    with open(events_file, 'a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        if not exists:
            writer.writeheader()
        row = {k: event.get(k, '') for k in header}
        writer.writerow(row)


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    """Atomic JSON write."""
    tmp = path.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    tmp.replace(path)


class ForensicsChecker:
    """Forensics validator for MSE logs."""
    
    def __init__(self, events_path: Path, ledger_path: Optional[Path], equity_path: Optional[Path], run_id: Optional[str]):
        self.events_path = events_path
        self.ledger_path = ledger_path
        self.equity_path = equity_path
        self.run_id = run_id
        
        self.violations: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []
        self.ledger_rows: List[Dict[str, Any]] = []
        self.equity_rows: List[Dict[str, Any]] = []
    
    def add_violation(self, category: str, description: str, context: Dict[str, Any]) -> None:
        """Record a violation."""
        self.violations.append({
            "category": category,
            "description": description,
            "context": context,
            "ts_utc": utc_iso()
        })
    
    def load_events(self) -> None:
        """Load events from CSV."""
        if not self.events_path.exists():
            raise FileNotFoundError(f"Events file not found: {self.events_path}")
        
        with open(self.events_path, 'r') as f:
            reader = csv.DictReader(f)
            for row in reader:
                # Filter by run_id if specified
                if self.run_id and row.get('run_id') != self.run_id:
                    continue
                self.events.append(row)
    
    def load_ledger(self) -> None:
        """Load ledger from CSV."""
        if not self.ledger_path or not self.ledger_path.exists():
            return
        
        with open(self.ledger_path, 'r') as f:
            reader = csv.DictReader(f)
            self.ledger_rows = list(reader)
    
    def load_equity(self) -> None:
        """Load equity curve from CSV."""
        if not self.equity_path or not self.equity_path.exists():
            return
        
        with open(self.equity_path, 'r') as f:
            reader = csv.DictReader(f)
            self.equity_rows = list(reader)
    
    def check_phantom_trades(self) -> None:
        """Check for TP/SL/MFE/MAE events without corresponding OPEN_EXECUTED."""
        executed_opens: Set[str] = set()
        
        for event in self.events:
            event_type = event.get('event_type', '')
            action_id = event.get('action_id', '')
            
            if event_type == 'OPEN_EXECUTED' and action_id:
                executed_opens.add(action_id)
        
        # Check outcome events
        for event in self.events:
            event_type = event.get('event_type', '')
            action_id = event.get('action_id', '')
            
            if event_type in ['TP_HIT', 'SL_HIT', 'MFE_RECORDED', 'MAE_RECORDED', 'CLOSE_EXECUTED']:
                if action_id and action_id not in executed_opens:
                    self.add_violation(
                        "PHANTOM_TRADE",
                        f"Event {event_type} references action_id={action_id} without OPEN_EXECUTED",
                        {"event": event}
                    )
    
    def check_sequence_validity(self) -> None:
        """Check OPEN_EXECUTED → CLOSE_EXECUTED sequencing."""
        # Track open positions per symbol
        open_positions: Dict[str, Dict[str, Any]] = {}
        
        for event in self.events:
            event_type = event.get('event_type', '')
            symbol = event.get('symbol', '')
            action_id = event.get('action_id', '')
            
            if event_type == 'OPEN_EXECUTED':
                if symbol in open_positions:
                    self.add_violation(
                        "SEQUENCE_VIOLATION",
                        f"OPEN_EXECUTED for {symbol} while position already open",
                        {"existing": open_positions[symbol], "new": event}
                    )
                open_positions[symbol] = event
            
            elif event_type == 'CLOSE_EXECUTED':
                if symbol not in open_positions:
                    self.add_violation(
                        "SEQUENCE_VIOLATION",
                        f"CLOSE_EXECUTED for {symbol} without prior OPEN_EXECUTED",
                        {"event": event}
                    )
                else:
                    del open_positions[symbol]
        
        # Check for unclosed positions at end
        for symbol, event in open_positions.items():
            # Not a violation per se (run might still be active), but worth noting
            pass
    
    def check_dedup_validity(self) -> None:
        """Check for duplicate action_ids in EXECUTED events."""
        action_ids: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        
        for event in self.events:
            event_type = event.get('event_type', '')
            action_id = event.get('action_id', '')
            
            if 'EXECUTED' in event_type and action_id:
                action_ids[action_id].append(event)
        
        # Check for duplicates
        for action_id, events in action_ids.items():
            if len(events) > 1:
                self.add_violation(
                    "DUPLICATE_ACTION_ID",
                    f"action_id={action_id} appears {len(events)} times in EXECUTED events",
                    {"action_id": action_id, "count": len(events), "events": events}
                )
    
    def check_one_position_rule(self) -> None:
        """Check for overlapping positions on same symbol."""
        # Track position windows: symbol → [(open_ts, close_ts)]
        position_windows: Dict[str, List[Tuple[datetime, Optional[datetime]]]] = defaultdict(list)
        active_positions: Dict[str, datetime] = {}
        
        for event in self.events:
            event_type = event.get('event_type', '')
            symbol = event.get('symbol', '')
            ts_str = event.get('ts_utc', '')
            
            if not ts_str:
                continue
            
            ts = datetime.fromisoformat(ts_str)
            
            if event_type == 'OPEN_EXECUTED':
                if symbol in active_positions:
                    # Overlapping position detected
                    self.add_violation(
                        "ONE_POSITION_VIOLATION",
                        f"Overlapping position on {symbol}",
                        {"open1": active_positions[symbol].isoformat(), "open2": ts.isoformat()}
                    )
                active_positions[symbol] = ts
            
            elif event_type == 'CLOSE_EXECUTED':
                if symbol in active_positions:
                    open_ts = active_positions[symbol]
                    position_windows[symbol].append((open_ts, ts))
                    del active_positions[symbol]
    
    def check_ledger_integrity(self) -> None:
        """Check ledger is append-only (no backdated entries)."""
        if not self.ledger_rows:
            return
        
        prev_ts: Optional[datetime] = None
        
        for i, row in enumerate(self.ledger_rows):
            ts_str = row.get('ts_utc', '')
            if not ts_str:
                continue
            
            try:
                ts = datetime.fromisoformat(ts_str)
            except:
                self.add_violation(
                    "LEDGER_INTEGRITY",
                    f"Invalid timestamp at row {i}",
                    {"row": row}
                )
                continue
            
            if prev_ts and ts < prev_ts:
                self.add_violation(
                    "LEDGER_INTEGRITY",
                    f"Backdated entry at row {i}: {ts.isoformat()} < {prev_ts.isoformat()}",
                    {"row": row, "prev_ts": prev_ts.isoformat()}
                )
            
            prev_ts = ts
    
    def check_equity_monotonic_time(self) -> None:
        """Check equity curve timestamps are monotonically increasing."""
        if not self.equity_rows:
            return
        
        prev_ts: Optional[datetime] = None
        
        for i, row in enumerate(self.equity_rows):
            ts_str = row.get('ts_utc', '')
            if not ts_str:
                continue
            
            try:
                ts = datetime.fromisoformat(ts_str)
            except:
                self.add_violation(
                    "EQUITY_INTEGRITY",
                    f"Invalid timestamp at row {i}",
                    {"row": row}
                )
                continue
            
            if prev_ts and ts < prev_ts:
                self.add_violation(
                    "EQUITY_INTEGRITY",
                    f"Non-monotonic timestamp at row {i}: {ts.isoformat()} < {prev_ts.isoformat()}",
                    {"row": row, "prev_ts": prev_ts.isoformat()}
                )
            
            prev_ts = ts
    
    def check_config_hash_consistency(self) -> None:
        """Check config_hash doesn't change during LIVE run."""
        if not self.run_id:
            return
        
        config_hashes: Set[str] = set()
        
        for event in self.events:
            payload_str = event.get('payload', '')
            if payload_str:
                try:
                    payload = json.loads(payload_str)
                    config_hash = payload.get('config_hash', '')
                    if config_hash:
                        config_hashes.add(config_hash)
                except:
                    pass
        
        if len(config_hashes) > 1:
            self.add_violation(
                "CONFIG_HASH_CHANGE",
                f"config_hash changed during run_id={self.run_id}",
                {"hashes": list(config_hashes)}
            )
    
    def run_all_checks(self) -> Dict[str, Any]:
        """Run all forensic checks."""
        print("Loading events...")
        self.load_events()
        
        print("Loading ledger...")
        self.load_ledger()
        
        print("Loading equity curve...")
        self.load_equity()
        
        print("Running checks...")
        print("  [1/7] Phantom trades...")
        self.check_phantom_trades()
        
        print("  [2/7] Sequence validity...")
        self.check_sequence_validity()
        
        print("  [3/7] Dedup validity...")
        self.check_dedup_validity()
        
        print("  [4/7] One-position rule...")
        self.check_one_position_rule()
        
        print("  [5/7] Ledger integrity...")
        self.check_ledger_integrity()
        
        print("  [6/7] Equity monotonic time...")
        self.check_equity_monotonic_time()
        
        print("  [7/7] Config hash consistency...")
        self.check_config_hash_consistency()
        
        # Aggregate verdict
        verdict = "PASS" if len(self.violations) == 0 else "FAIL"
        
        return {
            "verdict": verdict,
            "violations": self.violations,
            "stats": {
                "events_checked": len(self.events),
                "ledger_rows_checked": len(self.ledger_rows),
                "equity_rows_checked": len(self.equity_rows),
                "violation_count": len(self.violations)
            },
            "run_id": self.run_id,
            "ts_utc": utc_iso()
        }


def main():
    parser = argparse.ArgumentParser(description="MSE Forensics Check - Log Integrity Validator")
    parser.add_argument('--events', default='logs/events_unified.csv', help='Events CSV path')
    parser.add_argument('--ledger', default='logs/ledger.csv', help='Ledger CSV path')
    parser.add_argument('--equity', default='logs/equity_curve.csv', help='Equity curve CSV path')
    parser.add_argument('--run_id', help='Filter events by run_id')
    
    args = parser.parse_args()
    
    print("Running MSE FORENSICS CHECK...")
    
    try:
        checker = ForensicsChecker(
            events_path=Path(args.events),
            ledger_path=Path(args.ledger) if args.ledger else None,
            equity_path=Path(args.equity) if args.equity else None,
            run_id=args.run_id
        )
        
        report = checker.run_all_checks()
        
        # Write report
        output_path = Path('logs/forensics_report.json')
        output_path.parent.mkdir(exist_ok=True)
        write_json_atomic(output_path, report)
        
        # Emit unified event
        emit_event({
            'ts_utc': utc_iso(),
            'run_id': args.run_id or '',
            'event_type': 'FORENSICS_REPORT',
            'payload': json.dumps({
                'verdict': report['verdict'],
                'violation_count': len(report['violations'])
            })
        })
        
        # Print summary
        print("\n" + "="*60)
        if report['verdict'] == "PASS":
            print("🟢 FORENSICS PASS")
            print(f"   {report['stats']['events_checked']} events checked")
            print(f"   {report['stats']['ledger_rows_checked']} ledger rows checked")
            print(f"   {report['stats']['equity_rows_checked']} equity rows checked")
            print("   No violations detected")
        else:
            print("🚨 FORENSICS FAIL")
            print(f"   {len(report['violations'])} violations detected:")
            for v in report['violations'][:10]:  # Show first 10
                print(f"   - {v['category']}: {v['description']}")
            if len(report['violations']) > 10:
                print(f"   ... and {len(report['violations']) - 10} more")
        print("="*60)
        print(f"Report: {output_path.absolute()}")
        
        sys.exit(0 if report['verdict'] == "PASS" else 1)
        
    except Exception as e:
        print(f"ERROR: {e}")
        sys.exit(2)


if __name__ == '__main__':
    main()
