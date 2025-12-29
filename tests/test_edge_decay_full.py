import os
import tempfile
import unittest

from core.edge_decay import EdgeDecay


class EdgeDecayFullTests(unittest.TestCase):
    def _engine(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        path = os.path.join(tmpdir.name, "state.json")
        eng = EdgeDecay(state_path=path)
        return eng, path

    def _feed(self, eng: EdgeDecay, vals: list[float], symbol="BTC/USDT", side="LONG"):
        snap = {}
        for v in vals:
            snap = eng.update_on_close(symbol, side, v, "t")
        return snap

    def test_insufficient_data_no_trigger(self):
        eng, _ = self._engine()
        snap = self._feed(eng, [0.1] * 10)
        self.assertFalse(snap["trigger_A"])
        self.assertFalse(snap["trigger_B"])
        self.assertFalse(snap["governance_triggered"])

    def test_baseline_set_when_healthy(self):
        eng, _ = self._engine()
        vals = [0.3] * 100
        snap = self._feed(eng, vals)
        self.assertTrue(snap["baseline_set"])
        self.assertIn("baseline_E100", snap["baseline"])

    def test_trigger_a_on_low_e50(self):
        eng, _ = self._engine()
        vals = [-0.5] * 60
        snap = self._feed(eng, vals)
        self.assertTrue(snap["trigger_A"])

    def test_trigger_b_on_distribution_shift(self):
        eng, _ = self._engine()
        # healthy baseline
        self._feed(eng, [0.3] * 100)
        # now shift: small wins, bigger losses
        vals = [0.05] * 50 + [-0.5] * 50
        snap = self._feed(eng, vals)
        self.assertTrue(snap["trigger_B"])

    def test_governance_requires_a_and_b_when_c_disabled(self):
        eng, _ = self._engine()
        self._feed(eng, [0.3] * 100)  # baseline
        vals = [-0.5] * 60  # trigger A
        snap = self._feed(eng, vals)
        self.assertTrue(snap["trigger_A"])
        # trigger B not necessarily hit; governance should be False unless both
        self.assertFalse(snap["governance_triggered"])
        # now force B by big loss shift
        vals2 = [0.05] * 50 + [-1.0] * 50
        snap2 = self._feed(eng, vals2)
        self.assertTrue(snap2["governance_triggered"])
        blocked, _ = eng.is_blocked("BTC/USDT", "LONG")
        self.assertTrue(blocked)

    def test_is_blocked_after_cut(self):
        eng, _ = self._engine()
        self._feed(eng, [0.3] * 100)
        self._feed(eng, [0.05] * 50 + [-1.0] * 50)
        blocked, reason = eng.is_blocked("BTC/USDT", "LONG")
        self.assertTrue(blocked)
        self.assertEqual(reason, "EDGE_DECAY_L1")

    def test_persistence_baseline_and_cuts(self):
        eng, path = self._engine()
        self._feed(eng, [0.3] * 100)
        self._feed(eng, [0.05] * 50 + [-1.0] * 50)
        # reload
        eng2 = EdgeDecay(state_path=path)
        eng2.load()
        blocked, _ = eng2.is_blocked("BTC/USDT", "LONG")
        self.assertTrue(blocked)
        self.assertIn("baseline_E100", eng2.baseline)


if __name__ == "__main__":
    unittest.main()
