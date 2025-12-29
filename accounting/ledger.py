from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Literal, Any
from pathlib import Path

from core.typing_utils import NumericParseError, normalize_ledger_amount


LedgerEntryType = Literal["DEPOSIT", "WITHDRAW", "FUNDING", "FEES", "TRADE_PNL", "ADJUSTMENT"]


@dataclass
class LedgerEntry:
    ts_utc: datetime
    type: LedgerEntryType
    account_id: str
    symbol: str
    amount_usd: float
    currency: str
    ref_id: str
    source: str
    meta_json: str


class Ledger:
    def __init__(self, ledger_file: str = "logs/ledger.csv", on_error: Optional[Callable[[dict], None]] = None):
        self.ledger_file = Path(ledger_file)
        self.ledger_file.parent.mkdir(exist_ok=True)
        self.ref_ids: set[str] = set()  # For dedupe
        self.entries: List[LedgerEntry] = []
        self.on_error = on_error
        self._load_existing()

    def _load_existing(self):
        """Load existing ledger and ref_ids."""
        if not self.ledger_file.exists():
            return
        with open(self.ledger_file, 'r', newline='', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            for row in reader:
                ref_id = row.get('ref_id', '')
                if ref_id:
                    self.ref_ids.add(ref_id)
                try:
                    ts_raw = row.get('ts_utc')
                    ts = datetime.fromisoformat(ts_raw) if ts_raw else None
                    amount = normalize_ledger_amount('amount_usd', row.get('amount_usd', 0))
                    entry = LedgerEntry(
                        ts_utc=ts if ts else datetime.now(timezone.utc),
                        type=row.get('type', ''),
                        account_id=row.get('account_id', ''),
                        symbol=row.get('symbol', ''),
                        amount_usd=amount,
                        currency=row.get('currency', ''),
                        ref_id=ref_id,
                        source=row.get('source', ''),
                        meta_json=row.get('meta_json', '{}') or '{}'
                    )
                    self.entries.append(entry)
                except NumericParseError as exc:
                    self._emit_parse_error({'event_type': 'LEDGER_PARSE_INVALID', 'field': exc.field, 'raw_value': exc.raw})
                    continue
                except Exception as exc:  # noqa: BLE001
                    self._emit_parse_error({'event_type': 'LEDGER_PARSE_INVALID', 'field': 'ts_utc', 'raw_value': row.get('ts_utc', None), 'hint': str(exc)})
                    continue

    def add_entry(self, entry: LedgerEntry) -> bool:
        """Add entry if ref_id not exists. Returns True if added."""
        if entry.ref_id in self.ref_ids:
            print(f"LEDGER_DEDUPE ref_id={entry.ref_id}")
            return False

        self.ref_ids.add(entry.ref_id)
        self.entries.append(entry)

        # Append to CSV
        exists = self.ledger_file.exists()
        with open(self.ledger_file, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            if not exists:
                writer.writerow([
                    "ts_utc", "type", "account_id", "symbol", "amount_usd",
                    "currency", "ref_id", "source", "meta_json"
                ])
            writer.writerow([
                entry.ts_utc.isoformat(),
                entry.type,
                entry.account_id,
                entry.symbol,
                entry.amount_usd,
                entry.currency,
                entry.ref_id,
                entry.source,
                entry.meta_json
            ])
        return True

    def _emit_parse_error(self, payload: dict[str, Any]):
        if self.on_error:
            try:
                self.on_error(payload)
            except Exception:
                pass
        else:
            reason = payload.get('field')
            raw_value = payload.get('raw_value')
            print(f"LEDGER_PARSE_INVALID field={reason} raw={raw_value}")

    def get_cumulative_equity(self, account_id: str) -> float:
        """Get current equity for account from ledger."""
        total = 0.0
        for entry in self.entries:
            if entry.account_id == account_id:
                total += entry.amount_usd
        return total

    def get_entries(self, account_id: str, entry_type: Optional[LedgerEntryType] = None) -> List[LedgerEntry]:
        """Get entries for account, optionally filtered by type."""
        return [
            e for e in self.entries
            if e.account_id == account_id and (entry_type is None or e.type == entry_type)
        ]