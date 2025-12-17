from __future__ import annotations
from core.states import MarketState

def trade_bias(state: MarketState) -> str:
    if state == MarketState.TREND_UP:
        return "BIAS: LONG (trend)"
    if state == MarketState.TREND_DOWN:
        return "BIAS: SHORT (trend)"
    if state == MarketState.PULLBACK_UP:
        return "BIAS: LONG (wait pullback to end)"
    if state == MarketState.PULLBACK_DOWN:
        return "BIAS: SHORT (wait pullback to end)"
    if state in (MarketState.RANGE, MarketState.ACCUMULATION, MarketState.DISTRIBUTION):
        return "BIAS: MEAN-REVERT / WAIT CONFIRM"
    return "BIAS: NO TRADE"

def format_state(
    symbol: str,
    state: MarketState,
    conf: int,
    entry: str | None = None,
    reason: str | None = None
) -> str:
    lines = [
        f"{symbol}",
        f"State: {state.value}",
        f"{trade_bias(state)}",
    ]
    if entry:
        lines.append(entry)
    if reason:
        lines.append(f"NO TRADE REASON: {reason}")
    lines.append(f"Confidence: {conf}/100")
    return "\n".join(lines)
