# core/fsm.py
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ProjectState(str, Enum):
    IDLE = "IDLE"
    GATE_CLOSED = "GATE_CLOSED"
    GATE_OPEN = "GATE_OPEN"
    WAIT_ENTRY = "WAIT_ENTRY"
    READY = "READY"
    IN_TRADE = "IN_TRADE"
    COOLDOWN = "COOLDOWN"
    PAUSED = "PAUSED"


_ALLOWED: dict[ProjectState, set[ProjectState]] = {
    ProjectState.IDLE: {ProjectState.GATE_OPEN, ProjectState.GATE_CLOSED, ProjectState.PAUSED},
    ProjectState.GATE_CLOSED: {ProjectState.GATE_OPEN, ProjectState.IDLE, ProjectState.PAUSED},
    ProjectState.GATE_OPEN: {ProjectState.WAIT_ENTRY, ProjectState.GATE_CLOSED, ProjectState.PAUSED},
    ProjectState.WAIT_ENTRY: {ProjectState.READY, ProjectState.GATE_CLOSED, ProjectState.PAUSED},
    ProjectState.READY: {ProjectState.IN_TRADE, ProjectState.GATE_CLOSED, ProjectState.PAUSED, ProjectState.IDLE},
    ProjectState.IN_TRADE: {ProjectState.PAUSED, ProjectState.IDLE},
    ProjectState.COOLDOWN: {ProjectState.IDLE, ProjectState.PAUSED},
    ProjectState.PAUSED: {ProjectState.PAUSED, ProjectState.IDLE},
}


@dataclass
class FSM:
    state: ProjectState = ProjectState.IDLE
    prev_state: ProjectState = ProjectState.IDLE
    lock_reason: str = ""  # transition reason (not user block reasons)

    def can(self, target: ProjectState) -> bool:
        return target in _ALLOWED.get(self.state, set())

    def transition(self, target: ProjectState, reason: str = "") -> None:
        if str(getattr(target, "value", target)) == "EDGE_LOST":
            raise ValueError("EDGE_LOST is an event, not an FSM state transition")
        if not self.can(target):
            raise ValueError(f"FSM invalid transition: {self.state} -> {target}")
        self.prev_state = self.state
        self.state = target
        self.lock_reason = reason or ""

    def set_paused(self, reason: str = "manual") -> None:
        if self.state != ProjectState.PAUSED:
            self.transition(ProjectState.PAUSED, reason=reason)

    def set_idle(self) -> None:
        if self.state != ProjectState.IDLE:
            self.transition(ProjectState.IDLE, reason="")

    def rehydrate_to_in_trade(self) -> None:
        """Forcefully set FSM to IN_TRADE (used for trade rehydration)."""
        self.prev_state = self.state
        self.state = ProjectState.IN_TRADE
        self.lock_reason = "rehydrate"
