# core/scenario/engine.py
from __future__ import annotations
from typing import Protocol
import pandas as pd
from .types import ScenarioContext, ScenarioSnapshot


class ScenarioEngine(Protocol):
    def evaluate(
        self,
        *,
        ctx: ScenarioContext,
        htf_df: pd.DataFrame,
        mtf_df: pd.DataFrame,
        deriv: object | None,
        prev: ScenarioSnapshot | None,
    ) -> ScenarioSnapshot:
        """Определяет живой сценарий и его состояние."""
        ...
