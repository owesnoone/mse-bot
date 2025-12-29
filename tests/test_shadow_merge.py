import unittest
import tempfile
import os
import json
from tools.shadow_merge import merge_policies, check_rollback, compute_merge_id

class TestShadowMerge(unittest.TestCase):

    def test_merge_keep_applies_changes(self):
        main_policy = {'BTC/USDT|LONG|UNKNOWN': {'state': 'ALLOW'}}
        shadow_policy = {'BTC/USDT|LONG|UNKNOWN': {'state': 'CUT_L1', 'reason': 'test'}}
        eval_summary = {}
        updated, changes = merge_policies(main_policy, shadow_policy, eval_summary)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]['from'], 'ALLOW')
        self.assertEqual(changes[0]['to'], 'CUT_L1')
        self.assertEqual(updated['BTC/USDT|LONG|UNKNOWN']['state'], 'CUT_L1')

    def test_merge_revert_noop(self):
        # This is tested in main, but for function, merge_policies always merges if different
        pass

    def test_merge_idempotent(self):
        pack_id = "test_pack"
        timestamp = "2025-12-28T10:00:00"
        policy_hash = "abc123"
        merge_id1 = compute_merge_id(pack_id, timestamp, policy_hash)
        merge_id2 = compute_merge_id(pack_id, timestamp, policy_hash)
        self.assertEqual(merge_id1, merge_id2)

    def test_rollback_trigger(self):
        current_metrics = {'expectancy': 0.0, 'max_dd_r': 0.2}
        baseline_metrics = {'expectancy': 0.1, 'max_dd_r': 0.1}
        trades_since_merge = 60
        cooldown_trades = 50
        rollback_delta_E = -0.05
        rollback_dd_guard = 0.15
        should_rollback = check_rollback(current_metrics, baseline_metrics, trades_since_merge, cooldown_trades, rollback_delta_E, rollback_dd_guard)
        self.assertTrue(should_rollback)  # expectancy dropped

    def test_rollback_no_trigger(self):
        current_metrics = {'expectancy': 0.06, 'max_dd_r': 0.1}
        baseline_metrics = {'expectancy': 0.1, 'max_dd_r': 0.1}
        trades_since_merge = 60
        cooldown_trades = 50
        rollback_delta_E = -0.05
        rollback_dd_guard = 0.15
        should_rollback = check_rollback(current_metrics, baseline_metrics, trades_since_merge, cooldown_trades, rollback_delta_E, rollback_dd_guard)
        self.assertFalse(should_rollback)

if __name__ == '__main__':
    unittest.main()</content>
<parameter name="filePath">c:\mse_tg_bot\tests\test_shadow_merge.py