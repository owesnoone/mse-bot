#!/usr/bin/env python3
"""
Test PRE_LIVE_CHECK risk/equity enforcement.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

# Add project root
sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.pre_live_check import check_risk

def test_risk_equity_curve():
    """Test equity from equity_curve."""
    cfg = {
        'risk': {'base_risk_pct': 0.01, 'live_risk_pct_max': 0.02},
        'pre_live_check': {'live_risk_pct_max': 0.02}
    }
    account_details = {'equity': 1000}
    # Mock equity_curve
    from accounting.equity_curve import EquityCurve
    original_get = EquityCurve.get_current_equity
    EquityCurve.get_current_equity = lambda self, acc: 1000
    try:
        ok, reasons, details = check_risk(cfg, 'test', account_details)
        assert ok
        assert details['equity_source'] == 'equity_curve'
        assert details['equity_value'] == 1000
        assert details['risk_pct'] == 0.01
        print("✓ test_risk_equity_curve OK")
    finally:
        EquityCurve.get_current_equity = original_get

def test_risk_snapshot_fallback():
    """Test equity fallback to snapshot."""
    cfg = {
        'risk': {'base_risk_pct': 0.01, 'live_risk_pct_max': 0.02},
        'pre_live_check': {'live_risk_pct_max': 0.02}
    }
    account_details = {'equity': 1000}
    # Mock equity_curve return 0
    from accounting.equity_curve import EquityCurve
    original_get = EquityCurve.get_current_equity
    EquityCurve.get_current_equity = lambda self, acc: 0
    try:
        ok, reasons, details = check_risk(cfg, 'test', account_details)
        assert ok
        assert details['equity_source'] == 'snapshot'
        assert details['equity_value'] == 1000
        print("✓ test_risk_snapshot_fallback OK")
    finally:
        EquityCurve.get_current_equity = original_get

def test_risk_no_equity():
    """Test no equity available."""
    cfg = {
        'risk': {'base_risk_pct': 0.01, 'live_risk_pct_max': 0.02},
        'pre_live_check': {'live_risk_pct_max': 0.02}
    }
    account_details = {'equity': 0}
    from accounting.equity_curve import EquityCurve
    original_get = EquityCurve.get_current_equity
    EquityCurve.get_current_equity = lambda self, acc: 0
    try:
        ok, reasons, details = check_risk(cfg, 'test', account_details)
        assert not ok
        assert 'RISK_NO_EQUITY_SOURCE' in reasons
        print("✓ test_risk_no_equity OK")
    finally:
        EquityCurve.get_current_equity = original_get

def test_risk_pct_too_high():
    """Test risk_pct > max."""
    cfg = {
        'risk': {'base_risk_pct': 0.05, 'live_risk_pct_max': 0.02},
        'pre_live_check': {'live_risk_pct_max': 0.02}
    }
    account_details = {'equity': 1000}
    from accounting.equity_curve import EquityCurve
    original_get = EquityCurve.get_current_equity
    EquityCurve.get_current_equity = lambda self, acc: 1000
    try:
        ok, reasons, details = check_risk(cfg, 'test', account_details)
        assert not ok
        assert 'RISK_PCT_TOO_HIGH_FOR_LIVE' in reasons
        print("✓ test_risk_pct_too_high OK")
    finally:
        EquityCurve.get_current_equity = original_get

if __name__ == '__main__':
    test_risk_equity_curve()
    test_risk_snapshot_fallback()
    test_risk_no_equity()
    test_risk_pct_too_high()
    print("All tests OK")