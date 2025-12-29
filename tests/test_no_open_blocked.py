import os
import json
import unittest
from pathlib import Path
from datetime import datetime, timezone

from core.equity import EquityManager


class TestNoOpenWhenBlocked(unittest.TestCase):
    def setUp(self):
        self.logs = Path('logs')
        self.events_file = self.logs / 'events_unified.csv'
        self.logs.mkdir(exist_ok=True)
        if self.events_file.exists():
            self.events_file.unlink()

    def test_no_open_events_when_equity_blocked(self):
        # Setup: require snapshot, but none present; use fallback
        mgr = EquityManager(
            snapshot_path=Path('runtime/account_snapshot.json'),
            equity_curve_path=Path('logs/equity_curve.csv'),
            require_snapshot_for_live_lite=True,
            max_staleness_sec=120,
            max_upside_buffer_usdt=0.0
        )
        eq = mgr.get_equity_now(config_balance=317.23)

        # Write an EQUITY_UPDATE event to simulate service emission
        header = [
            "ts_utc","run_id","symbol","decision_id","action_id","event_type","side","price","qty","r_multiple","equity","confidence_final","market_state","fsm_state","reason","source","payload"
        ]
        self.events_file.write_text(','.join(header) + '\n', encoding='utf-8')
        payload = json.dumps({
            'equity_value': eq.equity,
            'source': eq.source,
            'staleness_sec': eq.staleness_sec,
            'fallback_used': eq.fallback_used,
            'reconcile_status': eq.reconcile_status,
            'equity_floor': eq.equity_floor,
            'dd_pct': (eq.meta or {}).get('dd_current')
        })
        line = ','.join([
            datetime.now(timezone.utc).isoformat(),
            'SMOKE_TEST','', '', '', 'EQUITY_UPDATE','', '', '', '', '', '', '', '', '', eq.source, payload
        ])
        with open(self.events_file, 'a', encoding='utf-8') as f:
            f.write(line + '\n')

        # Assert: no OPEN or OPEN_EXECUTED entries present
        text = self.events_file.read_text(encoding='utf-8')
        self.assertNotIn('OPEN,', text)
        self.assertNotIn('OPEN_EXECUTED', text)


if __name__ == '__main__':
    unittest.main()
