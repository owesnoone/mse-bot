# core/execution/engine.py
from __future__ import annotations
from typing import Protocol
from core.scenario.types import ScenarioSnapshot, EdgeSnapshot, CapitalPlan, ExecPlan

class ExecutionEngine(Protocol):
    def decide(
        self,
        *,
        scenario: ScenarioSnapshot,
        edge: EdgeSnapshot,
        capital: CapitalPlan,
        in_position: bool,
    ) -> ExecPlan:
        """OPEN/HOLD/CLOSE без price-based паники."""
        ...
