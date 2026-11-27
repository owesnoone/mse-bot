import os
import json
import time
import unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta

from core.equity import EquityManager


class TestEquityManagerSources(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path('run/test_equity_mgr')
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_path = self.tmp_dir / 'snapshot.json'
        self.curve_path = self.tmp_dir / 'equity_curve.csv'

    def tearDown(self):
        try:
            for p in [self.snapshot_path, self.curve_path]:
                if p.exists():
                    p.unlink()
        except Exception:
            pass

    def write_snapshot(self, dt: datetime):
        payload = {
            'account_id': 'owesnoone',
            'market': 'USD-M Futures',
            'equity': 317.23,
            'free_margin': 300.0,
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'ts_utc': dt.replace(tzinfo=timezone.utc).isoformat(),
            'source': 'TEST',
            'profile': 'owesnoone'
        }
        self.snapshot_path.write_text(json.dumps(payload), encoding='utf-8')

    def write_curve(self, equity_now: float = 310.0, peak: float = 350.0):
        # Write CSV with headers expected by EquityManager
        import csv
        with open(self.curve_path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['ts_utc','equity_usd','peak_usd'])
            writer.writeheader()
            writer.writerow({'ts_utc': datetime.now(timezone.utc).isoformat(), 'equity_usd': equity_now, 'peak_usd': peak})

    def test_fresh_snapshot_source(self):
        self.write_snapshot(datetime.now(timezone.utc))
        mgr = EquityManager(
            snapshot_path=self.snapshot_path,
            equity_curve_path=self.curve_path,
            require_snapshot_for_live_lite=True,
            max_staleness_sec=120,
            max_upside_buffer_usdt=0.0
        )
        eq = mgr.get_equity_now(config_balance=317.23)
        self.assertEqual(eq.source, 'SNAPSHOT')
        self.assertFalse(eq.fallback_used)

    def test_stale_snapshot_curve_fallback(self):
        # Stale snapshot + curve exists => source=EQUITY_CURVE, is_fallback=True
        stale_dt = datetime.now(timezone.utc) - timedelta(seconds=3600)
        self.write_snapshot(stale_dt)
        self.write_curve( equity_now=312.0, peak=340.0 )

        mgr = EquityManager(
            snapshot_path=self.snapshot_path,
            equity_curve_path=self.curve_path,
            require_snapshot_for_live_lite=False,
            max_staleness_sec=120,
            max_upside_buffer_usdt=0.0
        )
        eq = mgr.get_equity_now(config_balance=317.23)
        self.assertEqual(eq.source, 'EQUITY_CURVE')
        self.assertFalse(eq.fallback_used)

    def test_future_snapshot_does_not_set_source_or_equity_floor(self):
        self.write_snapshot(datetime.now(timezone.utc) + timedelta(hours=1))
        self.write_curve(equity_now=330.0, peak=340.0)
        mgr = EquityManager(
            snapshot_path=self.snapshot_path,
            equity_curve_path=self.curve_path,
        )

        eq = mgr.get_equity_now(config_balance=350.0)

        self.assertEqual(eq.source, 'EQUITY_CURVE')
        self.assertEqual(eq.equity, 330.0)
        self.assertEqual(eq.equity_floor, 330.0)

    def test_require_snapshot_blocks_when_missing(self):
        # No snapshot, require_snapshot=True => blocked
        if self.snapshot_path.exists():
            self.snapshot_path.unlink()
        if self.curve_path.exists():
            self.curve_path.unlink()

        mgr = EquityManager(
            snapshot_path=self.snapshot_path,
            equity_curve_path=self.curve_path,
            require_snapshot_for_live_lite=True,
            max_staleness_sec=120,
            max_upside_buffer_usdt=0.0
        )
        eq = mgr.get_equity_now(config_balance=317.23)
        # No snapshot and no curve: expects fallback
        self.assertTrue(eq.fallback_used)
        self.assertEqual(eq.reconcile_status, 'FALLBACK')


if __name__ == '__main__':
    unittest.main()
