from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional, List


class Runner:
    """
    Runner skeleton (02B-1b): computes decision snapshot from provided ctx only.
    Does NOT mutate state or perform execution.
    """

    version = "skeleton_v1"

    def __init__(self, **kwargs: Any) -> None:
        # deps preserved for future use; not used in compute-only mode
        self.deps = kwargs

    def tick(self, symbol: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        decision_id = ctx.get("decision_id")
        decision_action = ctx.get("decision_action", "NOOP")
        trade_ok = bool(ctx.get("trade_ok", False))
        block_reasons: List[str] = ctx.get("block_reasons") or []
        blocked_by = ctx.get("blocked_by", "")
        plan = ctx.get("plan")
        plan_hash = ctx.get("plan_hash", "")
        return {
            "symbol": symbol,
            "ts_utc": now,
            "runner_version": self.version,
            "decision_id": decision_id,
            "action_id": None,
            "decision_action": decision_action,
            "executed_action": "NOOP",
            "trade_ok": trade_ok,
            "blocked_by": blocked_by,
            "block_reasons": block_reasons,
            "plan": plan,
            "plan_hash": plan_hash,
            "events": [],
            "ok": True,
            "reason": "runner_compute_only",
        }
