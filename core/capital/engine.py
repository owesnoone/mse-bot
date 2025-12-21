# core/capital/engine.py
from __future__ import annotations
from typing import Protocol
from core.scenario.types import CapitalPlan, EdgeSnapshot

class CapitalRegimeEngine(Protocol):
    def choose(
        self,
        *,
        equity_usd: float,
        edge: EdgeSnapshot,
    ) -> CapitalPlan:
        """Выбирает режим капитала и параметры риска/плеча."""
        ...
