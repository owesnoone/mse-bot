import unittest
import tempfile
import os
import json
from account_manager import AccountManager
from exchange_client import ExchangeClient
from ledger_manager import LedgerManager

class TestExchangeVisibility(unittest.TestCase):

    def test_account_manager_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = os.path.join(tmp, 'accounts.yaml')
            with open(config_path, 'w') as f:
                f.write("""
accounts:
  test_acc:
    exchange: binance
    markets: [spot]
    api_key_env: TEST_KEY
    api_secret_env: TEST_SECRET
    read_only: true
""")
            mgr = AccountManager(config_path)
            self.assertEqual(mgr.get_active_accounts(), ['test_acc'])
            cfg = mgr.get_account_config('test_acc')
            self.assertEqual(cfg['exchange'], 'binance')

    def test_exchange_client_no_api(self):
        cfg = {
            'exchange': 'binance',
            'markets': ['spot'],
            'api_key_env': 'MISSING_KEY',
            'api_secret_env': 'MISSING_SECRET',
            'read_only': True
        }
        client = ExchangeClient('test', cfg)
        self.assertFalse(client.has_api)
        perms = client.get_permissions()
        self.assertEqual(perms['api_status'], 'NO_API')
        snapshot = client.get_account_snapshot()
        self.assertIn('NO_API', json.dumps(snapshot))

    def test_ledger_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, 'runtime'))
            os.makedirs(os.path.join(tmp, 'logs'))
            cfg = {'exchange': 'binance', 'markets': ['spot'], 'read_only': True}
            client = ExchangeClient('test', cfg)
            ledger = LedgerManager('test', client, os.path.join(tmp, 'logs'))
            cursor = ledger.load_cursor()
            self.assertEqual(cursor, {})
            ledger.save_cursor({'last': 123})
            cursor = ledger.load_cursor()
            self.assertEqual(cursor['last'], 123)

if __name__ == '__main__':
    unittest.main()