# core/edge/engine.py
from __future__ import annotations
from typing import Protocol
import pandas as pd
from core.scenario.types import ScenarioSnapshot, EdgeSnapshot

class EdgeEngine(Protocol):
    def evaluate(
        self,
        *,
        scenario: ScenarioSnapshot,
        mtf_df: pd.DataFrame,
        ltf_df: pd.DataFrame,
        deriv: object | None,
        correlation_ok: bool,
        session_ok: bool,
    ) -> EdgeSnapshot:
        """Не сигнал. Допуск: есть ли edge."""
        ...
