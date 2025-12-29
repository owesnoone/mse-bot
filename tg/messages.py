# tg/messages.py
from __future__ import annotations

from typing import Any, Dict, List, Optional
import time

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


HELP_TEXT = (
    "Commands:\n"
    "/state [SYMBOL]\n"
    "/debug [SYMBOL]\n"
    "/last [SYMBOL]\n"
)


def help_keyboard(symbols: List[str]) -> InlineKeyboardMarkup:
    rows = []
    for s in symbols:
        rows.append([
            InlineKeyboardButton(text=f"STATE {s}", callback_data=f"state:{s}"),
            InlineKeyboardButton(text=f"DEBUG {s}", callback_data=f"debug:{s}"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def state_keyboard(
    *,
    symbol: str,
    global_pause: bool,
    global_killed: bool = False,
    live_armed: bool,
    symbol_paused: bool,
    symbol_killed: bool,
    has_open_trade: bool,
    has_plan: bool,
    pending_decision_id: str | None,
    has_live_plan: bool = False,
    allow_rehydrate: bool,
    mode: str = "PAPER",
    nonce: str | None = None,
    watch_enabled: bool = False,
) -> InlineKeyboardMarkup:
    n = nonce or str(int(time.time() * 1000))
    rows: List[List[InlineKeyboardButton]] = []

    # Row 1: Global controls
    global_row: List[InlineKeyboardButton] = []
    if global_pause:
        global_row.append(InlineKeyboardButton(text="GLOBAL RESUME", callback_data=f"ui:{symbol}:GLOBAL_RESUME:{n}"))
    else:
        global_row.append(InlineKeyboardButton(text="GLOBAL PAUSE", callback_data=f"ui:{symbol}:GLOBAL_PAUSE:{n}"))
    if not global_killed:
        global_row.append(InlineKeyboardButton(text="GLOBAL KILL", callback_data=f"ui:{symbol}:GLOBAL_KILL:{n}"))
    rows.append(global_row)

    # Row 2: Symbol controls (show only actionable)
    sym_row: List[InlineKeyboardButton] = []
    if symbol_paused and not symbol_killed:
        sym_row.append(InlineKeyboardButton(text="RESUME SYMBOL", callback_data=f"ui:{symbol}:RESUME_SYMBOL:{n}"))
    elif not symbol_paused and not symbol_killed:
        sym_row.append(InlineKeyboardButton(text="PAUSE SYMBOL", callback_data=f"ui:{symbol}:PAUSE_SYMBOL:{n}"))

    if symbol_killed:
        sym_row.append(InlineKeyboardButton(text="UNKILL SYMBOL", callback_data=f"ui:{symbol}:UNKILL_SYMBOL:{n}"))
    else:
        sym_row.append(InlineKeyboardButton(text="KILL SYMBOL", callback_data=f"ui:{symbol}:KILL_SYMBOL:{n}"))
    if sym_row:
        rows.append(sym_row)

    # Row 3: Service controls
    service_row: List[InlineKeyboardButton] = []
    service_row.append(InlineKeyboardButton(text="ARM" if not live_armed else "DISARM", callback_data=f"ui:{symbol}:ARM:{n}"))
    service_row.append(InlineKeyboardButton(text="RESET FSM", callback_data=f"ui:{symbol}:RESET_FSM:{n}"))
    if allow_rehydrate:
        service_row.append(InlineKeyboardButton(text="REHYDRATE", callback_data=f"ui:{symbol}:REHYDRATE:{n}"))
    # Watch toggle
    service_row.append(
        InlineKeyboardButton(
            text="WATCH OFF" if watch_enabled else "WATCH ON",
            callback_data=f"ui:{symbol}:{'WATCH_OFF' if watch_enabled else 'WATCH_ON'}:{n}",
        )
    )
    rows.append(service_row)

    trade_buttons: List[InlineKeyboardButton] = []
    if has_plan:
        decision_part = pending_decision_id or ""
        trade_buttons.append(InlineKeyboardButton(text="CONFIRM OPEN", callback_data=f"ui:{symbol}:CONFIRM_OPEN:{decision_part}:{n}"))
        trade_buttons.append(InlineKeyboardButton(text="CANCEL PLAN", callback_data=f"ui:{symbol}:CANCEL_PLAN:{decision_part}:{n}"))
    if has_live_plan and mode == "LIVE":
        trade_buttons.append(InlineKeyboardButton(text="CONFIRM LIVE", callback_data=f"ui:{symbol}:CONFIRM_LIVE:{n}"))
        trade_buttons.append(InlineKeyboardButton(text="CANCEL LIVE", callback_data=f"ui:{symbol}:CANCEL_LIVE:{n}"))
    if has_open_trade:
        trade_buttons.append(InlineKeyboardButton(text="CLOSE TRADE", callback_data=f"ui:{symbol}:CLOSE_TRADE:{n}"))
    if trade_buttons:
        rows.append(trade_buttons)

    return InlineKeyboardMarkup(inline_keyboard=rows)


def _sv(x: Any) -> str:
    try:
        return str(getattr(x, "value", x))
    except Exception:
        return str(x)


def format_state_view(v: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"{v.get('symbol','')} | TFs {v.get('tf','')}")
    watch_flag = v.get("watch_enabled", False)
    lines.append(f"MODE: {v.get('mode','')} | ARMED: {v.get('armed')} | WATCH: {'ON' if watch_flag else 'OFF'}")
    lines.append(f"STATE: {v.get('market_state','')} | CONF: {v.get('confidence',0)}")
    lp = v.get("live_plan")
    if lp:
        mins = max(0, int(lp.get("expires_in_sec", 0)) // 60)
        lines.append(f"LIVE PLAN: PENDING (expires in {mins}m)")

    if v.get("primary_blocker"):
        lines.append(f"⛔ PRIMARY: {v.get('primary_blocker')}")

    control = v.get("control_blockers", [])
    market = v.get("market_items", [])
    risk = v.get("risk_blockers", [])

    lines.append("CONTROL:")
    if control:
        lines.extend([f"- {r}" for r in control[:6]])
    else:
        lines.append("- none")

    lines.append("MARKET:")
    if market:
        lines.extend([f"- {r}" for r in market[:6]])
    else:
        lines.append("- none")

    lines.append("RISK:")
    if risk:
        lines.extend([f"- {r}" for r in risk[:6]])
    else:
        lines.append("- none")

    last = v.get("last_decision") or {}
    if last:
        lines.append("LAST:")
        lines.append(f"- id: {last.get('decision_id','')} side: {last.get('side','')} rr: {last.get('rr','')}")
        lines.append(f"- entry: {last.get('entry_price','')} sl: {last.get('sl_price','')} tp1: {last.get('tp1_price','')} tp2: {last.get('tp2_price','')}")

    return "\n".join(lines)


def format_debug_view(v: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"{v.get('symbol','')} DEBUG")
    lines.append(f"FSM: {v.get('fsm_state','')} | TRADE: {v.get('trade_state','')}")
    lines.append(f"STATE: {v.get('market_state','')} | CONF: {v.get('confidence',0)}")

    feats = v.get("features", {})
    if feats:
        lines.append("FEATS: " + ", ".join(f"{k}={feats[k]}" for k in ["htf_bias", "htf_impulse", "mtf_bias", "lt_vol"] if k in feats))

    blockers = v.get("blockers", [])
    if blockers:
        lines.append("BLOCKERS:")
        for b in blockers[:12]:
            lines.append(f"- {b}")

    lines.append(f"decision_action: {v.get('decision_action','')} | executed_action: {v.get('executed_action','')}")
    if v.get("blocked_by"):
        lines.append(f"blocked_by: {', '.join(v.get('blocked_by', []))}")
    if v.get("block_reasons"):
        lines.extend([f"- {r}" for r in v.get("block_reasons", [])[:12]])

    open_info = v.get("open_trade") or {}
    if open_info:
        lines.append("OPEN_TRADE:")
        for k in ["side", "entry_price", "sl", "tp1", "tp2", "mfe_pct", "mae_pct", "time_in_trade"]:
            if k in open_info:
                lines.append(f"- {k}: {open_info[k]}")

    return "\n".join(lines)


def format_last_view(v: Dict[str, Any]) -> str:
    if not v:
        return "No history yet."
    lines: List[str] = []
    lines.append(f"{v.get('symbol','')} LAST")
    lines.append(f"id: {v.get('decision_id','')} | side: {v.get('side','')}")
    lines.append(f"outcome: {v.get('outcome','')} | r: {v.get('r_multiple','')}")
    lines.append(f"opened_at: {v.get('opened_at','')} | closed_at: {v.get('closed_at','')}")
    if v.get("exit_reason"):
        lines.append(f"reason: {v.get('exit_reason')}")
    return "\n".join(lines)
