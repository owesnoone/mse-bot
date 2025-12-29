import unittest
from tools.shadow_eval import compute_verdict
import argparse

class TestShadowEval(unittest.TestCase):

    def test_verdict_keep_revert_inconclusive(self):
        # Mock args
        args = argparse.Namespace(
            min_trades=80,
            delta_E=0.05,
            max_exec_drop_pct=0.30
        )

        # KEEP: improved E, sufficient trades
        baseline = {'close_exec_total': 100, 'expectancy': 0.1}
        shadow = {'close_exec_total': 90, 'expectancy': 0.16}
        verdict, reason = compute_verdict(baseline, shadow, args)
        self.assertEqual(verdict, 'KEEP')

        # REVERT: worsened E
        shadow = {'close_exec_total': 90, 'expectancy': 0.04}
        verdict, reason = compute_verdict(baseline, shadow, args)
        self.assertEqual(verdict, 'REVERT')

        # INCONCLUSIVE: insufficient trades
        baseline = {'close_exec_total': 50, 'expectancy': 0.1}
        shadow = {'close_exec_total': 50, 'expectancy': 0.16}
        verdict, reason = compute_verdict(baseline, shadow, args)
        self.assertEqual(verdict, 'INCONCLUSIVE')

        # INCONCLUSIVE: small E delta
        baseline = {'close_exec_total': 100, 'expectancy': 0.1}
        shadow = {'close_exec_total': 90, 'expectancy': 0.14}
        verdict, reason = compute_verdict(baseline, shadow, args)
        self.assertEqual(verdict, 'INCONCLUSIVE')

    def test_exec_drop_guard(self):
        args = argparse.Namespace(
            min_trades=80,
            delta_E=0.05,
            max_exec_drop_pct=0.30
        )

        baseline = {'close_exec_total': 100, 'expectancy': 0.1}
        # REVERT: exec drop too much
        shadow = {'close_exec_total': 60, 'expectancy': 0.16}
        verdict, reason = compute_verdict(baseline, shadow, args)
        self.assertEqual(verdict, 'REVERT')

        # KEEP: exec drop within limit
        shadow = {'close_exec_total': 75, 'expectancy': 0.16}
        verdict, reason = compute_verdict(baseline, shadow, args)
        self.assertEqual(verdict, 'KEEP')

if __name__ == '__main__':
    unittest.main()