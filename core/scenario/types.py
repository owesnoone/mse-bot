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


class InvalidationSeverity(str, Enum):
    HARD = "HARD"
    SOFT = "SOFT"


class InvalidationReason(str, Enum):
    NONE = "NONE"
    HARD_BIAS_FLIP = "HARD_BIAS_FLIP"
    SOFT_ACCEPTANCE_FAIL = "SOFT_ACCEPTANCE_FAIL"
    SOFT_WEAK_EXHAUSTION = "SOFT_WEAK_EXHAUSTION"
    TIME_EXPIRED = "TIME_EXPIRED"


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

    # --- Scenario Invalidation Contract fields ---
    bars_alive: int = 0
    weak_bars: int = 0
    invalidation_hits: int = 0
    invalidation_reason: InvalidationReason = InvalidationReason.NONE
    invalidation_severity: InvalidationSeverity = InvalidationSeverity.SOFT
    invalidation_detail: str = ""


# =========================
# Edge types (back-compat for core/edge/impl_v1.py)
# =========================

class EdgeState(str, Enum):
    NONE = "NONE"
    WEAK = "WEAK"
    VALID = "VALID"
    STRONG = "STRONG"


@dataclass
class EdgeSnapshot:
    edge: EdgeState
    reasons: List[str]
    blockers: List[str]


# =========================
# Capital / Exec types (если где-то используются — оставляем совместимость)
# =========================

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


@dataclass
class ExecPlan:
    action: Literal["DO_NOTHING", "OPEN", "HOLD", "CLOSE"]
    side: Optional[Side]
    entry: Optional[float]
    catastrophic_sl: Optional[float]
    meta: Dict[str, Any]
