"""Exercise the exchange adapter with a stubbed transport."""

import unittest
from unittest.mock import call, patch

from exchange_client import ExchangeClient


class TestExchangeClient(unittest.TestCase):
    def setUp(self):
        self.account = {
            "exchange": "binance",
            "markets": ["usdm_futures"],
            "api_key": "fixture-key",
            "api_secret": "fixture-secret",
        }
        self.account_response = {
            "totalWalletBalance": "1000",
            "availableBalance": "900",
            "canTrade": True,
            "positions": [],
        }

    @patch("exchange_client.requests.get")
    @patch("exchange_client.ccxt")
    def test_sync_time_offset_uses_server_time(self, ccxt, request):
        request.return_value.json.return_value = {"serverTime": 1000}
        with patch("time.time", return_value=0.9):
            client = ExchangeClient("test", self.account, skip_validation=True)
        request.assert_called_once()
        ccxt.binance.assert_called_once()
        self.assertEqual(client.time_offset_ms, 100)

    @patch.object(ExchangeClient, "sync_time_offset")
    @patch("exchange_client.ccxt")
    def test_clock_error_retries_once_and_preserves_open_orders(self, ccxt, sync):
        transport = ccxt.binance.return_value
        transport.request.side_effect = [
            Exception("-1021 Timestamp error"), self.account_response,
            [{"id": "regular"}], [{"id": "conditional"}],
        ]
        client = ExchangeClient("test", self.account, skip_validation=True)
        sync.reset_mock()

        snapshot = client.get_account_snapshot("LIVE_LITE_GUARD")

        sync.assert_called_once()
        self.assertEqual(transport.request.call_args_list, [
            call("account", api="fapiPrivateV2", method="GET", params={}),
            call("account", api="fapiPrivateV2", method="GET", params={}),
            call("openOrders", api="fapiPrivate", method="GET", params={}),
            call("openAlgoOrders", api="fapiPrivate", method="GET", params={}),
        ])
        self.assertEqual(snapshot["open_orders_count"], 2)

    @patch.object(ExchangeClient, "sync_time_offset")
    @patch("exchange_client.ccxt")
    def test_unavailable_orders_are_not_reported_as_zero(self, ccxt, _sync):
        transport = ccxt.binance.return_value
        transport.request.side_effect = [self.account_response, [], RuntimeError("fixture request failure")]
        client = ExchangeClient("test", self.account, skip_validation=True)

        snapshot = client.get_account_snapshot("LIVE_LITE_GUARD")

        self.assertIsNone(snapshot["open_orders_count"])

    @patch.object(ExchangeClient, "sync_time_offset")
    @patch("exchange_client.ccxt")
    def test_invalid_position_inventory_fails_snapshot(self, ccxt, _sync):
        transport = ccxt.binance.return_value
        transport.request.return_value = dict(self.account_response, positions=[{"positionAmt": "NaN"}])
        client = ExchangeClient("test", self.account, skip_validation=True)

        self.assertIsNone(client.get_account_snapshot("LIVE_LITE_GUARD"))
        transport.request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
