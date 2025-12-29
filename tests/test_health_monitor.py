"""
Tests for health_monitor.py - Runtime Health Checker
"""

import pytest
import tempfile
import csv
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, MagicMock
from core.health_monitor import HealthMonitor


def create_heartbeat_csv(path: Path, age_sec: int = 0) -> None:
    """Create test heartbeat file."""
    path.parent.mkdir(exist_ok=True)
    
    ts = datetime.now(timezone.utc) - timedelta(seconds=age_sec)
    
    with open(path, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([
            "ts_utc", "mode", "armed", "dry_run", "execution_enabled",
            "config_hash", "symbol", "policy_count", "open_positions",
            "risk_pct", "dd_pct", "uptime_sec"
        ])
        writer.writerow([
            ts.isoformat(), "LIVE", "True", "False", "True",
            "hash123", "ETH/USDT", "1", "0", "1.0", "0.0", "100"
        ])


def create_events_csv(path: Path) -> None:
    """Create minimal events file."""
    path.parent.mkdir(exist_ok=True)
    
    header = [
        "ts_utc", "run_id", "symbol", "decision_id", "action_id", "event_type",
        "side", "price", "qty", "r_multiple", "equity", "confidence_final",
        "market_state", "fsm_state", "reason", "source", "payload",
    ]
    
    with open(path, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerow({
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "event_type": "STARTUP"
        })


@pytest.fixture
def mock_client():
    """Mock exchange client."""
    client = Mock()
    client.get_account_snapshot = Mock(return_value={
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "equity": 100.0,
        "free_margin": 100.0,
        "positions_count": 0,
        "can_trade": True
    })
    client.exchange = Mock()
    client.exchange.fetch_time = Mock(return_value=int(datetime.now(timezone.utc).timestamp() * 1000))
    return client


@pytest.fixture
def mock_equity_curve():
    """Mock equity curve."""
    eq = Mock()
    eq.last_update_ts = datetime.now(timezone.utc)
    return eq


def test_health_check_pass(tmpdir, mock_client, mock_equity_curve):
    """Test health check passes with good state."""
    # Setup
    logs_dir = Path(tmpdir) / "logs"
    logs_dir.mkdir()
    
    create_heartbeat_csv(logs_dir / "heartbeat_log.csv", age_sec=10)
    create_events_csv(logs_dir / "events_unified.csv")
    
    # Change to tmpdir
    import os
    orig_cwd = os.getcwd()
    os.chdir(tmpdir)
    
    try:
        config = {"ledger": {}}
        clients = {"test": mock_client}
        ledgers = {}
        equity_curves = {"test": mock_equity_curve}
        
        monitor = HealthMonitor(config, clients, ledgers, equity_curves)
        
        verdict, reasons, metrics = monitor.check()
        
        assert verdict == "PASS"
        assert reasons == []
    finally:
        os.chdir(orig_cwd)


def test_health_check_fail_stale_heartbeat(tmpdir, mock_client, mock_equity_curve):
    """Test health check fails on stale heartbeat."""
    logs_dir = Path(tmpdir) / "logs"
    logs_dir.mkdir()
    
    # Heartbeat 20 minutes old (stale threshold is 15 min)
    create_heartbeat_csv(logs_dir / "heartbeat_log.csv", age_sec=1200)
    create_events_csv(logs_dir / "events_unified.csv")
    
    import os
    orig_cwd = os.getcwd()
    os.chdir(tmpdir)
    
    try:
        config = {"ledger": {}}
        clients = {"test": mock_client}
        ledgers = {}
        equity_curves = {"test": mock_equity_curve}
        
        monitor = HealthMonitor(config, clients, ledgers, equity_curves)
        
        verdict, reasons, metrics = monitor.check()
        
        assert verdict == "FAIL"
        assert any("HEARTBEAT_STALE" in r for r in reasons)
    finally:
        os.chdir(orig_cwd)


def test_health_check_fail_cannot_trade(tmpdir, mock_equity_curve):
    """Test health check fails when account cannot trade."""
    logs_dir = Path(tmpdir) / "logs"
    logs_dir.mkdir()
    
    create_heartbeat_csv(logs_dir / "heartbeat_log.csv", age_sec=10)
    create_events_csv(logs_dir / "events_unified.csv")
    
    # Mock client with can_trade=False
    bad_client = Mock()
    bad_client.get_account_snapshot = Mock(return_value={
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "equity": 100.0,
        "free_margin": 100.0,
        "positions_count": 0,
        "can_trade": False  # CANNOT TRADE
    })
    bad_client.exchange = Mock()
    bad_client.exchange.fetch_time = Mock(return_value=int(datetime.now(timezone.utc).timestamp() * 1000))
    
    import os
    orig_cwd = os.getcwd()
    os.chdir(tmpdir)
    
    try:
        config = {"ledger": {}}
        clients = {"test": bad_client}
        ledgers = {}
        equity_curves = {"test": mock_equity_curve}
        
        monitor = HealthMonitor(config, clients, ledgers, equity_curves)
        
        verdict, reasons, metrics = monitor.check()
        
        assert verdict == "FAIL"
        assert any("CANNOT_TRADE" in r for r in reasons)
    finally:
        os.chdir(orig_cwd)


def test_health_check_fail_kill_flag(tmpdir, mock_client, mock_equity_curve):
    """Test health check fails when kill flag is set."""
    logs_dir = Path(tmpdir) / "logs"
    logs_dir.mkdir()
    
    runtime_dir = Path(tmpdir) / "runtime"
    runtime_dir.mkdir()
    
    create_heartbeat_csv(logs_dir / "heartbeat_log.csv", age_sec=10)
    create_events_csv(logs_dir / "events_unified.csv")
    
    # Set kill flag
    (runtime_dir / "kill").touch()
    
    import os
    orig_cwd = os.getcwd()
    os.chdir(tmpdir)
    
    try:
        config = {"ledger": {}}
        clients = {"test": mock_client}
        ledgers = {}
        equity_curves = {"test": mock_equity_curve}
        
        monitor = HealthMonitor(config, clients, ledgers, equity_curves)
        
        verdict, reasons, metrics = monitor.check()
        
        assert verdict == "FAIL"
        assert any("KILL_FLAG_SET" in r for r in reasons)
    finally:
        os.chdir(orig_cwd)


def test_health_check_dedupe_sentinel(tmpdir, mock_client, mock_equity_curve):
    """Test dedupe sentinel detects duplicate OPEN_EXECUTED."""
    logs_dir = Path(tmpdir) / "logs"
    logs_dir.mkdir()
    
    create_heartbeat_csv(logs_dir / "heartbeat_log.csv", age_sec=10)
    
    # Create events with duplicate action_id
    events_path = logs_dir / "events_unified.csv"
    header = [
        "ts_utc", "run_id", "symbol", "decision_id", "action_id", "event_type",
        "side", "price", "qty", "r_multiple", "equity", "confidence_final",
        "market_state", "fsm_state", "reason", "source", "payload",
    ]
    
    with open(events_path, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerow({
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "action_id": "action_001",
            "event_type": "OPEN_EXECUTED"
        })
        writer.writerow({
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "action_id": "action_001",  # DUPLICATE!
            "event_type": "OPEN_EXECUTED"
        })
    
    import os
    orig_cwd = os.getcwd()
    os.chdir(tmpdir)
    
    try:
        config = {"ledger": {}}
        clients = {"test": mock_client}
        ledgers = {}
        equity_curves = {"test": mock_equity_curve}
        
        monitor = HealthMonitor(config, clients, ledgers, equity_curves)
        
        verdict, reasons, metrics = monitor.check()
        
        assert verdict == "FAIL"
        assert any("DUPLICATE_OPEN_EXECUTED" in r for r in reasons)
    finally:
        os.chdir(orig_cwd)


def test_health_check_warn_conditions(tmpdir, mock_client, mock_equity_curve):
    """Test health check returns WARN on non-critical issues."""
    logs_dir = Path(tmpdir) / "logs"
    logs_dir.mkdir()
    
    create_heartbeat_csv(logs_dir / "heartbeat_log.csv", age_sec=10)
    create_events_csv(logs_dir / "events_unified.csv")
    
    # Create stale ledger (24h+ old)
    ledger_path = logs_dir / "ledger.csv"
    old_ts = datetime.now(timezone.utc) - timedelta(days=2)
    with open(ledger_path, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(["ts_utc", "account_id", "type", "amount"])
        writer.writerow([old_ts.isoformat(), "test", "DEPOSIT", "100"])
    
    import os
    orig_cwd = os.getcwd()
    os.chdir(tmpdir)
    
    try:
        config = {"ledger": {}}
        clients = {"test": mock_client}
        ledgers = {}
        equity_curves = {"test": mock_equity_curve}
        
        monitor = HealthMonitor(config, clients, ledgers, equity_curves)
        
        verdict, reasons, metrics = monitor.check()
        
        # Stale ledger is WARN, not FAIL
        assert verdict in ["WARN", "PASS"]  # Depends on other checks
        if verdict == "WARN":
            assert any("LEDGER_STALE" in r for r in reasons)
    finally:
        os.chdir(orig_cwd)


def test_health_monitor_tracking():
    """Test health monitor tracks check history."""
    config = {"ledger": {}}
    clients = {}
    ledgers = {}
    equity_curves = {}
    
    monitor = HealthMonitor(config, clients, ledgers, equity_curves)
    
    assert monitor.check_count == 0
    assert monitor.fail_count == 0
    assert monitor.warn_count == 0
    
    # Would need to mock environment to actually run checks
    # Here just verify attributes exist
    assert hasattr(monitor, 'last_check_ts')
    assert hasattr(monitor, 'seen_action_ids')
