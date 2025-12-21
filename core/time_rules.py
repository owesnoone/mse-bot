# core/time_rules.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone, timedelta


@dataclass
class TimeRules:
    max_ready_minutes: int = 10
    max_trade_minutes: int = 240
    cooldown_minutes: int = 30

    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)

    def ready_expired(self, ready_since_utc: str) -> bool:
        if not ready_since_utc:
            return False
        try:
            dt = datetime.fromisoformat(ready_since_utc.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return self.utc_now() - dt >= timedelta(minutes=int(self.max_ready_minutes))
        except Exception:
            return False

    def trade_expired(self, opened_at_utc: str) -> bool:
        if not opened_at_utc:
            return False
        try:
            dt = datetime.fromisoformat(opened_at_utc.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return self.utc_now() - dt >= timedelta(minutes=int(self.max_trade_minutes))
        except Exception:
            return False
