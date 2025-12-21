from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, List, Dict

import inspect
import pandas as pd

from core.mse import classify_state
from core.scenario.types import ScenarioContext, ScenarioSnapshot
from core.trade_state import TradeState

from core.scenario.impl_v1 import ScenarioEngineV1
from core.edge.impl_v1 import EdgeEngineV1
from core.capital.impl_v1 import CapitalRegimeEngineV1
from core.execution.impl_v1 import ExecutionEngineV1


@dataclass
class StepResult:
    symbol: str
    state: Any
    conf_final: int
    conf_base: int
    scenario: Any
    edge: Any
    capital: Any
    exec_plan: Any
    blockers: List[str]


def _call_adaptive(fn, kwargs: Dict[str, Any]):
    """
    Calls fn(**filtered_kwargs) where filtered_kwargs matches fn signature.
    If fn has **kwargs, passes everything.
    """
    sig = inspect.signature(fn)
    params = sig.parameters

    # If fn accepts **kwargs, pass all
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**kwargs)

    allowed = set(params.keys())
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return fn(**filtered)


class EngineStep:
    """
    Compatibility layer between replay/app and core engines.

    Key goal: never crash due to signature drift.
    """

    def __init__(
        self,
        *,
        htf: str,
        mtf: str,
        ltf: str,
        allow_states_gate: List[str],
        min_confidence: int,
        exec_cfg: Optional[Dict[str, Any]] = None,
        scenario_engine: Optional[ScenarioEngineV1] = None,
        edge_engine: Optional[EdgeEngineV1] = None,
        capital_engine: Optional[CapitalRegimeEngineV1] = None,
        exec_engine: Optional[ExecutionEngineV1] = None,
        **_ignored: Any,
    ):
        self.htf = htf
        self.mtf = mtf
        self.ltf = ltf
        self.allow_states_gate = [str(x) for x in (allow_states_gate or [])]
        self.min_confidence = int(min_confidence)

        # replay.py may pass exec_cfg; keep it for forward-compat
        self.exec_cfg = exec_cfg or {}

        self.scenario_engine = scenario_engine or ScenarioEngineV1()
        self.edge_engine = edge_engine or EdgeEngineV1()
        self.capital_engine = capital_engine or CapitalRegimeEngineV1()
        self.exec_engine = exec_engine or ExecutionEngineV1()

    def step(
        self,
        *,
        symbol: str,
        htf_df: pd.DataFrame,
        mtf_df: pd.DataFrame,
        ltf_df: pd.DataFrame,
        deriv: Any,
        prev_scenario: Optional[ScenarioSnapshot],
        trade: TradeState,
        equity_usd: float,
        correlation_ok: bool = True,
        session_ok: bool = True,
        **_ignored: Any,
    ) -> StepResult:
        # 1) Classify (call positionally to avoid keyword drift)
        state, conf_final, conf_base, *_ = classify_state(
            htf_df,
            ltf_df,
            deriv=deriv,
        )

        state_s = str(getattr(state, "value", state))
        gate_is_open = (state_s in self.allow_states_gate) and (int(conf_final) >= self.min_confidence)

        # 2) Scenario (adaptive)
        ctx = ScenarioContext(symbol=symbol, htf=self.htf, mtf=self.mtf, ltf=self.ltf)
        scenario_kwargs = dict(
            ctx=ctx,
            htf_df=htf_df,
            mtf_df=mtf_df,
            ltf_df=ltf_df,
            deriv=deriv,
            prev=prev_scenario,
            state=state,
            conf_final=int(conf_final),
            conf_base=int(conf_base),
        )
        scenario = _call_adaptive(self.scenario_engine.evaluate, scenario_kwargs)

        # 3) Edge (adaptive) — IMPORTANT: no hardcoded in_position
        edge_kwargs = dict(
            scenario=scenario,
            htf_df=htf_df,
            mtf_df=mtf_df,
            ltf_df=ltf_df,
            deriv=deriv,
            correlation_ok=correlation_ok,
            session_ok=session_ok,
            in_position=trade.has_open(),
            state=state,
            conf_final=int(conf_final),
        )
        edge = _call_adaptive(self.edge_engine.evaluate, edge_kwargs)

        # 4) Capital (adaptive) — your engine might be choose(...) or plan(...)
        capital_kwargs = dict(
            equity_usd=float(equity_usd),
            state=state,
            conf_final=int(conf_final),
            edge=edge,
            scenario=scenario,
            in_position=trade.has_open(),
        )
        if hasattr(self.capital_engine, "choose"):
            capital = _call_adaptive(self.capital_engine.choose, capital_kwargs)
        else:
            capital = _call_adaptive(self.capital_engine.plan, capital_kwargs)

        # 5) Exec (adaptive)
        last_price = float(ltf_df["close"].iloc[-1]) if len(ltf_df) else 0.0
        exec_kwargs = dict(
            scenario=scenario,
            edge=edge,
            capital=capital,
            in_position=trade.has_open(),
            trade=trade,
            last_price=last_price,
            exec_cfg=self.exec_cfg,
        )
        exec_plan = _call_adaptive(self.exec_engine.decide, exec_kwargs)

        blockers: List[str] = []
        if not gate_is_open:
            blockers.append(f"Gate closed (state={state_s} or conf<{self.min_confidence})")
        if getattr(edge, "blockers", None):
            blockers.extend([str(x) for x in (edge.blockers or [])])

        return StepResult(
            symbol=symbol,
            state=state,
            conf_final=int(conf_final),
            conf_base=int(conf_base),
            scenario=scenario,
            edge=edge,
            capital=capital,
            exec_plan=exec_plan,
            blockers=blockers,
        )
