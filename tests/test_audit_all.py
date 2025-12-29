"""
Tests for audit_all.py - Unified Integrity Orchestrator
"""

import pytest
import json
import tempfile
from pathlib import Path
from datetime import datetime, timezone, timedelta
from tools.audit_all import (
    aggregate_verdict,
    check_result,
    write_json_atomic
)


def test_check_result_format():
    """Test standard check result format."""
    result = check_result(
        name="TEST_CHECK",
        verdict="PASS",
        reasons=[],
        metrics={"count": 42}
    )
    
    assert result['name'] == "TEST_CHECK"
    assert result['verdict'] == "PASS"
    assert result['reasons'] == []
    assert result['metrics'] == {"count": 42}
    assert 'ts_utc' in result


def test_aggregate_verdict_all_pass():
    """Test aggregation when all checks pass."""
    checks = [
        {"name": "PRE_LIVE_CHECK", "verdict": "PASS", "reasons": []},
        {"name": "LIVE_LITE_GUARD_SELFTEST", "verdict": "PASS", "reasons": []},
        {"name": "ACCOUNT_SNAPSHOT", "verdict": "PASS", "reasons": []},
        {"name": "RECONCILE_DRIFT", "verdict": "PASS", "reasons": []},
        {"name": "EXECUTION_INVARIANTS", "verdict": "PASS", "reasons": []},
        {"name": "OPS_SANITY", "verdict": "PASS", "reasons": []}
    ]
    
    verdict, reasons = aggregate_verdict(checks)
    
    assert verdict == "PASS"
    assert reasons == []


def test_aggregate_verdict_critical_fail():
    """Test aggregation when critical check fails."""
    checks = [
        {"name": "PRE_LIVE_CHECK", "verdict": "FAIL", "reasons": ["HEARTBEAT_STALE"]},
        {"name": "LIVE_LITE_GUARD_SELFTEST", "verdict": "PASS", "reasons": []},
        {"name": "ACCOUNT_SNAPSHOT", "verdict": "PASS", "reasons": []},
        {"name": "RECONCILE_DRIFT", "verdict": "PASS", "reasons": []},
        {"name": "EXECUTION_INVARIANTS", "verdict": "PASS", "reasons": []},
        {"name": "OPS_SANITY", "verdict": "PASS", "reasons": []}
    ]
    
    verdict, reasons = aggregate_verdict(checks)
    
    assert verdict == "FAIL"
    assert "PRE_LIVE_CHECK:HEARTBEAT_STALE" in reasons


def test_aggregate_verdict_multiple_fails():
    """Test aggregation with multiple failures."""
    checks = [
        {"name": "PRE_LIVE_CHECK", "verdict": "FAIL", "reasons": ["HEARTBEAT_STALE"]},
        {"name": "ACCOUNT_SNAPSHOT", "verdict": "FAIL", "reasons": ["CANNOT_TRADE", "ZERO_EQUITY"]},
        {"name": "EXECUTION_INVARIANTS", "verdict": "PASS", "reasons": []},
        {"name": "OPS_SANITY", "verdict": "PASS", "reasons": []}
    ]
    
    verdict, reasons = aggregate_verdict(checks)
    
    assert verdict == "FAIL"
    assert len(reasons) == 3
    assert "PRE_LIVE_CHECK:HEARTBEAT_STALE" in reasons
    assert "ACCOUNT_SNAPSHOT:CANNOT_TRADE" in reasons
    assert "ACCOUNT_SNAPSHOT:ZERO_EQUITY" in reasons


def test_aggregate_verdict_error():
    """Test aggregation when check has ERROR."""
    checks = [
        {"name": "PRE_LIVE_CHECK", "verdict": "ERROR", "reasons": ["Exception: Connection timeout"]},
        {"name": "ACCOUNT_SNAPSHOT", "verdict": "PASS", "reasons": []},
        {"name": "EXECUTION_INVARIANTS", "verdict": "PASS", "reasons": []},
        {"name": "OPS_SANITY", "verdict": "PASS", "reasons": []}
    ]
    
    verdict, reasons = aggregate_verdict(checks)
    
    assert verdict == "FAIL"
    assert "PRE_LIVE_CHECK:Exception: Connection timeout" in reasons


def test_aggregate_verdict_no_data():
    """Test aggregation when critical data missing."""
    checks = [
        {"name": "PRE_LIVE_CHECK", "verdict": "NO_DATA", "reasons": []},
        {"name": "ACCOUNT_SNAPSHOT", "verdict": "PASS", "reasons": []},
        {"name": "EXECUTION_INVARIANTS", "verdict": "PASS", "reasons": []},
        {"name": "OPS_SANITY", "verdict": "PASS", "reasons": []}
    ]
    
    verdict, reasons = aggregate_verdict(checks)
    
    assert verdict == "NO_DATA"
    assert "PRE_LIVE_CHECK:NO_DATA" in reasons


def test_aggregate_verdict_non_critical_fail_ignored():
    """Test that non-critical check failures don't block PASS."""
    checks = [
        {"name": "PRE_LIVE_CHECK", "verdict": "PASS", "reasons": []},
        {"name": "ACCOUNT_SNAPSHOT", "verdict": "PASS", "reasons": []},
        {"name": "EXECUTION_INVARIANTS", "verdict": "PASS", "reasons": []},
        {"name": "OPS_SANITY", "verdict": "PASS", "reasons": []},
        {"name": "PACK_AUDIT", "verdict": "FAIL", "reasons": ["Some non-critical issue"]},  # Non-critical
        {"name": "LEDGER_SANITY", "verdict": "WARN", "reasons": ["Old data"]}  # Non-critical
    ]
    
    verdict, reasons = aggregate_verdict(checks)
    
    # Non-critical fails should not block PASS (only ERROR blocks)
    assert verdict == "PASS"


def test_write_json_atomic():
    """Test atomic JSON write."""
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "test.json"
        
        data = {"verdict": "PASS", "count": 123}
        
        write_json_atomic(path, data)
        
        # Verify written
        assert path.exists()
        
        # Verify contents
        with open(path, 'r') as f:
            loaded = json.load(f)
        
        assert loaded == data
        
        # Verify temp file cleaned up
        tmp = path.with_suffix('.tmp')
        assert not tmp.exists()


def test_write_json_atomic_overwrites():
    """Test atomic write overwrites existing file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "test.json"
        
        # Write initial
        data1 = {"version": 1}
        write_json_atomic(path, data1)
        
        # Overwrite
        data2 = {"version": 2}
        write_json_atomic(path, data2)
        
        # Verify overwritten
        with open(path, 'r') as f:
            loaded = json.load(f)
        
        assert loaded == data2
