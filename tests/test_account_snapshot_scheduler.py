import unittest
from unittest.mock import patch, MagicMock
import tempfile
import pathlib
import json
from datetime import datetime, timedelta, timezone
from core.account_snapshot import AccountSnapshot, AccountHealthState
from tools.run_service import perform_account_snapshot
import exchange_client
import tg_notify
import account_manager


class TestAccountSnapshotScheduler(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.config_path = pathlib.Path(self.temp_dir) / 'config.yaml'
        self.config_path.write_text("""
account_snapshot:
  enabled: true
  interval_sec: 300
  stale_sec: 900
  fail_pause: true
  recover_resume: true
  tg_dedupe_sec: 600
  max_consecutive_fail: 2
  request_timeout_sec: 10
""")

    def test_success_snapshot(self):
        """Test successful snapshot updates health state."""
        # Mock client
        mock_client = MagicMock(spec=exchange_client.ExchangeClient)
        snapshot = AccountSnapshot(
            account_id='test_acc',
            market='USD-M Futures',
            equity=1000.0,
            free_margin=500.0,
            positions=2,
            can_trade=True,
            ts_utc=datetime.now(timezone.utc),
            source='ENV',
            profile=None
        )
        mock_client.fetch_account_snapshot.return_value = snapshot
        mock_client.api_reason = 'SUCCESS'

        # Mock account_mgr
        mock_account_mgr = MagicMock(spec=account_manager.AccountManager)
        mock_account_mgr.get_account_config.return_value = {
            'api_source': 'ENV',
            'api_profile_name': None
        }

        # Mock notifier
        mock_notifier = MagicMock(spec=tg_notify.TGNotifier)

        # Health state
        health = AccountHealthState(
            last_ok_ts_utc=None,
            last_snapshot_ts_utc=None,
            consecutive_fail=0,
            status="UNKNOWN",
            last_reason=None,
            last_alert_ts=None
        )

        cfg = {'enabled': True, 'tg_dedupe_sec': 600, 'max_consecutive_fail': 2}

        perform_account_snapshot('test_acc', mock_client, health, cfg, mock_notifier, 'test_run', mock_account_mgr)

        self.assertEqual(health.status, "OK")
        self.assertEqual(health.consecutive_fail, 0)
        self.assertIsNotNone(health.last_ok_ts_utc)
        mock_client.fetch_account_snapshot.assert_called_once()

    def test_failure_single(self):
        """Test single failure doesn't set LOST."""
        mock_client = MagicMock(spec=exchange_client.ExchangeClient)
        mock_client.fetch_account_snapshot.return_value = None
        mock_client.api_reason = 'NETWORK_ERROR'

        mock_account_mgr = MagicMock(spec=account_manager.AccountManager)
        mock_account_mgr.get_account_config.return_value = {
            'api_source': 'ENV',
            'api_profile_name': None
        }

        mock_notifier = MagicMock(spec=tg_notify.TGNotifier)

        health = AccountHealthState(
            last_ok_ts_utc=None,
            last_snapshot_ts_utc=None,
            consecutive_fail=0,
            status="OK",
            last_reason=None,
            last_alert_ts=None
        )

        cfg = {'enabled': True, 'tg_dedupe_sec': 600, 'max_consecutive_fail': 2}

        perform_account_snapshot('test_acc', mock_client, health, cfg, mock_notifier, 'test_run', mock_account_mgr)

        self.assertEqual(health.status, "OK")  # Still OK
        self.assertEqual(health.consecutive_fail, 1)
        mock_notifier.send_alert.assert_not_called()

    def test_failure_multiple_sets_lost(self):
        """Test multiple failures set LOST and pause."""
        mock_client = MagicMock(spec=exchange_client.ExchangeClient)
        mock_client.fetch_account_snapshot.return_value = None
        mock_client.api_reason = 'NETWORK_ERROR'

        mock_account_mgr = MagicMock(spec=account_manager.AccountManager)
        mock_account_mgr.get_account_config.return_value = {
            'api_source': 'ENV',
            'api_profile_name': None
        }

        mock_notifier = MagicMock(spec=tg_notify.TGNotifier)

        health = AccountHealthState(
            last_ok_ts_utc=None,
            last_snapshot_ts_utc=None,
            consecutive_fail=1,  # Already 1
            status="OK",
            last_reason=None,
            last_alert_ts=None
        )

        cfg = {'enabled': True, 'tg_dedupe_sec': 600, 'max_consecutive_fail': 2, 'fail_pause': True}

        with patch('pathlib.Path') as mock_path:
            mock_pause_file = MagicMock()
            mock_auto_pause_file = MagicMock()
            mock_path.return_value.exists.return_value = False
            mock_path.return_value.touch = MagicMock()
            mock_path.return_value.unlink = MagicMock()

            perform_account_snapshot('test_acc', mock_client, health, cfg, mock_notifier, 'test_run', mock_account_mgr)

        self.assertEqual(health.status, "LOST")
        self.assertEqual(health.consecutive_fail, 2)
        mock_notifier.send_alert.assert_called_once()

    def test_recovery_resumes(self):
        """Test recovery from LOST resumes auto-pause."""
        mock_client = MagicMock(spec=exchange_client.ExchangeClient)
        snapshot = AccountSnapshot(
            account_id='test_acc',
            market='USD-M Futures',
            equity=1000.0,
            free_margin=500.0,
            positions=0,
            can_trade=True,
            ts_utc=datetime.now(timezone.utc),
            source='ENV',
            profile=None
        )
        mock_client.fetch_account_snapshot.return_value = snapshot
        mock_client.api_reason = 'SUCCESS'

        mock_account_mgr = MagicMock(spec=account_manager.AccountManager)
        mock_account_mgr.get_account_config.return_value = {
            'api_source': 'ENV',
            'api_profile_name': None
        }

        mock_notifier = MagicMock(spec=tg_notify.TGNotifier)

        health = AccountHealthState(
            last_ok_ts_utc=None,
            last_snapshot_ts_utc=None,
            consecutive_fail=0,
            status="LOST",  # Was lost
            last_reason='NETWORK_ERROR',
            last_alert_ts=datetime.now(timezone.utc) - timedelta(seconds=700)  # Old enough
        )

        cfg = {'enabled': True, 'tg_dedupe_sec': 600, 'recover_resume': True}

        with patch('pathlib.Path') as mock_path:
            mock_pause_file = MagicMock()
            mock_auto_pause_file = MagicMock()
            mock_path.return_value.exists.return_value = True  # auto-pause exists
            mock_path.return_value.unlink = MagicMock()

            perform_account_snapshot('test_acc', mock_client, health, cfg, mock_notifier, 'test_run', mock_account_mgr)

        self.assertEqual(health.status, "OK")
        mock_notifier.send_alert.assert_called_once_with({
            "type": "ACCOUNT",
            "reason": "RECOVERED",
            "account_id": "test_acc",
            "details": "equity=1000.00 positions=0"
        })

    def test_manual_pause_not_resumed(self):
        """Test that manual pause (no auto file) is not resumed."""
        mock_client = MagicMock(spec=exchange_client.ExchangeClient)
        snapshot = AccountSnapshot(
            account_id='test_acc',
            market='USD-M Futures',
            equity=1000.0,
            free_margin=500.0,
            positions=0,
            can_trade=True,
            ts_utc=datetime.now(timezone.utc),
            source='ENV',
            profile=None
        )
        mock_client.fetch_account_snapshot.return_value = snapshot

        mock_account_mgr = MagicMock(spec=account_manager.AccountManager)
        mock_account_mgr.get_account_config.return_value = {
            'api_source': 'ENV',
            'api_profile_name': None
        }

        mock_notifier = MagicMock(spec=tg_notify.TGNotifier)

        health = AccountHealthState(
            last_ok_ts_utc=None,
            last_snapshot_ts_utc=None,
            consecutive_fail=0,
            status="LOST",
            last_reason='NETWORK_ERROR',
            last_alert_ts=datetime.now(timezone.utc) - timedelta(seconds=700)
        )

        cfg = {'enabled': True, 'tg_dedupe_sec': 600, 'recover_resume': True}

        with patch('pathlib.Path') as mock_path:
            mock_pause_file = MagicMock()
            mock_auto_pause_file = MagicMock()
            mock_path.return_value.exists.return_value = False  # No auto file
            mock_path.return_value.unlink = MagicMock()

            perform_account_snapshot('test_acc', mock_client, health, cfg, mock_notifier, 'test_run', mock_account_mgr)

        # Should not try to unlink pause files
        mock_pause_file.unlink.assert_not_called()
        mock_auto_pause_file.unlink.assert_not_called()


if __name__ == '__main__':
    unittest.main()