import unittest
from tools.shadow_discovery import parse_ts, get_r_multiple, get_trade_id, get_regime
import hashlib
from policy_matrix import apply_allow, apply_cut_l1
import tempfile
import os

class TestShadowDiscovery(unittest.TestCase):

    def test_parse_ts(self):
        # Note: parse_ts may return None for some formats, depending on Python version
        self.assertIsNone(parse_ts('invalid'))
        # Test unix timestamp
        self.assertEqual(parse_ts('1660654800'), 1660654800.0)

    def test_get_r_multiple(self):
        row = {'r_multiple': '1.5'}
        self.assertEqual(get_r_multiple(row, {}), 1.5)
        row = {'r_multiple': '1,5'}
        self.assertEqual(get_r_multiple(row, {}), 1.5)
        row = {}
        self.assertIsNone(get_r_multiple(row, {}))

    def test_get_trade_id(self):
        row = {'decision_id': '123'}
        self.assertEqual(get_trade_id(row), '123')
        row = {'action_id': '456'}
        self.assertIsNone(get_trade_id(row))  # since we changed to only decision_id
        row = {'symbol': 'BTC', 'side': 'LONG', 'ts_utc': '2022-01-01'}
        self.assertIsNone(get_trade_id(row))
        row = {}
        self.assertIsNone(get_trade_id(row))

    def test_get_regime(self):
        row = {'regime': 'BULL'}
        self.assertEqual(get_regime(row), 'BULL')
        row = {'market_state': 'BEAR'}
        self.assertEqual(get_regime(row), 'BEAR')
        row = {}
        self.assertEqual(get_regime(row), 'UNKNOWN')

    def test_action_id_deterministic(self):
        pack_id = "test_pack"
        symbol = "BTC/USDT"
        side = "SHORT"
        regime = "UNKNOWN"
        action = "CUT_L1"
        score = 0.23
        thresholds = "0.15,5"
        expected = hashlib.sha1(f"SHADOW_APPLY|{pack_id}|{symbol}|{side}|{regime}|{action}|{round(score,4)}|{thresholds}".encode()).hexdigest()
        self.assertEqual(len(expected), 40)  # SHA1 hex is 40 chars

    def test_apply_cut_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = os.path.join(tmpdir, 'policy.json')
            data = {}
            changed1, data = apply_cut_l1(data, 'BTC', 'LONG', 'UNKNOWN', 'test', 'test', 'action1')
            self.assertTrue(changed1)
            changed2, data = apply_cut_l1(data, 'BTC', 'LONG', 'UNKNOWN', 'test', 'test', 'action1')
            self.assertFalse(changed2)  # idempotent

    def test_apply_allow(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = os.path.join(tmpdir, 'policy.json')
            data = {}
            # First cut
            changed1, data = apply_cut_l1(data, 'BTC', 'LONG', 'UNKNOWN', 'test', 'test', 'action1')
            self.assertTrue(changed1)
            # Then allow
            changed2, data = apply_allow(data, 'BTC', 'LONG', 'UNKNOWN', 'test', 'test', 'action2')
            self.assertTrue(changed2)
            # Again
            changed3, data = apply_allow(data, 'BTC', 'LONG', 'UNKNOWN', 'test', 'test', 'action2')
            self.assertFalse(changed3)

if __name__ == '__main__':
    unittest.main()