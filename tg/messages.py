# tg/messages.py
from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


HELP_TEXT = (
    "Commands:\n"
    "/state [SYMBOL]\n"
    "/debug [SYMBOL]  (not for trading)\n"
    "/levels [SYMBOL] (only if TRADE_OK)\n"
    "/plan_open [SYMBOL]\n"
    "/close_trade\n"
    "/pause /resume\n"
)


def help_keyboard(symbols: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for s in symbols:
        rows.append([
            InlineKeyboardButton(text=f"STATE {s}", callback_data=f"state:{s}"),
            InlineKeyboardButton(text=f"DEBUG {s}", callback_data=f"debug:{s}"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _sv(x: Any) -> str:
    try:
        return str(getattr(x, "value", x))
    except Exception:
        return str(x)


def format_user_view(
    *,
    symbol: str,
    state: Any,
    confidence: int,
    fsm_state: Any,
    trade_ok: bool,
    block_reasons: list[str],
    entry_view: str,
    plan: dict | None,
    conf_reason: str = "",
) -> str:
    """
    User-facing view:
      - ACTION strictly in {"DO NOTHING","WAIT","READY"}; else returns "".
      - WHY appears only if conf_reason is non-empty.
      - READY prints PLAN if provided.
      - RANGE prints "CONF: n/a (no edge)".
    """
    action = str(entry_view or "").upper().strip()
    if action not in {"DO NOTHING", "WAIT", "READY"}:
        return ""

    state_s = _sv(state).upper().strip()

    lines: list[str] = []
    lines.append(f"{symbol}")
    lines.append(f"FSM: {_sv(fsm_state)}")
    lines.append(f"State: {_sv(state)}")

    if state_s == "RANGE":
        lines.append("CONF: n/a (no edge)")
    else:
        lines.append(f"CONF: {int(confidence)}")

    lines.append(f"ACTION: {action}")

    if conf_reason:
        lines.append(f"WHY: {conf_reason}")

    if not trade_ok and block_reasons:
        lines.append("BLOCK:")
        for r in block_reasons[:12]:
            rr = str(r).strip()
            if rr:
                lines.append(f"- {rr}")

    if action == "READY" and plan:
        lines.append("")
        lines.append("PLAN:")
        try:
            lines.append(f"- decision_id: {plan.get('decision_id','')}")
            lines.append(f"- side: {plan.get('side','')}")
            ep = plan.get("entry_price", "")
            sl = plan.get("sl_price", "")
            tp1 = plan.get("tp1_price", "")
            tp2 = plan.get("tp2_price", "")
            rr = plan.get("rr", "")
            rp = plan.get("risk_pct", "")
            sz = plan.get("position_size", "")
            if ep != "":
                lines.append(f"- entry: {ep}")
            if sl != "":
                lines.append(f"- sl: {sl}")
            if tp1 != "":
                lines.append(f"- tp1: {tp1}")
            if tp2 != "":
                lines.append(f"- tp2: {tp2}")
            if rr != "":
                lines.append(f"- rr: {rr}")
            if rp != "":
                lines.append(f"- risk_pct: {rp}")
            if sz != "":
                lines.append(f"- size: {sz}")
        except Exception:
            pass

    return "\n".join(lines)
