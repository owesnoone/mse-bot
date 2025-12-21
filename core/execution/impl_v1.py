from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Literal

# Совместимость: не импортируем жёстко ваши Enum'ы
Side = Literal["LONG", "SHORT"]


@dataclass
class ExecutionConfig:
    # MFE lock
    x_mfe_lock_r: float = 0.6
    min_exit_r: float = 0.0          # near-BE floor in R for SOFT/EDGE exits when mfe>=X
    be_buffer_r: float = 0.0         # buffer in R (fees+slippage), applied on BE exits

    # SOFT gating
    soft_hits_required: int = 2
    min_bars_after_entry: int = 3    # cannot CLOSE (except HARD) before N LTF bars

    # TIME exit
    time_exit_bars: int = 120
    time_exit_only_if_mfe_lt_r: float = 0.6

    # Runner
    runner_enabled: bool = True
    tp1_fraction: float = 0.6        # close this fraction at TP1
    runner_fraction: float = 0.4     # remaining fraction
    runner_close_soft: bool = False  # runner cannot be closed by SOFT weakening
    runner_time_exit_bars: int = 240 # late time-exit for runner (very late)

    # Misc
    enable_edge_decay_close: bool = True


class ExecutionEngineV1:
    """
    Goal:
      - DO NOT change entries (we only act on exits / holding)
      - Provide CLOSE taxonomy + BE-lock rules + runner rules
    """

    def __init__(self, cfg: Optional[ExecutionConfig] = None):
        self.cfg = cfg or ExecutionConfig()

    def decide(
        self,
        *,
        scenario: Any,
        edge: Any,
        capital: Any,
        in_position: bool,
        trade: Any = None,
        last_price: Optional[float] = None,
    ):
        """
        Returns ExecPlan-like object:
          - action: DO_NOTHING|OPEN|HOLD|CLOSE
          - side, entry, catastrophic_sl
          - meta: dict (close_type, reason, mfe_r, mae_r, min_exit_r, be_lock, runner flags)
        We keep it duck-typed: if your project has ExecPlan dataclass, this will match fields.
        """

        # Pull scenario fields safely
        scen_state = getattr(scenario, "state", None)
        scen_state_s = getattr(scen_state, "value", str(scen_state)) if scen_state is not None else "NONE"
        side = getattr(scenario, "side", None)

        # Invalidation
        inv_sev = getattr(scenario, "invalidation_severity", None)
        inv_sev_s = getattr(inv_sev, "value", str(inv_sev)) if inv_sev is not None else "NONE"
        inv_reason = getattr(scenario, "invalidation_reason", None)
        inv_reason_s = getattr(inv_reason, "value", str(inv_reason)) if inv_reason is not None else "NONE"
        inv_hits = int(getattr(scenario, "invalidation_hits", 0) or 0)

        bars_alive = int(getattr(scenario, "bars_alive", 0) or 0)
        weak_bars = int(getattr(scenario, "weak_bars", 0) or 0)

        # Edge
        edge_state = getattr(edge, "edge", None)
        edge_state_s = getattr(edge_state, "value", str(edge_state)) if edge_state is not None else str(edge_state)
        # Common edge states: NONE/WEAK/OK/STRONG. We interpret pessimistically.
        edge_is_bad = any(x in (edge_state_s or "").upper() for x in ("NONE", "BLOCK", "BAD", "NO", "OFF"))

        # Trade stats
        mfe_r = float(getattr(trade, "mfe_r", 0.0) or 0.0) if trade is not None else 0.0
        mae_r = float(getattr(trade, "mae_r", 0.0) or 0.0) if trade is not None else 0.0
        bars_in_trade = int(getattr(trade, "bars_in_trade", 0) or 0) if trade is not None else 0

        runner_active = bool(getattr(trade, "runner_active", False)) if trade is not None else False
        tp1_taken = bool(getattr(trade, "tp1_taken", False)) if trade is not None else False

        # Helper: build plan object compatible with your ExecPlan
        def plan(action: str, *, meta: Dict[str, Any], side_val=None, entry=None, catastrophic_sl=None):
            # If your repo has ExecPlan dataclass, you can swap this to import and instantiate it.
            return type("ExecPlan", (), {
                "action": action,
                "side": side_val,
                "entry": entry,
                "catastrophic_sl": catastrophic_sl,
                "meta": meta
            })()

        # -------------------------
        # OPEN rules (do not touch entry logic)
        # -------------------------
        if not in_position:
            # Your pipeline already decides "OPEN" upstream sometimes;
            # Here we simply mirror scenario readiness:
            if side in ("LONG", "SHORT") and scen_state_s in ("ACTIVE", "CONFIRMED"):
                return plan(
                    "OPEN",
                    meta={"reason": "READY", "source": "ExecutionEngineV1"},
                    side_val=side,
                    entry=last_price,
                    catastrophic_sl=None,
                )
            return plan("DO_NOTHING", meta={"reason": "NO_POSITION"})

        # -------------------------
        # EXIT rules (priority order)
        # -------------------------

        # A) HARD invalidation => immediate CLOSE
        hard = any(x in inv_sev_s.upper() for x in ("HARD",)) or ("HARD" in inv_reason_s.upper())
        if hard and scen_state_s in ("ACTIVE", "WEAKENING", "CONFIRMED"):
            return plan(
                "CLOSE",
                meta={
                    "close_type": "CLOSE_INVALIDATED_HARD",
                    "reason": f"{inv_reason_s}",
                    "mfe_r": mfe_r,
                    "mae_r": mae_r,
                    "be_lock": False,
                },
                side_val=getattr(trade, "side", side),
            )

        # Early-close guard (except HARD)
        if bars_in_trade < self.cfg.min_bars_after_entry:
            return plan(
                "HOLD",
                meta={
                    "reason": "MIN_BARS_AFTER_ENTRY",
                    "bars_in_trade": bars_in_trade,
                    "mfe_r": mfe_r,
                    "mae_r": mae_r,
                },
                side_val=getattr(trade, "side", side),
            )

        # B) TIME exit (only if did not move)
        if bars_in_trade >= self.cfg.time_exit_bars and mfe_r < self.cfg.time_exit_only_if_mfe_lt_r:
            # If runner active, use late time exit
            if runner_active and bars_in_trade < self.cfg.runner_time_exit_bars:
                return plan(
                    "HOLD",
                    meta={
                        "reason": "RUNNER_TIME_EXIT_BLOCKED",
                        "bars_in_trade": bars_in_trade,
                        "mfe_r": mfe_r,
                    },
                    side_val=getattr(trade, "side", side),
                )

            return self._soft_or_time_close(
                close_type="CLOSE_TIME_EXIT",
                reason="TIME_EXIT",
                trade=trade,
                mfe_r=mfe_r,
                mae_r=mae_r,
                side=side,
            )

        # C) EDGE decay close (optional) - treated like SOFT (BE-lock applies)
        if self.cfg.enable_edge_decay_close and edge_is_bad:
            return self._soft_or_time_close(
                close_type="CLOSE_EDGE_DECAY",
                reason=f"EDGE={edge_state_s}",
                trade=trade,
                mfe_r=mfe_r,
                mae_r=mae_r,
                side=side,
                runner_active=runner_active,
            )

        # D) SOFT weakening close - only if hits>=2
        soft = ("SOFT" in inv_sev_s.upper()) or ("SOFT" in inv_reason_s.upper()) or (scen_state_s == "WEAKENING")
        if soft:
            if inv_hits < self.cfg.soft_hits_required:
                return plan(
                    "HOLD",
                    meta={
                        "reason": "SOFT_HITS_NOT_ENOUGH",
                        "inv_hits": inv_hits,
                        "need": self.cfg.soft_hits_required,
                        "mfe_r": mfe_r,
                        "mae_r": mae_r,
                    },
                    side_val=getattr(trade, "side", side),
                )

            # runner cannot be closed by SOFT
            if runner_active and (not self.cfg.runner_close_soft):
                return plan(
                    "HOLD",
                    meta={
                        "reason": "RUNNER_SOFT_CLOSE_BLOCKED",
                        "inv_hits": inv_hits,
                        "mfe_r": mfe_r,
                    },
                    side_val=getattr(trade, "side", side),
                )

            return self._soft_or_time_close(
                close_type="CLOSE_WEAKENING_SOFT",
                reason=f"{inv_reason_s}",
                trade=trade,
                mfe_r=mfe_r,
                mae_r=mae_r,
                side=side,
                runner_active=runner_active,
            )

        return plan("HOLD", meta={"reason": "HOLD_DEFAULT", "mfe_r": mfe_r, "mae_r": mae_r}, side_val=getattr(trade, "side", side))

    def _soft_or_time_close(
        self,
        *,
        close_type: str,
        reason: str,
        trade: Any,
        mfe_r: float,
        mae_r: float,
        side: Any,
        runner_active: bool = False,
    ):
        """
        Enforces the key rule:
          If mfe_r >= X and close is SOFT/EDGE/TIME => cannot close in negative; do BE/near-BE exit.
        We do not execute price here; we mark min_exit_r for adapter/replay to enforce.
        """
        be_lock = bool(mfe_r >= self.cfg.x_mfe_lock_r)

        # If BE-lock, enforce near-BE floor in R
        min_exit_r = self.cfg.min_exit_r if be_lock else None
        be_buffer_r = self.cfg.be_buffer_r if be_lock else 0.0

        return type("ExecPlan", (), {
            "action": "CLOSE",
            "side": getattr(trade, "side", side),
            "entry": None,
            "catastrophic_sl": None,
            "meta": {
                "close_type": close_type,
                "reason": reason,
                "mfe_r": float(mfe_r),
                "mae_r": float(mae_r),
                "be_lock": be_lock,
                "min_exit_r": min_exit_r,
                "be_buffer_r": float(be_buffer_r),
                "runner_active": bool(runner_active),
            }
        })()
