from enum import Enum
from dataclasses import dataclass
from typing import List


class PsychologyState(Enum):
    NEUTRAL = "NEUTRAL"
    LONGS_TRAPPED = "LONGS_TRAPPED"
    SHORTS_TRAPPED = "SHORTS_TRAPPED"
    SQUEEZE_RISK = "SQUEEZE_RISK"


@dataclass
class PsychologyResult:
    state: PsychologyState
    score: int            # modifier for confidence (-15 .. +15)
    risk: bool            # if True → add no-trade / caution
    notes: List[str]      # human-readable explanation


def evaluate_psychology(
    *,
    price_return: float,     # price % or log return over window
    oi_change: float,        # pct change of OI
    funding_now: float,
    oi_z: float,
    funding_z: float,
    bias: int                # -1 short, 0 none, +1 long
) -> PsychologyResult:
    """
    Market Psychology Interpreter.
    Does NOT generate entries.
    Does NOT change bias.
    Only interprets crowd positioning.
    """

    notes: List[str] = []
    score = 0
    risk = False
    state = PsychologyState.NEUTRAL

    # --- LONGS TRAPPED -------------------------------------------------
    # Price down, OI up, funding >= 0  → crowd long into weakness
    if price_return < 0 and oi_change > 0 and funding_now >= 0:
        state = PsychologyState.LONGS_TRAPPED
        notes.append("Price down + OI up → longs trapped")
        if oi_z >= 1.5:
            notes.append("OI Z-score elevated (crowd buildup)")
        if funding_z >= 1.5:
            notes.append("Funding extreme (late longs)")

        if bias < 0:   # aligns with short bias
            score += 12
        elif bias > 0:
            score -= 12

    # --- SHORTS TRAPPED ------------------------------------------------
    # Price up, OI up, funding <= 0 → crowd short into strength
    elif price_return > 0 and oi_change > 0 and funding_now <= 0:
        state = PsychologyState.SHORTS_TRAPPED
        notes.append("Price up + OI up → shorts trapped")
        if oi_z >= 1.5:
            notes.append("OI Z-score elevated (crowd buildup)")
        if funding_z <= -1.5:
            notes.append("Funding extreme (late shorts)")

        if bias > 0:   # aligns with long bias
            score += 12
        elif bias < 0:
            score -= 12

    # --- SQUEEZE RISK --------------------------------------------------
    # Extreme positioning regardless of direction
    if oi_z >= 2.0 and abs(funding_z) >= 1.5:
        state = PsychologyState.SQUEEZE_RISK
        risk = True
        score -= 10
        notes.append("High squeeze risk: extreme OI + funding imbalance")

    # Clamp score
    score = max(-15, min(15, score))

    return PsychologyResult(
        state=state,
        score=score,
        risk=risk,
        notes=notes
    )
