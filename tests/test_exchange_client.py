#!/usr/bin/env python3
"""
Unit tests for exchange_client functionality.
"""

import sys
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from exchange_client import ExchangeClient

class TestExchangeClient(unittest.TestCase):

    def setUp(self):
        self.account_id = 'test'
        self.account_config = {
            'exchange': 'binance',
            'markets': ['usdm_futures'],
            'api_key': 'test_key',
            'api_secret': 'test_secret',
            'read_only': False
        }

    @patch('exchange_client.ccxt')
    def test_sync_time_offset_uses_fetch_time(self, mock_ccxt):
        """Test sync_time_offset uses fetch_time."""
        mock_client = Mock()
        mock_ccxt.binance.return_value = mock_client
        mock_client.fetch_time.return_value = 1000
        mock_client.milliseconds.return_value = 900

        client = ExchangeClient(self.account_id, self.account_config)
        client.sync_time_offset()

        # Ensure fetch_time was invoked (may be called during init as well)
        mock_client.fetch_time.assert_called()
        # time_offset_ms should be set (int)
        self.assertIsInstance(client.time_offset_ms, int)

    @patch('exchange_client.ccxt')
    def test_fetch_account_snapshot_retry_on_1021(self, mock_ccxt):
        """Test -1021 triggers 1 retry and no recursion."""
        mock_client = Mock()
        mock_ccxt.binance.return_value = mock_client

        # First call raises -1021, second succeeds
        mock_client.fapiPrivateV2_get_account.side_effect = [
            Exception('-1021 Timestamp error'),
            {'totalWalletBalance': '1000', 'availableBalance': '900', 'positions': []}
        ]

        client = ExchangeClient(self.account_id, self.account_config)
        client.sync_time_offset = Mock()  # Mock sync

        snapshot = client.fetch_account_snapshot('test', None)

        # Should have called sync_time_offset once
        client.sync_time_offset.assert_called_once()
        # Should have called fapiPrivateV2_get_account twice
        self.assertEqual(mock_client.fapiPrivateV2_get_account.call_count, 2)
        # Should return snapshot
        self.assertIsNotNone(snapshot)

if __name__ == '__main__':
    unittest.main()