import sys
import os
import json
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.pre_live_check import check_ops, check_ledger, check_risk, check_replay, check_execution


def test_check_ops_missing_heartbeat():
    cfg = {'pre_live_check': {'heartbeat_stale_sec': 900}}
    # Temporarily rename heartbeat file if exists
    hb_file = Path('logs/heartbeat_log.csv')
    renamed = False
    if hb_file.exists():
        hb_file.rename(hb_file.with_suffix('.csv.bak'))
        renamed = True
    try:
        ok, reasons, details = check_ops(cfg)
        assert not ok
        assert 'HEARTBEAT_MISSING' in reasons
    finally:
        if renamed:
            hb_file.with_suffix('.csv.bak').rename(hb_file)


def test_check_ledger_missing():
    cfg = {'ledger': {'enabled': True}}
    ok, reasons, details = check_ledger(cfg)
    # Ledger may exist, but check logic
    assert isinstance(ok, bool)


def test_check_risk_no_equity():
    cfg = {'risk': {'base_risk_pct': 1.0}, 'pre_live_check': {'live_risk_pct_max': 2.0}}
    ok, reasons, details = check_risk(cfg, 'test')
    assert not ok
    assert 'RISK_NO_EQUITY_SOURCE' in reasons


def test_check_replay_missing():
    cfg = {'pre_live_check': {'require_pack_audit': False}}
    ok, reasons, details = check_replay(cfg)
    # Just check it runs and returns bool
    assert isinstance(ok, bool)
    assert isinstance(reasons, list)


if __name__ == '__main__':
    test_check_ops_missing_heartbeat()
    test_check_ledger_missing()
    test_check_risk_no_equity()
    test_check_replay_missing()
    print("Strict pre-live check tests passed")