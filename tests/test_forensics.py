"""
Tests for forensics_check.py - Log Integrity Validator
"""

import pytest
import csv
import json
import tempfile
from pathlib import Path
from datetime import datetime, timezone, timedelta
from tools.forensics_check import ForensicsChecker


def create_test_events_csv(path: Path, events: list) -> None:
    """Helper to create test events CSV."""
    header = [
        "ts_utc", "run_id", "symbol", "decision_id", "action_id", "event_type",
        "side", "price", "qty", "r_multiple", "equity", "confidence_final",
        "market_state", "fsm_state", "reason", "source", "payload",
    ]
    
    with open(path, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        for event in events:
            row = {k: event.get(k, '') for k in header}
            writer.writerow(row)


def test_forensics_phantom_trade_detection():
    """Test detection of TP/SL without OPEN_EXECUTED."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        
        events = [
            {
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "TP_HIT"
            }
            # NO OPEN_EXECUTED for action_001
        ]
        
        create_test_events_csv(events_path, events)
        
        checker = ForensicsChecker(events_path, None, None, "TEST_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "FAIL"
        assert len(report['violations']) == 1
        assert report['violations'][0]['category'] == "PHANTOM_TRADE"


def test_forensics_valid_trade_sequence():
    """Test valid OPEN → CLOSE sequence passes."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        
        events = [
            {
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "OPEN_EXECUTED"
            },
            {
                "ts_utc": "2025-12-29T10:05:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "TP_HIT"
            },
            {
                "ts_utc": "2025-12-29T10:06:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "CLOSE_EXECUTED"
            }
        ]
        
        create_test_events_csv(events_path, events)
        
        checker = ForensicsChecker(events_path, None, None, "TEST_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "PASS"
        assert len(report['violations']) == 0


def test_forensics_duplicate_action_id():
    """Test detection of duplicate action_ids in EXECUTED events."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        
        events = [
            {
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "OPEN_EXECUTED"
            },
            {
                "ts_utc": "2025-12-29T10:05:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "OPEN_EXECUTED"  # DUPLICATE!
            }
        ]
        
        create_test_events_csv(events_path, events)
        
        checker = ForensicsChecker(events_path, None, None, "TEST_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "FAIL"
        assert any(v['category'] == "DUPLICATE_ACTION_ID" for v in report['violations'])


def test_forensics_overlapping_positions():
    """Test detection of overlapping positions (one-position rule violation)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        
        events = [
            {
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "OPEN_EXECUTED"
            },
            {
                "ts_utc": "2025-12-29T10:02:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_002",
                "event_type": "OPEN_EXECUTED"  # OVERLAPPING!
            }
            # No CLOSE for action_001 before action_002 opens
        ]
        
        create_test_events_csv(events_path, events)
        
        checker = ForensicsChecker(events_path, None, None, "TEST_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "FAIL"
        assert any(v['category'] == "ONE_POSITION_VIOLATION" for v in report['violations'])


def test_forensics_close_without_open():
    """Test detection of CLOSE_EXECUTED without prior OPEN_EXECUTED."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        
        events = [
            {
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "run_id": "TEST_RUN",
                "symbol": "ETH/USDT",
                "action_id": "action_001",
                "event_type": "CLOSE_EXECUTED"  # NO PRIOR OPEN
            }
        ]
        
        create_test_events_csv(events_path, events)
        
        checker = ForensicsChecker(events_path, None, None, "TEST_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "FAIL"
        assert any(v['category'] == "SEQUENCE_VIOLATION" for v in report['violations'])


def test_forensics_ledger_backdated_entry():
    """Test detection of backdated ledger entries."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        ledger_path = Path(tmpdir) / "ledger.csv"
        
        create_test_events_csv(events_path, [])  # Empty events
        
        # Create ledger with backdated entry
        with open(ledger_path, 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=["ts_utc", "account_id", "type", "amount"])
            writer.writeheader()
            writer.writerow({
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "account_id": "test",
                "type": "DEPOSIT",
                "amount": "100"
            })
            writer.writerow({
                "ts_utc": "2025-12-29T09:00:00+00:00",  # BACKDATED!
                "account_id": "test",
                "type": "DEPOSIT",
                "amount": "50"
            })
        
        checker = ForensicsChecker(events_path, ledger_path, None, "TEST_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "FAIL"
        assert any(v['category'] == "LEDGER_INTEGRITY" for v in report['violations'])


def test_forensics_equity_non_monotonic():
    """Test detection of non-monotonic equity timestamps."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        equity_path = Path(tmpdir) / "equity.csv"
        
        create_test_events_csv(events_path, [])  # Empty events
        
        # Create equity with non-monotonic time
        with open(equity_path, 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=["ts_utc", "account_id", "equity"])
            writer.writeheader()
            writer.writerow({
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "account_id": "test",
                "equity": "100"
            })
            writer.writerow({
                "ts_utc": "2025-12-29T09:00:00+00:00",  # NON-MONOTONIC!
                "account_id": "test",
                "equity": "110"
            })
        
        checker = ForensicsChecker(events_path, None, equity_path, "TEST_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "FAIL"
        assert any(v['category'] == "EQUITY_INTEGRITY" for v in report['violations'])


def test_forensics_config_hash_change():
    """Test detection of config_hash changes during LIVE run."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        
        events = [
            {
                "ts_utc": "2025-12-29T10:00:00+00:00",
                "run_id": "LIVE_RUN",
                "event_type": "STARTUP",
                "payload": json.dumps({"config_hash": "hash1"})
            },
            {
                "ts_utc": "2025-12-29T10:05:00+00:00",
                "run_id": "LIVE_RUN",
                "event_type": "ACCOUNT_SNAPSHOT",
                "payload": json.dumps({"config_hash": "hash2"})  # CHANGED!
            }
        ]
        
        create_test_events_csv(events_path, events)
        
        checker = ForensicsChecker(events_path, None, None, "LIVE_RUN")
        report = checker.run_all_checks()
        
        assert report['verdict'] == "FAIL"
        assert any(v['category'] == "CONFIG_HASH_CHANGE" for v in report['violations'])


def test_forensics_empty_log_no_data():
    """Test graceful handling of empty logs."""
    with tempfile.TemporaryDirectory() as tmpdir:
        events_path = Path(tmpdir) / "events.csv"
        
        create_test_events_csv(events_path, [])  # Empty
        
        checker = ForensicsChecker(events_path, None, None, None)
        report = checker.run_all_checks()
        
        # Empty logs = no violations
        assert report['verdict'] == "PASS"
        assert report['stats']['events_checked'] == 0
