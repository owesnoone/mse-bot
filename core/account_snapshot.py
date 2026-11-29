from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass
class AccountSnapshot:
    account_id: str
    market: str                 # "USD-M Futures"
    equity: float               # totalWalletBalance
    free_margin: float          # availableBalance
    positions: int              # count non-zero positions
    can_trade: bool
    ts_utc: datetime
    source: str                 # ENV/FILE (из resolver)
    profile: str | None
    open_orders_count: int | None = None


@dataclass
class AccountHealthState:
    last_ok_ts_utc: datetime | None
    last_snapshot_ts_utc: datetime | None
    consecutive_fail: int
    status: Literal["OK", "LOST", "UNKNOWN"]
    last_reason: str | None
    last_alert_ts: datetime | None = None