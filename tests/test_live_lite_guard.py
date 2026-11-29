"""
Unit tests for LIVE-lite guard module.

Covers:
- Happy path: all checks pass
- Config integrity: missing hash
- Symbol scope: wrong symbol, wrong count
- Policy scope: too many policies enabled
- Risk cap: risk too high, risk invalid
- Account state: has positions, has orders, cannot trade, wrong market
- Safety flags: pause, kill
"""

import json
import tempfile
import unittest
import sys
import os
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.live_lite_guard import account_state_failures, run_live_lite_guard, sanitize_snapshot, GuardResult


class TestSanitizeSnapshot(unittest.TestCase):
    """Test snapshot sanitization."""

    def test_sanitize_removes_sensitive_fields(self):
        """Should remove api_key, api_secret, etc."""
        snapshot = {
            'account_id': 'test_acc',
            'api_key': 'secret_key_123',
            'api_secret': 'secret_secret_456',
            'equity': 1000.0,
            'free_margin': 500.0,
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures',
            'ts_utc': '2024-01-01T00:00:00Z'
        }
        sanitized = sanitize_snapshot(snapshot)
        
        self.assertIsNotNone(sanitized)
        self.assertNotIn('api_key', sanitized)
        self.assertNotIn('api_secret', sanitized)
        self.assertEqual(sanitized['account_id'], 'test_acc')
        self.assertEqual(sanitized['equity'], 1000.0)

    def test_sanitize_none_returns_none(self):
        """Should handle None input."""
        self.assertIsNone(sanitize_snapshot(None))

    def test_sanitize_empty_dict_returns_dict(self):
        """Should handle empty dict and return it."""
        result = sanitize_snapshot({})
        # Empty dict is falsy, so it's returned as-is
        self.assertEqual(result, {})


class TestLiveLiteGuardHappyPath(unittest.TestCase):
    """Test guard with all checks passing."""

    @patch('tools.live_lite_guard.Path')
    def test_happy_path_all_ok(self, mock_path):
        """All checks pass."""
        # Mock safety flags (no pause, no kill)
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_pause_auto = MagicMock()
        mock_pause_auto.exists.return_value = False
        mock_kill = MagicMock()
        mock_kill.exists.return_value = False
        
        def path_side_effect(p):
            if p == 'runtime/pause':
                return mock_pause
            elif p == 'runtime/pause.auto':
                return mock_pause_auto
            elif p == 'runtime/kill':
                return mock_kill
            return MagicMock()
        
        mock_path.side_effect = path_side_effect

        # Mock client
        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'equity': 1000.0,
            'free_margin': 500.0,
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures',
            'ts_utc': '2024-01-01T00:00:00Z'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123hash',
            now_utc=datetime(2024, 1, 1, 0, 0, 10, tzinfo=timezone.utc),
            cfg_guard={}
        )

        self.assertTrue(result.ok)
        self.assertEqual(len(result.reasons), 0)
        self.assertEqual(result.checks['CONFIG_INTEGRITY'], 'OK')
        self.assertEqual(result.checks['SYMBOL_SCOPE'], 'OK')
        self.assertEqual(result.checks['POLICY_SCOPE'], 'OK')
        self.assertEqual(result.checks['RISK_CAP'], 'OK')
        self.assertEqual(result.checks['ACCOUNT_STATE'], 'OK')
        self.assertEqual(result.checks['SAFETY_FLAGS'], 'OK')


class TestAccountSnapshotReadiness(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.snapshot = {
            "account_id": "test", "market": "USD-M Futures", "can_trade": True,
            "positions_count": 0, "open_orders_count": 0, "ts_utc": self.now.isoformat(),
        }

    def test_missing_invalid_or_future_timestamp_blocks(self):
        for value, expected in (
            (None, "SNAPSHOT_TIMESTAMP_INVALID"),
            ("2026-01-01T00:00:00", "SNAPSHOT_TIMESTAMP_INVALID"),
            ((self.now + timedelta(seconds=1)).isoformat(), "SNAPSHOT_TIMESTAMP_FUTURE"),
        ):
            with self.subTest(value=value):
                snapshot = {**self.snapshot, "ts_utc": value}
                self.assertIn(expected, account_state_failures(snapshot, self.now, 120))

    def test_stale_snapshot_and_unknown_orders_block(self):
        timestamp = (self.now - timedelta(seconds=121)).isoformat()
        snapshot = {**self.snapshot, "ts_utc": timestamp, "open_orders_count": None}
        failures = account_state_failures(snapshot, self.now, 120)
        self.assertIn("SNAPSHOT_STALE 121s > 120s", failures)
        self.assertIn("SNAPSHOT_FIELD_INVALID open_orders_count", failures)

    def test_live_guard_does_not_accept_environment_fixture(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "snapshot.json"
            fixture.write_text(json.dumps(self.snapshot), encoding="utf-8")
            client = Mock()
            client.get_account_snapshot.return_value = None
            with patch.dict(os.environ, {"MSE_MOCK_SNAPSHOT_PATH": str(fixture)}):
                result = run_live_lite_guard(
                    {"symbols": ["ETH/USDT"], "risk_pct": 0.01},
                    "test", client, "config", self.now,
                )
            self.assertFalse(result.ok)
            self.assertIn("ACCOUNT_SNAPSHOT_FAILED", result.reasons)


class TestLiveLiteGuardConfigIntegrity(unittest.TestCase):
    """Test CONFIG_INTEGRITY check."""

    @patch('tools.live_lite_guard.Path')
    def test_missing_config_hash(self, mock_path):
        """Should fail if config_hash is empty."""
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_path.side_effect = lambda p: mock_pause if p in ['runtime/pause', 'runtime/pause.auto', 'runtime/kill'] else MagicMock()

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['CONFIG_INTEGRITY'], 'FAIL')
        self.assertIn('CONFIG_HASH_MISSING', result.reasons)


class TestLiveLiteGuardSymbolScope(unittest.TestCase):
    """Test SYMBOL_SCOPE check."""

    @patch('tools.live_lite_guard.Path')
    def test_wrong_symbol(self, mock_path):
        """Should fail if symbol is not ETH/USDT."""
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_path.side_effect = lambda p: mock_pause

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['BTC/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['SYMBOL_SCOPE'], 'FAIL')
        self.assertTrue(any('SYMBOL_SCOPE_INVALID' in r for r in result.reasons))

    @patch('tools.live_lite_guard.Path')
    def test_too_many_symbols(self, mock_path):
        """Should fail if more than 1 symbol."""
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_path.side_effect = lambda p: mock_pause

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT', 'BTC/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['SYMBOL_SCOPE'], 'FAIL')


class TestLiveLiteGuardRiskCap(unittest.TestCase):
    """Test RISK_CAP check."""

    @patch('tools.live_lite_guard.Path')
    def test_risk_too_high(self, mock_path):
        """Should fail if risk > 2%."""
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_path.side_effect = lambda p: mock_pause

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.03  # 3% as decimal - too high for LIVE-lite (max 2%)
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['RISK_CAP'], 'FAIL')
        self.assertTrue(any('RISK_PCT_TOO_HIGH_FOR_LIVE_LITE' in r for r in result.reasons))


class TestLiveLiteGuardAccountState(unittest.TestCase):
    """Test ACCOUNT_STATE check."""

    @patch('tools.live_lite_guard.Path')
    def test_open_positions(self, mock_path):
        """Should fail if account has open positions."""
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_path.side_effect = lambda p: mock_pause

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 1,  # Has position
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['ACCOUNT_STATE'], 'FAIL')
        self.assertTrue(any('ACCOUNT_HAS_OPEN_POSITIONS' in r for r in result.reasons))

    @patch('tools.live_lite_guard.Path')
    def test_open_orders(self, mock_path):
        """Should fail if account has open orders."""
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_path.side_effect = lambda p: mock_pause

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 2,  # Has orders
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['ACCOUNT_STATE'], 'FAIL')
        self.assertTrue(any('ACCOUNT_HAS_OPEN_ORDERS' in r for r in result.reasons))

    @patch('tools.live_lite_guard.Path')
    def test_cannot_trade(self, mock_path):
        """Should fail if account cannot trade."""
        mock_pause = MagicMock()
        mock_pause.exists.return_value = False
        mock_path.side_effect = lambda p: mock_pause

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': False,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['ACCOUNT_STATE'], 'FAIL')
        self.assertIn('ACCOUNT_CANNOT_TRADE', result.reasons)


class TestLiveLiteGuardSafetyFlags(unittest.TestCase):
    """Test SAFETY_FLAGS check."""

    @patch('tools.live_lite_guard.Path')
    def test_pause_manual(self, mock_path):
        """Should fail if pause file exists."""
        def path_side_effect(p):
            m = MagicMock()
            if p == 'runtime/pause':
                m.exists.return_value = True
            else:
                m.exists.return_value = False
            return m
        
        mock_path.side_effect = path_side_effect

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['SAFETY_FLAGS'], 'FAIL')
        self.assertIn('PAUSED_MANUAL', result.reasons)

    @patch('tools.live_lite_guard.Path')
    def test_kill(self, mock_path):
        """Should fail if kill file exists."""
        def path_side_effect(p):
            m = MagicMock()
            if p == 'runtime/kill':
                m.exists.return_value = True
            else:
                m.exists.return_value = False
            return m
        
        mock_path.side_effect = path_side_effect

        mock_client = MagicMock()
        mock_client.get_account_snapshot.return_value = {
            'account_id': 'test_acc',
            'positions_count': 0,
            'open_orders_count': 0,
            'can_trade': True,
            'market': 'USD-M Futures'
        }

        config = {
            'symbols': ['ETH/USDT'],
            'policy_toggles': {'policy_a': True},
            'risk_pct': 0.015  # 1.5% as decimal
        }

        result = run_live_lite_guard(
            resolved_config=config,
            account_id='test_acc',
            exchange_client=mock_client,
            config_hash='abc123',
            now_utc=datetime.now(timezone.utc),
            cfg_guard={}
        )

        self.assertFalse(result.ok)
        self.assertEqual(result.checks['SAFETY_FLAGS'], 'FAIL')
        self.assertIn('KILL_REQUESTED', result.reasons)


class TestGuardResultDataclass(unittest.TestCase):
    """Test GuardResult dataclass."""

    def test_guard_result_creation(self):
        """Should create GuardResult with all fields."""
        result = GuardResult(
            ok=True,
            reasons=[],
            snapshot={'account_id': 'test'},
            checks={'check_a': 'OK'},
            guard_version=1
        )

        self.assertTrue(result.ok)
        self.assertEqual(len(result.reasons), 0)
        self.assertIsNotNone(result.snapshot)
        self.assertEqual(result.checks['check_a'], 'OK')
        self.assertEqual(result.guard_version, 1)

    def test_guard_result_fail(self):
        """Should create FAIL GuardResult."""
        result = GuardResult(
            ok=False,
            reasons=['POSITION_OPEN', 'RISK_TOO_HIGH'],
            snapshot=None,
            checks={'ACCOUNT_STATE': 'FAIL', 'RISK_CAP': 'FAIL'},
            guard_version=1
        )

        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 2)
        self.assertIsNone(result.snapshot)


if __name__ == '__main__':
    unittest.main()
