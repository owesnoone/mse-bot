import csv
import json
import os
import time
from pathlib import Path
from typing import Dict, List, Any
from exchange_client import ExchangeClient

class LedgerManager:
    def __init__(self, account_id: str, client: ExchangeClient, logs_dir: str = 'logs'):
        self.account_id = account_id
        self.client = client
        self.ledger_file = Path(logs_dir) / f'ledger_{account_id}.csv'
        self.cursor_file = Path('runtime') / f'ledger_cursor_{account_id}.json'
        self.last_cursor = self.load_cursor()
        self.ensure_ledger_header()

    def load_cursor(self) -> Dict[str, Any]:
        if self.cursor_file.exists():
            with open(self.cursor_file, 'r') as f:
                return json.load(f)
        return {}

    def save_cursor(self, cursor: Dict[str, Any]):
        self.cursor_file.parent.mkdir(exist_ok=True)
        with open(self.cursor_file, 'w') as f:
            json.dump(cursor, f)

    def ensure_ledger_header(self):
        if not self.ledger_file.exists():
            with open(self.ledger_file, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(['ts_utc', 'account_id', 'txn_type', 'asset', 'amount', 'fee', 'txid', 'source', 'raw_json'])

    def append_ledger(self, txn_type: str, asset: str, amount: float, fee: float, txid: str, source: str, raw_json: str):
        with open(self.ledger_file, 'a', newline='') as f:
            writer = csv.writer(f)
            writer.writerow([
                time.time(),
                self.account_id,
                txn_type,
                asset,
                amount,
                fee,
                txid,
                source,
                raw_json
            ])

    def poll_deposits(self) -> List[Dict[str, Any]]:
        if not self.client.has_api:
            return []
        # Placeholder: implement actual deposit fetching
        return []

    def poll_withdrawals(self) -> List[Dict[str, Any]]:
        if not self.client.has_api:
            return []
        # Placeholder
        return []

    def poll_funding_fees(self) -> List[Dict[str, Any]]:
        if not self.client.has_api:
            return []
        # Placeholder
        return []

    def poll_transfers(self) -> List[Dict[str, Any]]:
        if not self.client.has_api:
            return []
        # Placeholder
        return []

    def poll_and_emit(self, emit_event_fn):
        # Poll and emit events
        for txn in self.poll_deposits():
            self.append_ledger('DEPOSIT', txn['asset'], txn['amount'], 0, txn['txid'], 'exchange', json.dumps(txn))
            emit_event_fn({
                'ts_utc': time.time(),
                'run_id': '',  # Will be set
                'account_id': self.account_id,
                'event_type': 'DEPOSIT',
                'payload': json.dumps(txn)
            })
        # Similarly for others
        # Update cursor
        self.save_cursor({'last_poll': time.time()})