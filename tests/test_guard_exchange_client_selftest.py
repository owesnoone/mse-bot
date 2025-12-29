import unittest
from tools.live_lite_guard import self_test_exchange_client


class TestGuardExchangeClientSelftest(unittest.TestCase):

    def test_client_with_exchange_and_fetch(self):
        class MockClient:
            def __init__(self):
                self.exchange = "mock_exchange"
            
            def fetch_account_snapshot(self, *args, **kwargs):
                return {}
        
        ok, reason = self_test_exchange_client(MockClient())
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_client_missing_exchange(self):
        class MockClient:
            def fetch_account_snapshot(self, *args, **kwargs):
                return {}
        
        ok, reason = self_test_exchange_client(MockClient())
        self.assertFalse(ok)
        self.assertEqual(reason, "EXCHANGE_CLIENT_API_MISMATCH:exchange")

    def test_client_missing_fetch_account_snapshot(self):
        class MockClient:
            def __init__(self):
                self.exchange = "mock_exchange"
        
        ok, reason = self_test_exchange_client(MockClient())
        self.assertFalse(ok)
        self.assertEqual(reason, "EXCHANGE_CLIENT_API_MISMATCH:fetch_account_snapshot")


if __name__ == '__main__':
    unittest.main()