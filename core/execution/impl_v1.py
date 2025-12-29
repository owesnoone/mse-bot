# core/execution/impl_v1.py (UPDATED: still decides OPEN/HOLD/CLOSE only; exits improvements happen in OutcomeTracker/replay metrics)
from __future__ import annotations

from core.scenario.types import ScenarioSnapshot, ScenarioState, EdgeSnapshot, EdgeState, CapitalPlan, ExecPlan


class ExecutionEngineV1:
    def decide(
        self,
        *,
        scenario: ScenarioSnapshot,
        edge: EdgeSnapshot,
        capital: CapitalPlan,
        in_position: bool,
    ) -> ExecPlan:
        # Default: do nothing
        if not in_position:
            if (
                scenario.state == ScenarioState.ACTIVE
                and edge.edge in (EdgeState.VALID, EdgeState.STRONG)
                and capital.risk_pct > 0
            ):
                return ExecPlan(
                    action="OPEN",
                    side=scenario.side,
                    entry=None,
                    catastrophic_sl=None,
                    meta={
                        "reason": "Scenario ACTIVE + Edge>=VALID + capital ok",
                        "edge": edge.edge.value,
                        "regime": capital.regime.value,
                    },
                )
            return ExecPlan(
                action="DO_NOTHING",
                side=None,
                entry=None,
                catastrophic_sl=None,
                meta={"reason": "Not allowed"},
            )

        # In position
        if scenario.state == ScenarioState.INVALIDATED:
            return ExecPlan(
                action="CLOSE",
                side=scenario.side,
                entry=None,
                catastrophic_sl=None,
                meta={
                    "reason": "Scenario INVALIDATED",
                    "inv_reason": getattr(scenario.invalidation_reason, "value", ""),
                    "inv_is_hard": bool(getattr(scenario, "invalidation_is_hard", False)),
                },
            )

        if edge.edge == EdgeState.NONE:
            return ExecPlan(
                action="CLOSE",
                side=scenario.side,
                entry=None,
                catastrophic_sl=None,
                meta={"reason": "Edge NONE"},
            )

        return ExecPlan(
            action="HOLD",
            side=scenario.side,
            entry=None,
            catastrophic_sl=None,
            meta={"reason": "Scenario/edge alive"},
        )
