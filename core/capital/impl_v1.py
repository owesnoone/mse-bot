# core/capital/impl_v1.py
from __future__ import annotations

from core.scenario.types import CapitalPlan, CapitalRegime, EdgeSnapshot, EdgeState


class CapitalRegimeEngineV1:
    def choose(self, *, equity_usd: float, edge: EdgeSnapshot) -> CapitalPlan:
        eq = float(equity_usd or 0.0)

        # если edge < VALID — торговля запрещена
        if edge.edge not in (EdgeState.VALID, EdgeState.STRONG):
            return CapitalPlan(
                regime=CapitalRegime.PRESERVATION,
                leverage=0.0,
                risk_pct=0.0,
                position_usd=0.0,
            )

        # regimes
        if eq <= 500:
            return CapitalPlan(
                regime=CapitalRegime.ACCELERATION,
                leverage=5.0 if edge.edge == EdgeState.STRONG else 3.0,
                risk_pct=5.0 if edge.edge == EdgeState.STRONG else 3.0,
                position_usd=max(20.0, eq * 0.40),
            )

        if eq < 10000:
            # “~1k” hybrid
            return CapitalPlan(
                regime=CapitalRegime.HYBRID,
                leverage=10.0 if edge.edge == EdgeState.STRONG else 5.0,
                risk_pct=2.0 if edge.edge == EdgeState.STRONG else 1.0,
                position_usd=min(150.0, max(50.0, eq * 0.15)),
            )

        return CapitalPlan(
            regime=CapitalRegime.PRESERVATION,
            leverage=2.0 if edge.edge == EdgeState.STRONG else 1.0,
            risk_pct=0.5 if edge.edge == EdgeState.STRONG else 0.25,
            position_usd=min(2000.0, max(1000.0, eq * 0.12)),
        )
