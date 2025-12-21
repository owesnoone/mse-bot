# core/audit/audit.py
from __future__ import annotations
from typing import Protocol, Dict, Any

class SelfAudit(Protocol):
    def on_outcome(self, outcome: Dict[str, Any]) -> None:
        """Обновляет rolling expectancy, invalidation clusters, risk throttle."""
        ...
