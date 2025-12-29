# core/scenario/types.py
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, List, Dict, Any, Literal

Side = Literal["LONG", "SHORT"]


class ScenarioState(str, Enum):
    NONE = "NONE"
    BUILDING = "BUILDING"
    CONFIRMED = "CONFIRMED"
    ACTIVE = "ACTIVE"
    WEAKENING = "WEAKENING"
    INVALIDATED = "INVALIDATED"


class EdgeState(str, Enum):
    NONE = "NONE"
    WEAK = "WEAK"
    VALID = "VALID"
    STRONG = "STRONG"


class InvalidationReason(str, Enum):
    HARD_BIAS_FLIP = "HARD_BIAS_FLIP"
    ACCEPTANCE_FAIL = "ACCEPTANCE_FAIL"
    STRUCTURE_BREAK = "STRUCTURE_BREAK"
    TIME_EXPIRED = "TIME_EXPIRED"
    UNKNOWN = "UNKNOWN"


@dataclass
class ScenarioContext:
    symbol: str
    htf: str
    mtf: str
    ltf: str


@dataclass
class ScenarioSnapshot:
    state: ScenarioState
    side: Optional[Side]
    phase: str
    key_levels: Dict[str, float]
    reasons: List[str]
    ts_utc: str

    # safe memory (for debounce/analytics only)
    bars_alive: int = 0
    weak_bars: int = 0
    invalidation_hits: int = 0
    invalidation_reason: Optional[InvalidationReason] = None
    invalidation_is_hard: bool = False


@dataclass
class EdgeSnapshot:
    edge: EdgeState
    reasons: List[str]
    blockers: List[str]


class CapitalRegime(str, Enum):
    ACCELERATION = "ACCELERATION"
    HYBRID = "HYBRID"
    PRESERVATION = "PRESERVATION"


@dataclass
class CapitalPlan:
    regime: CapitalRegime
    leverage: float
    risk_pct: float
    position_usd: float


# ✅ ЭТОГО НЕ ХВАТАЛО В ТВОЁМ types.py
@dataclass
class ExecPlan:
    action: Literal["DO_NOTHING", "OPEN", "HOLD", "CLOSE"]
    side: Optional[Side]
    entry: Optional[float]
    catastrophic_sl: Optional[float]
    meta: Dict[str, Any]
