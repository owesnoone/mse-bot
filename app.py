from __future__ import annotations

import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import asyncio
import csv
import json
from datetime import datetime, timezone
from typing import Any, Optional

import yaml
from aiogram import Bot, Dispatcher, F
from aiogram.types import BotCommand, CallbackQuery, Message
from aiogram.filters import Command

from core.fsm import FSM, ProjectState
from core.mse import classify_state, classify_state_debug
from core.outcomes import OutcomeConfig, OutcomeTracker
from core.risk import RiskEngine
from core.time_rules import TimeRules
from core.trade_state import load_trade_state, save_trade_state
from core.exposure import ExposureController
from core.tml import build_tml

from core.scenario.types import ScenarioContext
from core.scenario.impl_v1 import ScenarioEngineV1
from core.edge.impl_v1 import EdgeEngineV1
from core.capital.impl_v1 import CapitalRegimeEngineV1
from core.execution.impl_v1 import ExecutionEngineV1

from data.derivatives import compute_deriv_features
from data.feed import fetch_ohlcv_df, make_exchange
from tg.bot import send_text
from tg.messages import HELP_TEXT, format_user_view, help_keyboard


# =========================
# Utils
# =========================

def load_cfg(path: str = "config.yaml"):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def ensure_parent_dir(path: str):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)


def append_csv_row(path: str, header: list[str], row: list):
    ensure_parent_dir(path)
    file_exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not file_exists:
            w.writerow(header)
        w.writerow(row)


def load_existing_decision_ids(path: str) -> set[str]:
    ids: set[str] = set()
    if not path or not os.path.exists(path):
        return ids
    try:
        with open(path, "r", newline="", encoding="utf-8") as f:
            r = csv.reader(f)
            header = next(r, None)
            if not header:
                return ids
            try:
                idx = header.index("decision_id")
            except ValueError:
                return ids
            for row in r:
                if len(row) > idx and row[idx]:
                    ids.add(row[idx])
    except Exception:
        pass
    return ids


def unpack_state_out(out):
    if isinstance(out, tuple) and len(out) == 5:
        state, conf, conf_base, hfeat, lfeat = out
        return state, conf, conf_base, hfeat, lfeat
    state, conf, hfeat, lfeat = out
    return state, conf, None, hfeat, lfeat


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def bar_epoch_from_df(df) -> str:
    try:
        idx = df.index[-1]
        if hasattr(idx, "timestamp"):
            return str(int(idx.timestamp()))
        return str(idx)
    except Exception:
        return "0"


def safe_float(x, default=0.0) -> float:
    try:
        return float(x)
    except Exception:
        return float(default)


def now_utc_hour() -> int:
    return int(datetime.now(timezone.utc).hour)


# =========================
# Main
# =========================

async def main():
    cfg = load_cfg()

    # --- Execution mode ---
    exec_cfg = cfg.get("execution", {}) or {}
    mode = str(exec_cfg.get("mode") or cfg.get("mode") or "OBSERVE").upper().strip()
    if mode not in ("OBSERVE", "SHADOW", "PAPER", "LIVE"):
        mode = "OBSERVE"

    live_armed = bool(exec_cfg.get("live_armed", False))
    simulate_fees_bps = float(exec_cfg.get("simulate_fees_bps", 6.0) or 0.0)         # reserved
    simulate_slippage_bps = float(exec_cfg.get("simulate_slippage_bps", 3.0) or 0.0) # 0.03% default

    allowed_hours = exec_cfg.get("allowed_hours_utc", None)  # e.g. [8, 23]
    if isinstance(allowed_hours, (list, tuple)) and len(allowed_hours) == 2:
        allowed_hours = [int(allowed_hours[0]), int(allowed_hours[1])]
    else:
        allowed_hours = None

    # Telegram
    token = cfg["telegram"]["token"]
    chat_id = int(cfg["telegram"]["chat_id"])
    bot = Bot(token=token)
    dp = Dispatcher()
    await bot.set_my_commands([
        BotCommand(command="state", description="State"),
        BotCommand(command="debug", description="Debug (not for trading)"),
        BotCommand(command="levels", description="Levels (only if TRADE_OK)"),

        BotCommand(command="arm", description="ARM live auto (LIVE only)"),
        BotCommand(command="disarm", description="DISARM live auto"),
        BotCommand(command="pause_symbol", description="Pause symbol"),
        BotCommand(command="resume_symbol", description="Resume symbol"),

        BotCommand(command="close_trade", description="Close trade state"),
        BotCommand(command="pause", description="Pause system"),
        BotCommand(command="resume", description="Resume system"),
        BotCommand(command="help", description="Help"),
        BotCommand(command="id", description="Chat id"),
    ])

    # Exchange
    ex_cfg = cfg["exchange"]
    ex = make_exchange(
        ex_cfg["name"],
        bool(ex_cfg.get("use_keys", False)),
        ex_cfg.get("api_key", ""),
        ex_cfg.get("api_secret", "")
    )

    # Market
    market = cfg["market"]
    symbols: list[str] = market["symbols"]
    htf = market["htf"]
    ltf = market["ltf"]
    mtf = str(market.get("mtf", "15m"))
    limit = int(market["ohlcv_limit"])

    # Engine
    eng = cfg.get("engine", {}) or {}
    poll_s = int(eng.get("poll_seconds", 20))

    IMPORTANT_CONF = int(eng.get("min_confidence", 55))

    allow_states_gate = eng.get(
        "allow_states_gate",
        ["TREND_UP", "TREND_DOWN", "PULLBACK_UP", "PULLBACK_DOWN"],
    )
    try:
        allow_states_gate = [str(x) for x in allow_states_gate]
    except Exception:
        allow_states_gate = ["TREND_UP", "TREND_DOWN", "PULLBACK_UP", "PULLBACK_DOWN"]

    # Derivatives
    dcfg = cfg.get("derivatives", {}) or {}
    oi_tf = str(dcfg.get("oi_tf", "5m"))
    oi_limit = int(dcfg.get("oi_limit", 200))
    funding_limit = int(dcfg.get("funding_limit", 200))
    z_window = int(dcfg.get("z_window", 120))

    # Logs
    dbg = cfg.get("debug", {}) or {}
    decision_log_path = str(dbg.get("decision_log_path", "logs/decision_log.csv"))
    outcome_log_path = str(dbg.get("outcome_log_path", "logs/outcome_log.csv"))
    scenario_log_path = str(dbg.get("scenario_log_path", "logs/scenario_log.csv"))
    ensure_parent_dir(decision_log_path)
    ensure_parent_dir(outcome_log_path)
    ensure_parent_dir(scenario_log_path)

    scenario_header = [
        "ts_utc",
        "symbol",
        "scenario_state",
        "scenario_side",
        "scenario_phase",
        "scenario_alive_bars",
        "scenario_weak_bars",
        "scenario_inv_hits",
        "scenario_inv_reason",
        "scenario_inv_detail",
        "edge_state",
        "capital_regime",
        "leverage",
        "risk_pct",
        "position_usd",
        "exec_action",
        "exec_mode",
        "reasons_short",
        "blockers_short",
    ]

    decision_header = [
        "ts_utc",
        "decision_id",
        "symbol",
        "htf",
        "ltf",
        "state",
        "side",
        "confidence_final",
        "confidence_base",
        "entry_price",
        "sl_price",
        "tp1_price",
        "tp2_price",
        "tml_json",
        "fsm_state",
        "trade_ok",
        "risk_pct",
        "position_size",
        "lock_reason",
    ]

    # Risk engine
    rcfg = cfg.get("risk", {}) or {}
    risk_engine = RiskEngine(
        state_path=str(rcfg.get("state_path", "logs/risk_state.json")),
        max_consecutive_sl=int(rcfg.get("max_consecutive_sl", 2)),
        daily_dd_limit_pct=float(rcfg.get("daily_dd_limit_pct", 2.5)),
        cooldown_minutes_after_loss=int(rcfg.get("cooldown_minutes_after_loss", 30)),
        max_risk_per_trade_pct=float(rcfg.get("max_risk_per_trade_pct", 0.5)),
        max_trades_per_day=int(rcfg.get("max_trades_per_day", 3)),
        rolling_window=int(rcfg.get("rolling_window", 30)),
        min_expectancy_r=float(rcfg.get("min_expectancy_r", -0.10)),
    )

    # Time rules (trade-level only)
    tcfg = cfg.get("time_rules", {}) or {}
    time_rules = TimeRules(
        max_ready_minutes=int(tcfg.get("max_ready_minutes", 10)),
        max_trade_minutes=int(tcfg.get("max_trade_minutes", 240)),
        cooldown_minutes=int(tcfg.get("cooldown_minutes", 30)),
    )

    # Exposure controller
    exposure = ExposureController(correlated_groups=cfg.get("correlated_groups") or [["BTC/USDT", "ETH/USDT"]])

    # Trade state persistence
    trade_state_path = str(cfg.get("trade_state_path", "logs/trade_state.json"))
    trade = load_trade_state(trade_state_path)

    # Outcome tracker (NEW: reads TradeState, writes outcomes, feeds RiskEngine)
    ocfg_raw = cfg.get("outcome_tracker", {}) or {}
    ocfg_raw = dict(ocfg_raw)
    # Ensure paths align with app-level paths
    ocfg_raw.setdefault("outcome_log_path", outcome_log_path)
    ocfg_raw.setdefault("trade_state_path", trade_state_path)
    outcome_cfg = OutcomeConfig(**ocfg_raw)

    def send_outcome(text: str):
        # OutcomeTracker uses sync callable; we schedule async send
        try:
            asyncio.create_task(send_text(bot, chat_id, text))
        except Exception:
            pass

    outcome_tracker = OutcomeTracker(
        cfg=outcome_cfg,
        exchange=ex,
        ltf=ltf,
        risk=risk_engine,
        execution_mode=mode,
        send=send_outcome,
    )
    outcome_poll_s = int(ocfg_raw.get("poll_seconds", 60))

    # FSM per-symbol
    fsm_by_symbol: dict[str, FSM] = {s: FSM(ProjectState.IDLE) for s in symbols}

    # Runtime memory
    last_lfeat_exec = {s: None for s in symbols}
    edge_lost_dedupe = {"key": ""}

    # Decision dedupe across restarts
    decision_ids: set[str] = load_existing_decision_ids(decision_log_path)

    # Symbol pause
    paused_symbols: set[str] = set()

    # vNext engines
    scenario_engine = ScenarioEngineV1()
    edge_engine = EdgeEngineV1()
    capital_engine = CapitalRegimeEngineV1()
    exec_engine = ExecutionEngineV1()

    # Scenario state cache
    prev_scenario: dict[str, object] = {s: None for s in symbols}
    last_scenario_sig: dict[str, tuple] = {}
    user_last_sig: dict[str, tuple] = {}

    # =========================
    # Helpers
    # =========================

    def parse_symbol_from_text(text: str | None) -> tuple[str, str | None]:
        parts = (text or "").split()
        symbol = parts[1].upper() if len(parts) > 1 else symbols[0]
        if symbol not in symbols:
            return symbols[0], f"Unknown symbol: {symbol}\nAvailable: {', '.join(symbols)}"
        return symbol, None

    def infer_side_from_state(state) -> str:
        v = str(getattr(state, "value", "")).upper()
        if "UP" in v:
            return "LONG"
        if "DOWN" in v:
            return "SHORT"
        return "NONE"

    def get_derivs_for(symbol_tv: str):
        try:
            der = compute_deriv_features(
                symbol_tv,
                oi_period=oi_tf,
                oi_limit=oi_limit,
                funding_limit=funding_limit,
                z_window=z_window,
            )
            return der, None
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    def gate_ok(state, conf_final: int) -> bool:
        try:
            return (str(getattr(state, "value", state)) in allow_states_gate) and (int(conf_final) >= IMPORTANT_CONF)
        except Exception:
            return False

    def compute_exec_feats(hdf, ldf_exec):
        try:
            out_exec = classify_state(hdf, ldf_exec, deriv=None)
            _, _, _, _, lfeat = unpack_state_out(out_exec)
            return lfeat
        except Exception:
            return None

    def entry_status(state, hfeat, lfeat, prev_lfeat) -> str:
        if prev_lfeat is None:
            return "WAIT"
        d_imp = prev_lfeat.impulse - lfeat.impulse
        d_vol = lfeat.vol_conf - prev_lfeat.vol_conf

        if state.value == "PULLBACK_DOWN":
            if (lfeat.bias <= 0) and d_imp > 0.25 and d_vol > 0.10 and lfeat.vol_conf > 0.35:
                return "READY"
            return "WAIT"

        if state.value == "PULLBACK_UP":
            if (lfeat.bias >= 0) and d_imp > 0.25 and d_vol > 0.10 and lfeat.vol_conf > 0.35:
                return "READY"
            return "WAIT"

        if state.value == "TREND_DOWN":
            if lfeat.bias == -1 and lfeat.vol_conf > 0.7:
                return "READY"
            return "WAIT"

        if state.value == "TREND_UP":
            if lfeat.bias == +1 and lfeat.vol_conf > 0.7:
                return "READY"
            return "WAIT"

        return "WAIT"

    def compute_block_reasons(
        *,
        fsm_state: ProjectState,
        state,
        conf_final: int,
        entry_raw: str,
        rr: float | None,
        symbol: str,
    ) -> list[str]:
        reasons: list[str] = []

        if symbol in paused_symbols:
            reasons.append("Symbol: PAUSED")

        if fsm_state == ProjectState.PAUSED or risk_engine.should_pause():
            reasons.append("System: PAUSED")

        allowed_state = str(getattr(state, "value", state)) in allow_states_gate
        conf_ok = int(conf_final) >= IMPORTANT_CONF
        if not allowed_state:
            reasons.append("Gate closed (HTF state not allowed)")
        if not conf_ok:
            reasons.append(f"Gate closed (confidence < {IMPORTANT_CONF})")

        if entry_raw != "READY":
            reasons.append("No valid entry (LTF not READY)")

        if trade.has_open():
            reasons.append("Trade already OPEN")

        can_exp, exp_reason = exposure.can_open(symbol)
        if not can_exp:
            reasons.append(str(exp_reason))

        ok_risk, risk_reason = risk_engine.can_trade(conf_final, float(rr or 0.0), fsm_state)
        if not ok_risk:
            reasons.append(str(risk_reason))

        if allowed_hours is not None:
            h = now_utc_hour()
            start_h, end_h = allowed_hours[0], allowed_hours[1]
            if not (start_h <= h <= end_h):
                reasons.append(f"Time: outside allowed_hours_utc [{start_h},{end_h}]")

        out: list[str] = []
        seen = set()
        for r in reasons:
            r = str(r).strip()
            if r and r not in seen:
                out.append(r)
                seen.add(r)
        return out

    def trade_ok_from_reasons(reasons: list[str]) -> bool:
        return len(reasons) == 0

    def user_entry_view(gate_is_open: bool, entry_raw: str, trade_ok: bool) -> str:
        if not gate_is_open:
            return "DO NOTHING"
        if entry_raw != "READY":
            return "WAIT"
        return "READY" if trade_ok else "WAIT"

    def user_sig(symbol: str, fsm_state: ProjectState, action: str, block_reasons: list[str] | None) -> tuple:
        br = tuple(block_reasons or [])
        return (symbol, fsm_state.value, action, br)

    def should_send_user(symbol: str, sig: tuple) -> bool:
        prev = user_last_sig.get(symbol)
        if prev == sig:
            return False
        user_last_sig[symbol] = sig
        return True

    def fsm_tick_for_symbol(symbol: str, gate_is_open: bool, entry_raw: str) -> tuple[ProjectState, ProjectState]:
        fsm = fsm_by_symbol[symbol]
        prev = fsm.state

        if fsm.state == ProjectState.PAUSED:
            return prev, fsm.state

        if trade.has_open():
            if trade.symbol == symbol:
                if fsm.state != ProjectState.IN_TRADE:
                    fsm.transition(ProjectState.IN_TRADE, reason="trade_open")
            else:
                if fsm.state != ProjectState.GATE_CLOSED:
                    fsm.transition(ProjectState.GATE_CLOSED, reason="other_symbol_while_trade_open")
            return prev, fsm.state

        if gate_is_open:
            if fsm.state in (ProjectState.IDLE, ProjectState.GATE_CLOSED):
                fsm.transition(ProjectState.GATE_OPEN, reason="")
            if fsm.state == ProjectState.GATE_OPEN:
                fsm.transition(ProjectState.WAIT_ENTRY, reason="")
            if fsm.state == ProjectState.WAIT_ENTRY and entry_raw == "READY":
                fsm.transition(ProjectState.READY, reason="")
            if fsm.state == ProjectState.READY and entry_raw != "READY":
                fsm.transition(ProjectState.WAIT_ENTRY, reason="entry_not_ready")
        else:
            if fsm.state in (ProjectState.GATE_OPEN, ProjectState.WAIT_ENTRY, ProjectState.READY):
                fsm.transition(ProjectState.GATE_CLOSED, reason="gate_closed")
            elif fsm.state == ProjectState.IDLE:
                fsm.transition(ProjectState.GATE_CLOSED, reason="gate_closed")

        return prev, fsm.state

    def log_scenario_event(
        *,
        symbol: str,
        scenario,
        edge,
        capital,
        exec_plan,
    ) -> None:
        sig = (
            getattr(scenario.state, "value", str(scenario.state)),
            str(getattr(scenario, "side", "")),
            getattr(edge.edge, "value", str(edge.edge)),
            getattr(capital.regime, "value", str(capital.regime)),
            str(getattr(exec_plan, "action", "")),
            mode,
        )
        if last_scenario_sig.get(symbol) == sig:
            return
        last_scenario_sig[symbol] = sig

        rs = ""
        try:
            rs = "; ".join(list(getattr(scenario, "reasons", []) or [])[:2])
        except Exception:
            rs = ""
        bs = ""
        try:
            bs = "; ".join(list(getattr(edge, "blockers", []) or [])[:2])
        except Exception:
            bs = ""

        append_csv_row(
            scenario_log_path,
            scenario_header,
            [
                utc_iso(),
                symbol,
                getattr(scenario.state, "value", str(scenario.state)),
                str(getattr(scenario, "side", "")),
                str(getattr(scenario, "phase", "")),
                int(getattr(scenario, "bars_alive", 0) or 0),
                int(getattr(scenario, "weak_bars", 0) or 0),
                int(getattr(scenario, "invalidation_hits", 0) or 0),
                str(getattr(scenario, "invalidation_reason", "")),
                str(getattr(scenario, "invalidation_detail", "")),
                getattr(edge.edge, "value", str(edge.edge)),
                getattr(capital.regime, "value", str(capital.regime)),
                safe_float(getattr(capital, "leverage", 0.0)),
                safe_float(getattr(capital, "risk_pct", 0.0)),
                safe_float(getattr(capital, "position_usd", 0.0)),
                str(getattr(exec_plan, "action", "")),
                mode,
                rs,
                bs,
            ],
        )

    def _price_apply_bps(price: float, bps: float, worse_for: str) -> float:
        p = float(price)
        k = float(bps) / 10000.0
        if worse_for == "BUY":
            return p * (1.0 + k)
        if worse_for == "SELL":
            return p * (1.0 - k)
        return p

    def compute_catastrophic_sl(scenario, entry_px: float) -> float:
        side = getattr(scenario, "side", None)
        kl = getattr(scenario, "key_levels", {}) or {}
        e = float(entry_px)

        if side == "LONG":
            cands = []
            if "mtf_range_low" in kl:
                cands.append(float(kl["mtf_range_low"]))
            if "htf_low" in kl:
                cands.append(float(kl["htf_low"]))
            if cands:
                return min(cands)
            return e * (1.0 - 0.012)

        if side == "SHORT":
            cands = []
            if "mtf_range_high" in kl:
                cands.append(float(kl["mtf_range_high"]))
            if "htf_high" in kl:
                cands.append(float(kl["htf_high"]))
            if cands:
                return max(cands)
            return e * (1.0 + 0.012)

        return e

    def vnext_decision_id(symbol: str, ldf) -> str:
        bar_id = bar_epoch_from_df(ldf)
        return f"VNX|{symbol}|{ltf}|{bar_id}"

    def append_decision_vnext_if_new(
        *,
        decision_id: str,
        symbol: str,
        side: str,
        entry_price: float,
        sl_price: float,
        risk_pct: float,
        position_size: float,
        fsm_state: ProjectState,
        lock_reason: str,
    ) -> bool:
        if decision_id in decision_ids:
            return False
        decision_ids.add(decision_id)

        append_csv_row(
            decision_log_path,
            decision_header,
            [
                utc_iso(),
                decision_id,
                symbol,
                htf,
                ltf,
                "VNEXT",
                side,
                0,
                0,
                f"{entry_price:.8f}",
                f"{sl_price:.8f}",
                "",
                "",
                "",
                fsm_state.value,
                True,
                f"{risk_pct:.4f}",
                f"{position_size:.8f}",
                lock_reason,
            ],
        )
        return True

    # =========================
    # vNext evaluation helper
    # =========================

    def eval_vnext(symbol: str, hdf, mdf, ldf, deriv):
        ctx = ScenarioContext(symbol=symbol, htf=htf, mtf=mtf, ltf=ltf)
        prev = prev_scenario.get(symbol)
        sc = scenario_engine.evaluate(ctx=ctx, htf_df=hdf, mtf_df=mdf, deriv=deriv, prev=prev)
        prev_scenario[symbol] = sc

        correlation_ok = True
        session_ok = True

        ed = edge_engine.evaluate(
            scenario=sc,
            mtf_df=mdf,
            ltf_df=ldf,
            deriv=deriv,
            correlation_ok=correlation_ok,
            session_ok=session_ok,
        )

        acct = cfg.get("account", {}) or {}
        equity = float(acct.get("balance", 0.0) or 0.0)
        cap = capital_engine.choose(equity_usd=equity, edge=ed)

        in_pos = bool(trade.has_open() and trade.symbol == symbol)
        ex_plan = exec_engine.decide(scenario=sc, edge=ed, capital=cap, in_position=in_pos)

        log_scenario_event(symbol=symbol, scenario=sc, edge=ed, capital=cap, exec_plan=ex_plan)
        return sc, ed, cap, ex_plan

    # =========================
    # Rendering (user/debug)
    # =========================

    async def build_user_view(symbol: str) -> dict:
        hdf = fetch_ohlcv_df(ex, symbol, htf, limit)
        mdf = fetch_ohlcv_df(ex, symbol, mtf, limit)
        ldf = fetch_ohlcv_df(ex, symbol, ltf, limit)

        der, _ = get_derivs_for(symbol)

        out_gate = classify_state(hdf, mdf, deriv=der)
        state, conf, conf_base, hfeat, _mfeat = unpack_state_out(out_gate)

        lfeat = compute_exec_feats(hdf, ldf)
        if lfeat is None:
            gate_is_open = False
            entry_raw = "DO NOTHING"
        else:
            entry_raw = entry_status(state, hfeat, lfeat, last_lfeat_exec.get(symbol))
            last_lfeat_exec[symbol] = lfeat
            gate_is_open = gate_ok(state, int(conf))

        prev_fsm, now_fsm = fsm_tick_for_symbol(symbol, gate_is_open, entry_raw)

        block_reasons = compute_block_reasons(
            fsm_state=now_fsm,
            state=state,
            conf_final=int(conf),
            entry_raw=entry_raw,
            rr=None,
            symbol=symbol,
        )
        trade_ok = trade_ok_from_reasons(block_reasons)
        entry_view = user_entry_view(gate_is_open, entry_raw, trade_ok)

        sc, ed, cap, ex_plan = eval_vnext(symbol, hdf, mdf, ldf, der)

        return {
            "symbol": symbol,
            "state": state,
            "confidence": int(conf),
            "confidence_base": conf_base,
            "prev_fsm": prev_fsm,
            "fsm": now_fsm,
            "trade_ok": trade_ok,
            "block_reasons": block_reasons,
            "entry_raw": entry_raw,
            "entry_view": entry_view,
            "scenario": sc,
            "edge": ed,
            "capital": cap,
            "exec_plan": ex_plan,
        }

    async def render_state_for(symbol: str) -> str:
        v = await build_user_view(symbol)
        return format_user_view(
            symbol=v["symbol"],
            state=v["state"],
            confidence=v["confidence"],
            fsm_state=v["fsm"],
            trade_ok=v["trade_ok"],
            block_reasons=v["block_reasons"],
            entry_view=v["entry_view"],
            plan=None,
        )

    async def render_debug_for(symbol: str) -> str:
        hdf = fetch_ohlcv_df(ex, symbol, htf, limit)
        mdf = fetch_ohlcv_df(ex, symbol, mtf, limit)
        ldf = fetch_ohlcv_df(ex, symbol, ltf, limit)

        der, der_err = get_derivs_for(symbol)
        dbg_obj = classify_state_debug(hdf, mdf, deriv=der)
        state = dbg_obj["state"]
        conf = int(dbg_obj["confidence"])
        conf_base = int(dbg_obj["confidence_base"])
        hfeat = dbg_obj["htf_feats"]

        lfeat = compute_exec_feats(hdf, ldf)
        if lfeat is None:
            entry_raw = "DO NOTHING"
        else:
            entry_raw = entry_status(state, hfeat, lfeat, last_lfeat_exec.get(symbol))
            last_lfeat_exec[symbol] = lfeat

        gate_is_open = gate_ok(state, conf)
        _prev, fsm_now = fsm_tick_for_symbol(symbol, gate_is_open, entry_raw)

        reasons = compute_block_reasons(
            fsm_state=fsm_now,
            state=state,
            conf_final=conf,
            entry_raw=entry_raw,
            rr=0.0,
            symbol=symbol,
        )

        sc, ed, cap, ex_plan = eval_vnext(symbol, hdf, mdf, ldf, der)

        lines = [
            "DEBUG MODE — NOT FOR TRADING",
            f"{symbol}",
            f"EXEC_MODE: {mode} (live_armed={live_armed})",
            f"FSM: {fsm_now.value}",
            f"State: {state.value}",
            f"CONF: base={conf_base} final={conf}",
            f"GATE_OK: {bool(gate_is_open)}",
            f"ENTRY: {entry_raw}",
        ]
        if der is None:
            lines.append(f"DERIV: error={der_err}")
        else:
            try:
                lines.append(
                    "DERIV: "
                    f"funding_now={getattr(der, 'funding_now', 0.0):.4f};"
                    f"funding_z={getattr(der, 'funding_z', 0.0):.4f};"
                    f"oi_change={getattr(der, 'oi_change', 0.0):.4f};"
                    f"oi_z={getattr(der, 'oi_z', 0.0):.4f}"
                )
            except Exception:
                pass

        if reasons:
            lines.append("BLOCK_REASONS:")
            for r in reasons[:12]:
                lines.append(f"- {r}")

        lines.append("")
        lines.append("=== vNext (Scenario/Edge/Capital/Exec) ===")
        lines.append(
            f"SCENARIO: {getattr(sc.state, 'value', sc.state)} "
            f"side={getattr(sc, 'side', '')} phase={getattr(sc, 'phase', '')} "
            f"alive={getattr(sc,'bars_alive',0)} weak={getattr(sc,'weak_bars',0)} hits={getattr(sc,'invalidation_hits',0)} "
            f"inv={getattr(sc,'invalidation_reason','')} detail={getattr(sc,'invalidation_detail','')}"
        )
        lines.append(f"EDGE: {getattr(ed.edge, 'value', ed.edge)} blockers={getattr(ed,'blockers',[])}")
        lines.append(f"CAPITAL: regime={getattr(cap.regime, 'value', cap.regime)} lev={cap.leverage} risk%={cap.risk_pct} pos_usd={cap.position_usd}")
        lines.append(f"EXEC: action={ex_plan.action} meta={ex_plan.meta}")

        return "\n".join(lines)

    # =========================
    # Handlers
    # =========================

    @dp.message(F.text == "/id")
    async def cmd_id(msg: Message):
        await msg.answer(f"chat_id = {msg.chat.id}")

    @dp.message(Command("help"))
    async def cmd_help(msg: Message):
        await msg.answer(HELP_TEXT, reply_markup=help_keyboard(symbols))

    @dp.message(F.text == "/start")
    async def cmd_start(msg: Message):
        await msg.answer(HELP_TEXT, reply_markup=help_keyboard(symbols))

    @dp.message(Command("pause"))
    async def cmd_pause(msg: Message):
        risk_engine.set_manual_pause(True, reason="MANUAL")
        for s in symbols:
            fsm_by_symbol[s].set_paused("manual_pause")
        await msg.answer("PAUSED")

    @dp.message(Command("resume"))
    async def cmd_resume(msg: Message):
        risk_engine.set_manual_pause(False, reason="")
        for s in symbols:
            fsm_by_symbol[s].set_idle()
        await msg.answer("RESUMED")

    @dp.message(Command("pause_symbol"))
    async def cmd_pause_symbol(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return
        paused_symbols.add(symbol)
        await msg.answer(f"SYMBOL PAUSED: {symbol}")

    @dp.message(Command("resume_symbol"))
    async def cmd_resume_symbol(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return
        paused_symbols.discard(symbol)
        await msg.answer(f"SYMBOL RESUMED: {symbol}")

    @dp.message(Command("arm"))
    async def cmd_arm(msg: Message):
        nonlocal live_armed
        if mode != "LIVE":
            await msg.answer("ARM ignored: mode is not LIVE.")
            return
        live_armed = True
        await msg.answer("LIVE ARMED")

    @dp.message(Command("disarm"))
    async def cmd_disarm(msg: Message):
        nonlocal live_armed
        live_armed = False
        await msg.answer("LIVE DISARMED")

    @dp.message(Command("close_trade"))
    async def cmd_close_trade(msg: Message):
        trade.close()
        trade.reset()
        save_trade_state(trade_state_path, trade)
        exposure.clear()
        for s in symbols:
            fsm_by_symbol[s].set_idle()
        await msg.answer("Trade state cleared.")

    @dp.message(F.text.startswith("/state"))
    async def cmd_state(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return
        await msg.answer(await render_state_for(symbol))

    @dp.message(F.text.startswith("/debug"))
    async def cmd_debug(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return
        await msg.answer(await render_debug_for(symbol))

    @dp.message(F.text.startswith("/levels"))
    async def cmd_levels(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return

        v = await build_user_view(symbol)
        if not (v["entry_raw"] == "READY" and gate_ok(v["state"], v["confidence"])):
            return

        hdf = fetch_ohlcv_df(ex, symbol, htf, limit)
        ldf = fetch_ohlcv_df(ex, symbol, ltf, limit)
        der, _ = get_derivs_for(symbol)

        tml = build_tml(
            htf_df=hdf,
            ltf_df=ldf,
            state=v["state"],
            entry={"action": "READY", "side": infer_side_from_state(v["state"]), "price": float(ldf["close"].iloc[-1])},
            conf_final=v["confidence"],
            deriv=der,
            psy=None,
        )

        await msg.answer(json.dumps(tml, ensure_ascii=False, indent=2))

    @dp.callback_query(lambda c: c.data and (c.data.startswith("state:") or c.data.startswith("debug:")))
    async def on_help_button(cb: CallbackQuery):
        data = cb.data or ""
        mode_btn, sym = data.split(":", 1)
        symbol = sym.upper()

        if symbol not in symbols:
            await cb.answer()
            if cb.message:
                await cb.message.answer(f"Unknown symbol: {symbol}\nAvailable: {', '.join(symbols)}")
            return

        await cb.answer()

        if not cb.message:
            return

        if mode_btn == "state":
            v = await build_user_view(symbol)
            action = v["entry_view"] if v["trade_ok"] else "DO NOTHING"
            sig = user_sig(symbol, v["fsm"], action, v["block_reasons"])
            if not should_send_user(symbol, sig):
                await cb.answer("No change", show_alert=False)
                return

            text = format_user_view(
                symbol=v["symbol"],
                state=v["state"],
                confidence=v["confidence"],
                fsm_state=v["fsm"],
                trade_ok=v["trade_ok"],
                block_reasons=v["block_reasons"],
                entry_view=v["entry_view"],
                plan=None,
            )
            if text:
                await cb.message.answer(text)
        else:
            await cb.message.answer(await render_debug_for(symbol))

    @dp.message(F.text)
    async def fallback(msg: Message):
        await msg.answer(HELP_TEXT, reply_markup=help_keyboard(symbols))

    # =========================
    # Loops
    # =========================

    async def engine_loop():
        nonlocal chat_id

        while True:
            try:
                # Time max in trade => close local trade state (PAPER/LIVE) and notify
                if trade.has_open() and time_rules.trade_expired(trade.opened_at_utc) and chat_id != 0:
                    key = f"EDGE_LOST|TIME_MAX|{trade.decision_id}"
                    if edge_lost_dedupe["key"] != key:
                        sym = trade.symbol or ""
                        fsm = fsm_by_symbol.get(sym)
                        prev_state = fsm.state if fsm else ProjectState.IN_TRADE
                        if fsm:
                            fsm.transition(ProjectState.EDGE_LOST, reason="MAX_TIME_IN_TRADE")
                            fsm.transition(ProjectState.COOLDOWN, reason="edge_lost")

                        if mode in ("PAPER", "LIVE"):
                            trade.close()
                            trade.reset()
                            save_trade_state(trade_state_path, trade)
                            exposure.clear()

                        msg_txt = (
                            f"{sym}\n"
                            f"FSM: {prev_state.value} -> COOLDOWN\n"
                            "ACTION: DO NOTHING\n"
                            "EDGE LOST — EXIT IMMEDIATELY\n"
                            "Reason: MAX_TIME_IN_TRADE"
                        )
                        await send_text(bot, chat_id, msg_txt)
                        edge_lost_dedupe["key"] = key

                for s in symbols:
                    hdf = fetch_ohlcv_df(ex, s, htf, limit)
                    mdf = fetch_ohlcv_df(ex, s, mtf, limit)
                    ldf = fetch_ohlcv_df(ex, s, ltf, limit)

                    der, _ = get_derivs_for(s)

                    sc, ed, cap, ex_plan = eval_vnext(s, hdf, mdf, ldf, der)

                    # symbol pause blocks OPEN only
                    if s in paused_symbols and ex_plan.action == "OPEN":
                        continue

                    # allowed hours blocks OPEN only
                    if allowed_hours is not None and ex_plan.action == "OPEN":
                        h = now_utc_hour()
                        start_h, end_h = allowed_hours[0], allowed_hours[1]
                        if not (start_h <= h <= end_h):
                            continue

                    # kill-switch: paused blocks OPEN only
                    if (risk_engine.should_pause() or fsm_by_symbol[s].state == ProjectState.PAUSED) and ex_plan.action == "OPEN":
                        continue

                    in_pos = bool(trade.has_open() and trade.symbol == s)

                    if mode == "OBSERVE":
                        continue

                    if mode == "SHADOW":
                        if ex_plan.action == "OPEN" and not in_pos:
                            entry = float(ldf["close"].iloc[-1])
                            sl = float(compute_catastrophic_sl(sc, entry))
                            did = vnext_decision_id(s, ldf)
                            entry_sim = _price_apply_bps(entry, simulate_slippage_bps, "BUY" if sc.side == "LONG" else "SELL")

                            append_decision_vnext_if_new(
                                decision_id=did,
                                symbol=s,
                                side=str(sc.side),
                                entry_price=entry_sim,
                                sl_price=sl,
                                risk_pct=float(getattr(cap, "risk_pct", 0.0)),
                                position_size=0.0,
                                fsm_state=fsm_by_symbol[s].state,
                                lock_reason="SHADOW_OPEN",
                            )
                            await send_text(bot, chat_id, f"{s}\nEXEC: WOULD OPEN ({sc.side})\nmode=SHADOW")
                        elif ex_plan.action == "CLOSE" and in_pos:
                            await send_text(bot, chat_id, f"{s}\nEXEC: WOULD CLOSE\nmode=SHADOW")
                        continue

                    if mode == "PAPER":
                        if ex_plan.action == "OPEN" and not in_pos:
                            entry = float(ldf["close"].iloc[-1])
                            sl = float(compute_catastrophic_sl(sc, entry))
                            did = vnext_decision_id(s, ldf)
                            entry_sim = _price_apply_bps(entry, simulate_slippage_bps, "BUY" if sc.side == "LONG" else "SELL")

                            trade.plan(decision_id=did, symbol=s, side=str(sc.side), entry_price=entry_sim, sl=sl)
                            trade.open()
                            save_trade_state(trade_state_path, trade)
                            exposure.set_open(trade.symbol, trade.side)
                            fsm_by_symbol[s].transition(ProjectState.IN_TRADE, reason="paper_open")

                            append_decision_vnext_if_new(
                                decision_id=did,
                                symbol=s,
                                side=str(sc.side),
                                entry_price=entry_sim,
                                sl_price=sl,
                                risk_pct=float(getattr(cap, "risk_pct", 0.0)),
                                position_size=0.0,
                                fsm_state=fsm_by_symbol[s].state,
                                lock_reason="PAPER_OPEN",
                            )
                            risk_engine.on_trade_opened()
                            await send_text(bot, chat_id, f"{s}\nEXEC: PAPER OPEN ({sc.side})\nentry={entry_sim:.6f} sl={sl:.6f}")
                        elif ex_plan.action == "CLOSE" and in_pos:
                            trade.close()
                            trade.reset()
                            save_trade_state(trade_state_path, trade)
                            exposure.clear()
                            fsm_by_symbol[s].transition(ProjectState.COOLDOWN, reason="paper_close")
                            await send_text(bot, chat_id, f"{s}\nEXEC: PAPER CLOSE\nreason={ex_plan.meta.get('reason','')}")
                        continue

                    if mode == "LIVE":
                        if ex_plan.action == "OPEN" and not live_armed:
                            continue

                        if ex_plan.action == "OPEN" and not in_pos:
                            entry = float(ldf["close"].iloc[-1])
                            sl = float(compute_catastrophic_sl(sc, entry))
                            did = vnext_decision_id(s, ldf)
                            entry_sim = _price_apply_bps(entry, simulate_slippage_bps, "BUY" if sc.side == "LONG" else "SELL")

                            trade.plan(decision_id=did, symbol=s, side=str(sc.side), entry_price=entry_sim, sl=sl)
                            trade.open()
                            save_trade_state(trade_state_path, trade)
                            exposure.set_open(trade.symbol, trade.side)
                            fsm_by_symbol[s].transition(ProjectState.IN_TRADE, reason="live_open")

                            append_decision_vnext_if_new(
                                decision_id=did,
                                symbol=s,
                                side=str(sc.side),
                                entry_price=entry_sim,
                                sl_price=sl,
                                risk_pct=float(getattr(cap, "risk_pct", 0.0)),
                                position_size=0.0,
                                fsm_state=fsm_by_symbol[s].state,
                                lock_reason="LIVE_OPEN",
                            )
                            risk_engine.on_trade_opened()
                            await send_text(bot, chat_id, f"{s}\nEXEC: LIVE OPEN (state-only)\narmed={live_armed}\nentry={entry_sim:.6f} sl={sl:.6f}")
                        elif ex_plan.action == "CLOSE" and in_pos:
                            trade.close()
                            trade.reset()
                            save_trade_state(trade_state_path, trade)
                            exposure.clear()
                            fsm_by_symbol[s].transition(ProjectState.COOLDOWN, reason="live_close")
                            await send_text(bot, chat_id, f"{s}\nEXEC: LIVE CLOSE (state-only)\nreason={ex_plan.meta.get('reason','')}")
                        continue

            except Exception as e:
                if chat_id != 0:
                    await send_text(bot, chat_id, f"Engine error: {type(e).__name__}: {e}")

            await asyncio.sleep(poll_s)

    async def outcome_loop():
        while True:
            try:
                # NEW: tracker reads TradeState itself and writes final outcomes,
                # plus feeds RiskEngine.register_trade_result(r)
                outcome_tracker.run_once()
            except Exception:
                pass
            await asyncio.sleep(outcome_poll_s)

    asyncio.create_task(engine_loop())
    asyncio.create_task(outcome_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
