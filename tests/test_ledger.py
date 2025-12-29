import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timezone
from accounting.ledger import Ledger, LedgerEntry
from accounting.equity_curve import EquityCurve
from accounting.reconcile import reconcile_snapshot, ReconcileResult
from core.account_snapshot import AccountSnapshot


def test_ledger_add_entry():
    import uuid
    ledger = Ledger()
    ref_id = str(uuid.uuid4())
    entry = LedgerEntry(
        ts_utc=datetime.now(timezone.utc),
        type='DEPOSIT',
        account_id='test',
        symbol='',
        amount_usd=100.0,
        currency='USDT',
        ref_id=ref_id,
        source='TEST',
        meta_json='{}'
    )
    assert ledger.add_entry(entry) == True
    assert ledger.add_entry(entry) == False  # dedupe


def test_equity_curve():
    import uuid
    ledger = Ledger()
    curve = EquityCurve(ledger=ledger)
    curve.set_start_equity('test', 50.0)

    ref_id = str(uuid.uuid4())
    entry = LedgerEntry(
        ts_utc=datetime.now(timezone.utc),
        type='DEPOSIT',
        account_id='test',
        symbol='',
        amount_usd=100.0,
        currency='USDT',
        ref_id=ref_id,
        source='TEST',
        meta_json='{}'
    )
    ledger.add_entry(entry)

    print(f"Entries: {len(ledger.entries)}")
    print(f"Cumulative: {ledger.get_cumulative_equity('test')}")
    assert curve.get_current_equity('test') == 150.0


def test_reconcile():
    ledger = Ledger()
    curve = EquityCurve(ledger=ledger)
    curve.set_start_equity('test', 100.0)

    snapshot = AccountSnapshot(
        account_id='test',
        market='USD-M Futures',
        equity=100.1,
        free_margin=100.0,
        positions=0,
        can_trade=True,
        ts_utc=datetime.now(timezone.utc),
        source='TEST',
        profile=None
    )

    cfg = {'drift_warn_usd': 5.0, 'drift_warn_pct': 0.5, 'drift_hard_usd': 25.0, 'drift_hard_pct': 5.0}
    result, status = reconcile_snapshot(snapshot, curve, cfg)
    print(f"Status: {status}, drift_usd: {result.drift_usd}, drift_pct: {result.drift_pct}")
    assert status == 'OK'
    assert abs(result.drift_usd - 0.1) < 0.01


if __name__ == '__main__':
    test_ledger_add_entry()
    test_equity_curve()
    test_reconcile()
    print("All tests passed")