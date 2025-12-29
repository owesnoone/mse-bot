from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Dict, List
from datetime import datetime
from .ledger import Ledger, LedgerEntry


class EquityCurve:
    def __init__(self, equity_file: str = "logs/equity_curve.csv", ledger: Ledger = None):
        self.equity_file = Path(equity_file)
        self.equity_file.parent.mkdir(exist_ok=True)
        self.ledger = ledger
        self.start_equity: Dict[str, float] = {}  # account_id -> start_equity

    def set_start_equity(self, account_id: str, equity: float):
        """Set starting equity for account."""
        self.start_equity[account_id] = equity

    def update_from_ledger(self):
        """Rebuild equity curve from ledger entries for all accounts."""
        if not self.ledger:
            return

        entries = self.ledger.entries
        if not entries:
            return

        # Group entries by account_id
        grouped: Dict[str, List[LedgerEntry]] = {}
        for e in entries:
            grouped.setdefault(e.account_id, []).append(e)

        # Prepare output rows
        rows: List[List] = []
        for account_id, acc_entries in grouped.items():
            current_eq = self.start_equity.get(account_id, 0.0)
            for entry in sorted(acc_entries, key=lambda e: e.ts_utc):
                delta = entry.amount_usd
                current_eq += delta
                rows.append([
                    entry.ts_utc.isoformat(),
                    account_id,
                    current_eq,
                    delta,
                    entry.type,
                    entry.ref_id
                ])

        # Rewrite file (utf-8, no BOM)
        with open(self.equity_file, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(["ts_utc", "account_id", "equity_usd", "delta_usd", "type", "ref_id"])
            writer.writerows(rows)

    def update_curve(self, account_id: str):
        """Update equity curve for account based on ledger."""
        if not self.ledger:
            return

        entries = self.ledger.get_entries(account_id)
        if not entries:
            return

        start_eq = self.start_equity.get(account_id, 0.0)
        current_eq = start_eq

        exists = self.equity_file.exists()
        with open(self.equity_file, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            if not exists:
                writer.writerow(["ts_utc", "account_id", "equity_usd", "delta_usd", "type", "ref_id"])

            for entry in sorted(entries, key=lambda e: e.ts_utc):
                delta = entry.amount_usd
                current_eq += delta
                writer.writerow([
                    entry.ts_utc.isoformat(),
                    account_id,
                    current_eq,
                    delta,
                    entry.type,
                    entry.ref_id
                ])

    def get_current_equity(self, account_id: str) -> float:
        """Get current equity for account."""
        start_eq = self.start_equity.get(account_id, 0.0)
        if self.ledger:
            return start_eq + self.ledger.get_cumulative_equity(account_id)
        return start_eq