# core/audit/impl_v1.py
from __future__ import annotations

from typing import Any, Dict


class SelfAuditV1:
    """
    MVP: пока только интерфейсное место.
    Позже сюда подключишь rolling expectancy, invalidation clusters и risk throttle.
    """

    def on_outcome(self, outcome: Dict[str, Any]) -> None:
        return
