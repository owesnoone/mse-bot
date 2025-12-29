# app.py
from __future__ import annotations

import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import asyncio
import csv
import json
import math
import tempfile
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

import yaml
import hashlib
import socket
from typing import Any, Callable, Dict
from aiogram import Bot, Dispatcher, F
from aiogram.types import BotCommand, CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command

# runtime markers for logging
RUNTIME_RUN_ID = ""
RUNTIME_MODE = ""
RUNTIME_DRY_RUN = ""

# Feature flags for features that were execution-layer but kept for reference
@dataclass
class FeatureFlags:
    live_auto_enabled: bool = False
    price_source: str = "mark"
    live_dry_run: bool = True
    proof_auto_resume_on_start: bool = False
    confirm_timeout_sec: int = 20
    cancel_foreign_orders: bool = False
    proof_crash_alerts: bool = True
    proof_max_errors_per_hour: int = 3
    exchange_error_pause_seconds: int = 60

from core.fsm import FSM, ProjectState
from core.mse import classify_state, classify_state_debug
from core.outcomes import OutcomeConfig, OutcomeTracker, OutcomeTrackerWithSinks
from core.risk import RiskEngine
from core.equity import EquityManager
from core.edge_decay import EdgeDecay
from core.time_rules import TimeRules
from core.trade_state import load_trade_state, save_trade_state
from core.exposure import ExposureController
from core.tml import build_tml
from accounting.equity_curve import EquityCurve
from accounting.ledger import Ledger

from tg.messages import (
    HELP_TEXT,
    help_keyboard,
    format_state_view,
    format_debug_view,
    format_last_view,
    state_keyboard,
)

from runtime.heartbeat import Heartbeat

from core.scenario.types import ScenarioContext
from exchanges.binance_ccxt import BinanceCcxtAdapter
from core.scenario.impl_v1 import ScenarioEngineV1
from core.edge.impl_v1 import EdgeEngineV1
from core.capital.impl_v1 import CapitalRegimeEngineV1
from core.execution.impl_v1 import ExecutionEngineV1
# Runner imported lazily when enabled

from data.feed import fetch_ohlcv_df
from data.feed import make_exchange
from tg.bot import send_text

from data.derivatives import compute_deriv_features

# Confirm rejection reasons
class ConfirmRejectReason:
    NO_PENDING = "NO_PENDING"
    STALE = "STALE"
    NOT_READY = "NOT_READY"
    PAUSED = "PAUSED"
    KILLED = "KILLED"
    RISK_PAUSED = "RISK_PAUSED"
    TRADE_OPEN = "TRADE_OPEN"
    MODE_NOT_PAPER = "MODE_NOT_PAPER"
    DISARMED = "DISARMED"
    ALREADY_EXECUTED = "ALREADY_EXECUTED"
    DUP_ACTION = "DUP_ACTION"
    NOTHING_TO_REHYDRATE = "NOTHING_TO_REHYDRATE"

# =========================
# Auto-off sink
# =========================


class AutoOffController:
    def __init__(
        self,
        *,
        ui_state: dict,
        save_ui_state_fn,
        get_mode_fn,
        get_mode_cfg_fn,
        set_mode_fn,
        set_global_pause_fn,
        emit_event_fn,
        log_ui_action_fn,
    ):
        self.ui_state = ui_state
        self.save_ui_state = save_ui_state_fn
        self.get_mode = get_mode_fn
        self.get_mode_cfg = get_mode_cfg_fn
        self.set_mode = set_mode_fn
        self.set_global_pause = set_global_pause_fn
        self.emit_event = emit_event_fn
        self.log_ui_action = log_ui_action_fn

    @staticmethod
    def _safe_float(val: Any) -> float:
        try:
            return float(val)
        except Exception:
            return 0.0

    def _update_equity(self, final: dict[str, Any]) -> float:
        eq = self._safe_float(self.ui_state.get("aggro_equity", 0.0))
        peak = self._safe_float(self.ui_state.get("aggro_peak_equity", eq))

        equity_after = final.get("equity_after") or final.get("equity")
        delta_r = None
        if equity_after is not None:
            try:
                eq = float(equity_after)
            except Exception:
                eq = eq
        else:
            delta_r = (
                final.get("combined_exit_r")
                or final.get("r_multiple")
                or final.get("runner_exit_r")
                or 0.0
            )
            eq += self._safe_float(delta_r)

        peak = max(peak, eq)
        self.ui_state["aggro_equity"] = eq
        self.ui_state["aggro_peak_equity"] = peak

        if peak > 0:
            return max(0.0, (peak - eq) / peak * 100.0)
        return 0.0

    def on_final_outcome(self, final: dict[str, Any]) -> None:
        mode = self.get_mode()
        cfg = self.get_mode_cfg(mode)
        if not cfg:
            return

        exit_type = str(final.get("status") or final.get("exit_type") or "").upper()
        # Counters
        if mode == "AGGRO":
            self.ui_state["aggro_trades_total"] = int(self.ui_state.get("aggro_trades_total", 0)) + 1
            if exit_type == "SL":
                self.ui_state["aggro_sl_streak"] = int(self.ui_state.get("aggro_sl_streak", 0)) + 1
            else:
                self.ui_state["aggro_sl_streak"] = 0
        else:
            # In NORMAL keep counters but do not trigger
            if exit_type == "SL":
                self.ui_state["aggro_sl_streak"] = 0

        dd_from_peak_pct = self._update_equity(final)

        # Auto-off only in AGGRO
        if mode != "AGGRO":
            self.save_ui_state()
            return

        reason = None
        max_dd = float(cfg.get("max_dd_from_peak_pct", 0) or 0)
        max_sl = int(cfg.get("max_consecutive_sl", 0) or 0)
        max_tr = int(cfg.get("max_trades_total", 0) or 0)

        if max_dd > 0 and dd_from_peak_pct >= max_dd:
            reason = "DD"
        if reason is None and max_sl and int(self.ui_state.get("aggro_sl_streak", 0)) >= max_sl:
            reason = "SL_STREAK"
        if reason is None and max_tr and int(self.ui_state.get("aggro_trades_total", 0)) >= max_tr:
            reason = "MAX_TRADES"

        if reason:
            target = str(cfg.get("auto_off_to", "NORMAL")).upper()
            pause_flag = bool(cfg.get("auto_off_pause", True))
            self.set_mode(target, actor="system", reason=f"AGGRO_AUTO_OFF:{reason}")
            if pause_flag:
                self.set_global_pause(True, actor="system", reason=f"AGGRO_AUTO_OFF:{reason}")
            try:
                self.emit_event("AGGRO_AUTO_OFF", text=f"auto-off -> {target} ({reason})")
            except Exception:
                pass
            try:
                self.log_ui_action("AGGRO_AUTO_OFF", None, True, f"AGGRO_AUTO_OFF:{reason}", user_id=0)
            except Exception:
                pass

        self.save_ui_state()

# =========================
# Utils
# =========================

def resolve_config_path() -> str:
    args = sys.argv[1:]
    path = None
    for i, a in enumerate(args):
        if a in ("-c", "--config") and i + 1 < len(args):
            path = args[i + 1]
            break
    if not path:
        path = os.environ.get("MSE_CONFIG")
    if not path:
        path = "config.yaml"
    if not os.path.exists(path):
        raise FileNotFoundError(f"config not found: {os.path.abspath(path)}")
    return path


def validate_config(raw: dict, path: str) -> None:
    if not isinstance(raw, dict):
        raise ValueError(f"Bad YAML structure in {path}: expected mapping at root")
    excfg = raw.get("execution")
    if excfg is not None and not isinstance(excfg, dict):
        raise ValueError("Bad YAML: execution must be a mapping (check indentation)")
    # Catch common indentation mistakes
    top_keys = {"live_armed", "live_auto_enabled", "price_source"}
    for k in top_keys:
        if k in raw and isinstance(raw.get(k), (str, bool, int, float)):
            raise ValueError(f"Bad YAML: '{k}' must be under execution.* (indentation issue?)")


def load_cfg(path: str):
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    validate_config(data, path)
    return data


def config_fingerprint(path: str, cfg: dict) -> dict:
    try:
        with open(path, "rb") as f:
            h = hashlib.sha1(f.read()).hexdigest()
    except Exception:
        h = "unknown"
    try:
        mtime = os.path.getmtime(path)
    except Exception:
        mtime = 0
    symbols = []
    try:
        symbols = list((cfg.get("market", {}) or {}).get("symbols", []) or [])
    except Exception:
        symbols = []
    return {
        "path": os.path.abspath(path),
        "mtime": mtime,
        "sha1": h,
        "symbols": symbols,
    }


def file_sha1(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except Exception:
        return "unknown"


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


def log_ui(path: str, action: str, symbol: str | None, ok: bool, reason: str, user_id: int = 0) -> None:
    """Log UI action to CSV file (for audit trail)."""
    try:
        row = [
            datetime.now(timezone.utc).isoformat(),
            action,
            symbol or "",
            ok,
            reason,
            user_id,
        ]
        header = ["ts_utc", "action", "symbol", "ok", "reason", "user_id"]
        append_csv_row(path, header, row)
    except Exception as e:
        print(f"log_ui failed: {e}")


class ConfigError(Exception):
    pass


def get_exchange_cfg(cfg: dict) -> dict:
    ex = cfg.get("exchange")
    if ex is None or not isinstance(ex, dict):
        raise ConfigError("ConfigError: 'exchange' section missing or not a mapping (check YAML indentation)")
    name = str(ex.get("name", "")).strip()
    if not name:
        raise ConfigError("ConfigError: exchange.name is required")
    return ex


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


# Watch helpers
def conf_bucket_for(value: int, buckets: list[int]) -> str:
    try:
        v = int(value)
    except Exception:
        return "unknown"
    b = sorted(set(int(x) for x in buckets or [0, 50, 100]))
    for i in range(len(b) - 1):
        low, high = b[i], b[i + 1]
        if v < high:
            return f"{low}–{high-1}"
    return f"{b[-1]}+"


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


def is_finite_num(val) -> bool:
    try:
        import math
        return val is not None and math.isfinite(float(val))
    except Exception:
        return False


def _atomic_write_json(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_ui_state(path: str, symbols: list[str], default_armed: bool) -> dict:
    base = {
        "global_pause": False,
        "global_kill": False,
        "live_armed": bool(default_armed),
        "symbols": {s: {"paused": False, "killed": False} for s in symbols},
        "last_action_ts": {},
        "trade_mode_active": "NORMAL",
        "aggro_equity": 0.0,
        "aggro_peak_equity": 0.0,
        "aggro_sl_streak": 0,
        "aggro_trades_total": 0,
        "pending_plans": {},
    }
    if not path or not os.path.exists(path):
        return base
    try:
        data = json.load(open(path, "r", encoding="utf-8")) or {}
        base.update({k: data.get(k, base[k]) for k in ("global_pause", "live_armed", "last_action_ts") if k in base})
        base["global_kill"] = bool(data.get("global_kill", base["global_kill"]))
        base["trade_mode_active"] = str(data.get("trade_mode_active", base["trade_mode_active"])).upper()
        base["aggro_equity"] = float(data.get("aggro_equity", base["aggro_equity"]))
        base["aggro_peak_equity"] = float(data.get("aggro_peak_equity", base["aggro_peak_equity"]))
        base["aggro_sl_streak"] = int(data.get("aggro_sl_streak", base["aggro_sl_streak"]))
        base["aggro_trades_total"] = int(data.get("aggro_trades_total", base["aggro_trades_total"]))
        base["pending_plans"] = data.get("pending_plans", base["pending_plans"]) or {}
        base["live_plans"] = data.get("live_plans", base.get("live_plans", {})) or {}
        for s in symbols:
            sym_state = data.get("symbols", {}).get(s, {})
            base["symbols"][s] = {
                "paused": bool(sym_state.get("paused", False)),
                "killed": bool(sym_state.get("killed", False)),
            }
        return base
    except Exception:
        return base


def save_ui_state(path: str, state: dict) -> None:
    try:
        _atomic_write_json(path, state)
    except Exception:
        pass


def log_ui_action(
    path: str,
    ts: str,
    user_id: int,
    action: str,
    symbol: str | None,
    ok: bool,
    reason: str = "",
    action_id: str = "",
    callback_data: str = "",
) -> None:
    header = ["ts_utc", "user_id", "action", "symbol", "ok", "reason", "action_id", "callback_data", "actor"]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if not exists:
            w.writeheader()
        w.writerow({
            "ts_utc": ts,
            "user_id": user_id,
            "action": action,
            "symbol": symbol or "",
            "ok": "1" if ok else "0",
            "reason": reason,
            "action_id": action_id,
            "callback_data": callback_data,
            "actor": "system" if user_id == 0 else "user",
        })

    def log_ui(path: str, action: str, symbol: str | None, ok: bool, reason: str = "", user_id: int = 0, action_id: str = "", callback_data: str = "") -> None:
        ts = utc_iso()
        header = ["ts_utc", "user_id", "action", "symbol", "ok", "reason", "action_id", "callback_data", "actor"]
        ensure_parent_dir(path)
        exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if not exists:
            w.writeheader()
        w.writerow({
            "ts_utc": ts,
            "user_id": int(user_id),
            "action": action,
            "symbol": symbol or "",
            "ok": "1" if ok else "0",
            "reason": reason,
            "action_id": action_id,
            "callback_data": callback_data,
            "actor": "system" if int(user_id) == 0 else "user",
        })

def log_watch_event(path: str, row: dict):
    header = ["ts_utc", "symbol", "change_type", "old", "new", "suppressed", "reason"]
    ensure_parent_dir(path)
    exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if not exists:
            w.writeheader()
        w.writerow(row)

def append_event_log(path: str, row: dict):
    header = [
        "ts_utc",
        "run_id",
        "symbol",
        "decision_id",
        "action_id",
        "event_type",
        "side",
        "price",
        "qty",
        "r_multiple",
        "equity",
        "confidence_final",
        "market_state",
        "fsm_state",
        "reason",
        "source",
    ]
    if not path:
        return
    ensure_parent_dir(path)
    exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if not exists:
            w.writeheader()
        out = {k: row.get(k, "") for k in header}
        w.writerow(out)

unified_events_enabled = False
unified_events_path = ""
unified_events_keys: set[str] = set()

def emit_unified_event(row: dict):
    if not unified_events_enabled or not unified_events_path:
        return
    event_type = row.get('event_type', '')
    key_extra = '' if event_type in ['PAUSE', 'RESUME', 'KILL_REQUESTED', 'KILL_EXECUTED', 'ARM', 'DISARM'] else row.get('ts_utc', '')
    key = f"{row.get('run_id','')}|{row.get('symbol','')}|{event_type}|{row.get('decision_id','')}|{row.get('action_id','')}|{row.get('price','')}|{key_extra}"
    if key in unified_events_keys:
        return
    unified_events_keys.add(key)
    append_event_log(unified_events_path, row)

def append_execution_log(path: str, row: dict):
    header = [
        "ts_utc",
        "symbol",
        "action_id",
        "decision_id",
        "command",
        "executed_action",
        "trade_mode_active",
        "ok",
        "reason",
        "user_id",
        "fsm_state_before",
        "fsm_state_after",
        "trade_state_before",
        "trade_state_after",
        "pending_before_status",
        "pending_after_status",
        # unified extras
        "run_id",
        "mode",
        "dry_run",
        "blocked_by",
        "block_reasons",
        "exchange_order_id",
        "idempotent_noop",
    ]
    ensure_parent_dir(path)
    exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if not exists:
            w.writeheader()
        defaults = {
            "run_id": RUNTIME_RUN_ID,
            "mode": RUNTIME_MODE,
            "dry_run": RUNTIME_DRY_RUN,
        }
        merged = defaults.copy()
        merged.update(row or {})
        out = {k: merged.get(k, "") for k in header}
        w.writerow(out)


def _mode_cfg(trade_modes: dict, mode: str) -> dict:
    return (trade_modes.get(mode, {}) or trade_modes.get(mode.upper(), {}) or trade_modes.get(mode.lower(), {}) or {})

# =========================
# Main
# =========================

async def main():
    build_id = hex(int(time.time()))[-8:]
    app_sha = file_sha1(__file__)
    app_sha_short = app_sha[:8] if app_sha else "unknown"
    run_id = f"run_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    global RUNTIME_RUN_ID
    RUNTIME_RUN_ID = run_id
    
    # Initialize live_armed variable for nonlocal use in async functions
    live_armed = False

    cfg_path = resolve_config_path()
    cfg = load_cfg(cfg_path)
    cfg_fp = config_fingerprint(cfg_path, cfg)
    cfg_sha_short = cfg_fp["sha1"][:8] if cfg_fp["sha1"] else "unknown"
    # Single instance lock (configurable)
    single_cfg = cfg.get("single_instance", {}) or {}
    lock_enabled = bool(single_cfg.get("enabled", True))
    lock_path = single_cfg.get("lock_path", "./run/mse.lock")
    stale_kill = bool(single_cfg.get("stale_kill", False))
    stale_timeout_sec = float(single_cfg.get("stale_timeout_sec", 60))
    if lock_enabled:
        os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
        if os.path.exists(lock_path):
            try:
                data = json.load(open(lock_path, "r", encoding="utf-8")) or {}
                other_pid = int(data.get("pid", 0))
                other_build = data.get("build_id", "")
                lock_ts = data.get("ts")
            except Exception:
                other_pid = 0
                other_build = ""
                lock_ts = None
            running = False
            if other_pid and other_pid != os.getpid():
                try:
                    import psutil
                    running = psutil.pid_exists(other_pid)
                except Exception:
                    try:
                        os.kill(other_pid, 0)
                        running = True
                    except Exception:
                        running = False
            stale = False
            if lock_ts:
                try:
                    lt = datetime.fromisoformat(lock_ts.replace("Z", "+00:00")).timestamp()
                    stale = stale_timeout_sec > 0 and (time.time() - lt) > stale_timeout_sec
                except Exception:
                    stale = False
            if running and not stale:
                print(f"ALREADY_RUNNING pid={other_pid}, build={other_build}, lock={lock_path}")
                return
            if running and stale and stale_kill:
                try:
                    os.kill(other_pid, 9)
                except Exception:
                    pass
        _atomic_write_json(
            lock_path,
            {
                "pid": os.getpid(),
                "build_id": build_id,
                "app_sha1": app_sha,
                "cfg_sha1": cfg_fp["sha1"],
                "ts": utc_iso(),
                "host": socket.gethostname(),
                "user": os.environ.get("USERNAME", ""),
            },
        )

    mode = str((cfg.get("mode") or "OBSERVE")).upper()
    if mode not in ("OBSERVE", "SHADOW", "PAPER", "LIVE", "LIVE_AUTO"):
        mode = "OBSERVE"
    global RUNTIME_MODE
    RUNTIME_MODE = mode

    trade_modes = cfg.get("trade_modes", {}) or {}
    default_trade_mode = str(cfg.get("trade_mode_active", "NORMAL")).upper()

    r_cfg = cfg.get("risk", {}) or {}

    # Proof mode (24h dry-run self-report)
    proof_cfg = cfg.get("proof_mode", {}) or {}
    proof_enabled = bool(proof_cfg.get("enabled", False))
    proof_dry_required = bool(proof_cfg.get("dry_run_required", True))
    proof_duration_hours = float(proof_cfg.get("duration_hours", 24))
    proof_report_chat_id = proof_cfg.get("report_chat_id")
    proof_heartbeat_minutes = int(proof_cfg.get("heartbeat_minutes", 5))
    proof_summary_minutes = int(proof_cfg.get("summary_minutes", 60))
    proof_heartbeat_to_tg = bool(proof_cfg.get("heartbeat_to_tg", True))
    proof_heartbeat_to_csv = bool(proof_cfg.get("heartbeat_to_csv", True))
    proof_heartbeat_tg_every_n = int(proof_cfg.get("heartbeat_tg_every_n", 3))

    runner_cfg = cfg.get("runner", {}) or {}
    runner_enabled = bool(runner_cfg.get("enabled", False))
    events_cfg = cfg.get("events", {}) or {}
    unified_events_enabled = bool(events_cfg.get("unified_enabled", False))
    if unified_events_enabled:
        unified_events_path = os.path.join("logs", "live", run_id, "events_unified.csv")
    else:
        unified_events_path = ""
    # propagate unified events config to global emitter
    globals()["unified_events_enabled"] = unified_events_enabled
    globals()["unified_events_path"] = unified_events_path
    globals()["unified_events_keys"] = set()

    if proof_enabled:
        live_dry_run = True if live_dry_run_cfg is None else bool(live_dry_run_cfg)
    else:
        live_dry_run = bool(live_dry_run_cfg)
    if proof_enabled and proof_dry_required and not live_dry_run:
        raise RuntimeError("proof_mode requires execution.live_dry_run=true")

    print(
        "CONFIG_LOADED",
        f"path={cfg_fp['path']}",
        f"mtime={datetime.fromtimestamp(cfg_fp['mtime'], tz=timezone.utc).isoformat() if cfg_fp['mtime'] else 'unknown'}",
        f"sha1={cfg_fp['sha1']}",
        f"mode={mode}",
        f"armed_cfg={live_armed}",
        f"live_auto_enabled={live_auto_enabled}",
        f"live_dry_run={live_dry_run}",
        f"price_source={price_source}",
        f"runner_enabled={runner_enabled}",
        f"events_unified_enabled={unified_events_enabled}",
        f"symbols={cfg_fp['symbols']}",
        f"app_sha1={app_sha}",
        f"build_id={build_id}",
        f"run_id={run_id}",
    )
    print(
        "CONFIG_SUMMARY",
        f"mode={mode}",
        f"armed={live_armed}",
        f"live_auto_enabled={live_auto_enabled}",
        f"live_dry_run={live_dry_run}",
        f"price_source={price_source}",
        f"runner_enabled={runner_enabled}",
        f"events_unified_enabled={unified_events_enabled}",
        f"symbols={cfg_fp['symbols']}",
        f"app_sha1={app_sha}",
        f"build_id={build_id}",
        f"run_id={run_id}",
    )
    print(f"RUNNER_ENABLED={runner_enabled} runner_version=skeleton_v1")

    # Telegram
    tg_cfg = cfg.get("telegram", {}) or {}
    token = str(tg_cfg.get("token", ""))
    chat_id = int(tg_cfg.get("chat_id", 0) or 0)
    push_mode = str(tg_cfg.get("push_mode", "none")).strip().lower()  # none|ready|all
    bot = Bot(token=token)
    dp = Dispatcher()
    await bot.set_my_commands([
        BotCommand(command="state", description="State"),
        BotCommand(command="debug", description="Debug (not for trading)"),
        BotCommand(command="levels", description="Levels (only if TRADE_OK)"),
        BotCommand(command="config", description="Show config summary"),
        BotCommand(command="proof", description="Proof mode status"),
        BotCommand(command="plan_open", description="Confirm OPEN (manual/paper)"),
        BotCommand(command="close_trade", description="Close trade state"),
        BotCommand(command="pause", description="Pause system"),
        BotCommand(command="resume", description="Resume system"),
        BotCommand(command="help", description="Help"),
        BotCommand(command="id", description="Chat id"),
    ])

    # Exchange
    try:
        ex_cfg = get_exchange_cfg(cfg)
        ex = make_exchange(
            ex_cfg.get("name"),
            bool(ex_cfg.get("use_keys", False)),
            ex_cfg.get("api_key", ""),
            ex_cfg.get("api_secret", ""),
        )
    except Exception as e:
        err_msg = f"EXCHANGE INIT FAILED: {type(e).__name__}: {e}"
        print(err_msg)
        if chat_id != 0:
            try:
                await send_text(bot, chat_id, err_msg)
            except Exception:
                pass
        return

    # Market
    m = cfg["market"]
    symbols = list(m["symbols"])
    htf = m["htf"]
    mtf = m["mtf"]
    ltf = m["ltf"]
    limit = int(m.get("ohlcv_limit", 300))

    fut_cfg = cfg.get("futures", {}) or {}
    margin_mode = fut_cfg.get("margin_mode", "isolated")
    leverage_default = int(fut_cfg.get("leverage", 0) or 0)
    hedge_mode = bool(fut_cfg.get("hedge_mode", False))

    live_auto_banner = (
        "LIVE_AUTO_ENABLED"
        if (mode == "LIVE_AUTO" and live_auto_enabled and live_armed)
        else "LIVE_AUTO_DISABLED"
    )
    if mode == "LIVE_AUTO":
        reason = []
        if not live_auto_enabled:
            reason.append("live_auto_enabled=False")
        if not live_armed:
            reason.append("live_armed=False")
        if reason:
            print(f"{live_auto_banner} {';'.join(reason)}")
        else:
            print(live_auto_banner)

    # Engine
    eng = cfg["engine"]
    poll_s = int(eng["poll_seconds"])
    IMPORTANT_CONF = 55

    allow_states_gate = eng.get(
        "allow_states_gate",
        ["TREND_UP", "TREND_DOWN", "PULLBACK_UP", "PULLBACK_DOWN"],
    )
    try:
        allow_states_gate = [str(x) for x in allow_states_gate]
    except Exception:
        allow_states_gate = ["TREND_UP", "TREND_DOWN", "PULLBACK_UP", "PULLBACK_DOWN"]

    # Watch config (define before ui_state defaults)
    wcfg = cfg.get("watch", {}) or {}
    watch_enabled = bool(wcfg.get("enabled", False))
    watch_global_default = bool(wcfg.get("global", False))
    watch_default_symbols = wcfg.get("default_symbols", []) or []
    if proof_enabled:
        watch_enabled = True
    watch_min_interval = float(wcfg.get("min_interval_sec", 90))
    watch_type_interval = float(wcfg.get("per_type_interval_sec", 90))
    watch_conf_buckets = wcfg.get("conf_buckets", [0, 35, 55, 70, 100])
    notify_on_cfg = wcfg.get("notify_on", {}) or {}
    notify_control = bool(notify_on_cfg.get("control", True))
    notify_primary = bool(notify_on_cfg.get("primary", True))
    notify_market_state = bool(notify_on_cfg.get("market_state", True))
    notify_ltf_ready = bool(notify_on_cfg.get("ltf_ready", True))
    notify_conf_bucket = bool(notify_on_cfg.get("conf_bucket", True))
    watch_events_path = "logs/watch_events.csv"

    ui_state_path = "logs/ui_state.json"
    ui_actions_path = "logs/ui_actions.csv"
    ui_state = load_ui_state(ui_state_path, symbols, live_armed)
    # runtime flags (single source for heartbeat/ui)
    runtime_armed = bool(ui_state.get("live_armed", live_armed))
    runtime_live_auto = bool(live_auto_enabled)
    runtime_dry_run = bool(live_dry_run)
    RUNTIME_DRY_RUN = runtime_dry_run
    if live_armed and not runtime_armed:
        runtime_armed = True
        ui_state["live_armed"] = True
    if proof_enabled and proof_auto_resume_on_start and ui_state.get("global_pause"):
        ui_state["global_pause"] = False
        ui_state["global_kill"] = False
        ui_state["audit_reason"] = None
        ui_state["audit_pause_until"] = None
    if not ui_state.get("trade_mode_active"):
        ui_state["trade_mode_active"] = default_trade_mode
    trade_mode_active = str(ui_state.get("trade_mode_active", default_trade_mode)).upper()
    if trade_mode_active not in trade_modes:
        trade_mode_active = "NORMAL"
        ui_state["trade_mode_active"] = trade_mode_active
    if "pending_plans" not in ui_state or not isinstance(ui_state.get("pending_plans"), dict):
        ui_state["pending_plans"] = {}
    if "recent_action_ids" not in ui_state or not isinstance(ui_state.get("recent_action_ids"), dict):
        ui_state["recent_action_ids"] = {}
    if "watch_global" not in ui_state:
        ui_state["watch_global"] = bool(watch_global_default)
    if "watch_symbols" not in ui_state or not isinstance(ui_state.get("watch_symbols"), dict):
        ui_state["watch_symbols"] = {s: (s in watch_default_symbols) for s in symbols}
    if "watch_last_sent" not in ui_state or not isinstance(ui_state.get("watch_last_sent"), dict):
        ui_state["watch_last_sent"] = {}
    if "live_plans" not in ui_state or not isinstance(ui_state.get("live_plans"), dict):
        ui_state["live_plans"] = {}
    save_ui_state(ui_state_path, ui_state)
    save_ui_state(ui_state_path, ui_state)
    alert_dedupe: dict[str, float] = {}
    cfg_mtime_iso = datetime.fromtimestamp(cfg_fp["mtime"], tz=timezone.utc).isoformat() if cfg_fp["mtime"] else "unknown"
    errors_last_hour: list[float] = []
    proof_counters: dict[str, int] = {}
    block_reason_counts: dict[str, int] = {}
    last_blocker_key: dict[str, str] = {}
    last_tick_ts: float = 0.0
    dry_order_seq = 0
    proof_start_ts = time.time()
    proof_completed = False
    heartbeat_counter = 0

    def config_summary_text() -> str:
        warn = ""
        if runtime_armed != live_armed:
            warn = "\nWARN: runtime_armed != armed_cfg"
        return (
            f"CONFIG sha1={cfg_sha_short} app_sha1={app_sha_short} build={build_id}\n"
            f"path={cfg_fp['path']} mtime={cfg_mtime_iso}\n"
            f"mode={mode} armed_cfg={live_armed} armed_rt={runtime_armed} "
            f"live_auto_enabled={runtime_live_auto} dry_run={runtime_dry_run} price_source={price_source}\n"
            f"runner_enabled={runner_enabled} events_unified_enabled={unified_events_enabled}\n"
            f"symbols={', '.join(cfg_fp['symbols']) if cfg_fp['symbols'] else 'none'}"
            f"{warn}"
        )

    # Derivatives
    dcfg = cfg.get("derivatives", {}) or {}
    deriv_enabled = bool(dcfg.get("enabled", False))
    cache_ttl_sec = int(dcfg.get("cache_ttl_sec", 60))
    oi_tf = str(dcfg.get("oi_tf", "5m"))
    oi_limit = int(dcfg.get("oi_limit", 200))
    funding_limit = int(dcfg.get("funding_limit", 200))
    z_window = int(dcfg.get("z_window", 120))

    # Derivatives cache
    deriv_cache: dict[str, tuple[object, float]] = {}  # key -> (deriv, timestamp)

    # Policy
    policy_cfg = cfg.get("policy", {}) or {}
    policy_enabled = bool(policy_cfg.get("enabled", False))
    policy_path = str(policy_cfg.get("path", "logs/policy/latest/policy.yaml"))
    policy_data = None
    if policy_enabled:
        try:
            policy_data = yaml.safe_load(open(policy_path, "r", encoding="utf-8"))
        except Exception:
            policy_data = None

    # Logs
    dbg = cfg.get("debug", {}) or {}
    decision_log_path = str(dbg.get("decision_log_path", "logs/decision_log.csv"))
    outcome_log_path = str(dbg.get("outcome_log_path", "logs/outcome_log.csv"))
    scenario_log_path = str(dbg.get("scenario_log_path", "logs/scenario_log.csv"))
    execution_log_path = str(dbg.get("execution_log_path", "logs/execution_log.csv"))
    runner_proof_path = "logs/runner_proof.json"
    watch_events_path = "logs/watch_events.csv"
    ensure_parent_dir(decision_log_path)
    ensure_parent_dir(outcome_log_path)
    ensure_parent_dir(scenario_log_path)
    ensure_parent_dir(ui_state_path)
    ensure_parent_dir(ui_actions_path)
    ensure_parent_dir(execution_log_path)
    ensure_parent_dir(runner_proof_path)
    if unified_events_path:
        ensure_parent_dir(unified_events_path)
    # Proof mode files
    proof_run_id = None
    proof_dir = None
    proof_heartbeat_path = None
    proof_events_path = None
    proof_errors_path = None
    if proof_enabled:
        proof_run_id = f"proof_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        proof_dir = os.path.join("logs", "proof", proof_run_id)
        proof_heartbeat_path = os.path.join(proof_dir, "proof_heartbeat.csv")
        proof_events_path = os.path.join(proof_dir, "proof_events.csv")
        proof_errors_path = os.path.join(proof_dir, "proof_errors.csv")
        ensure_parent_dir(proof_heartbeat_path)
        ensure_parent_dir(proof_events_path)
        ensure_parent_dir(proof_errors_path)
        print(f"PROOF_MODE_ENABLED run_id={proof_run_id} dry_run={live_dry_run} duration_h={proof_duration_hours}")

    scenario_header = [
        "ts_utc",
        "symbol",
        "scenario_state",
        "scenario_side",
        "scenario_phase",
        "edge_state",
        "capital_regime",
        "leverage",
        "risk_pct",
        "position_usd",
        "exec_action",
        "reasons_short",
        "blockers_short",
    ]

    # Decision Log (unified schema v1)
    decision_header = [
        "ts_utc",
        "decision_id",
        "symbol",
        "htf",
        "mtf",
        "ltf",
        "trade_mode_active",
        "state",
        "side",
        "confidence",  # kept for backward compat
        "entry_price",
        "sl_price",
        "tp1_price",
        "tp2_price",
        "rr",
        "risk_pct",
        "position_size",
        # unified extras
        "run_id",
        "regime_v2",
        "decision_action",
        "plan_hash",
        "policy_id",
        "confidence_base",
        "confidence_final",
    ]

    # Outcome tracker
    ocfg_raw = cfg.get("outcome_tracker", {}) or {}
    outcome_cfg = OutcomeConfig(**ocfg_raw)
    outcome_tracker = OutcomeTracker(
        config=outcome_cfg,
        decision_log_path=decision_log_path,
        outcome_log_path=outcome_log_path,
        exchange=ex,
        ltf=ltf,
    )
    outcome_poll_s = int(ocfg_raw.get("poll_seconds", 60))

    Runner = None
    runner_instance = None
    if runner_enabled:
        from core.runner import Runner as _Runner
        Runner = _Runner
        runner_instance = Runner(
            scenario_engine=None,
            edge_engine=None,
            capital_engine=None,
            execution_engine=None,
            risk_engine=None,
            exposure_controller=None,
            time_rules=None,
            cfg=cfg,
        )

    # Accounting
    ledger = Ledger()
    equity_curve = EquityCurve(ledger=ledger)

    eq_cfg = cfg.get("equity", {}) or {}
    equity_manager = EquityManager(
        snapshot_path=Path(eq_cfg.get("snapshot_path", "runtime/account_snapshot.json")),
        equity_curve_path=Path(eq_cfg.get("equity_curve_path", "logs/equity_curve.csv")),
        refresh_sec=int(eq_cfg.get("refresh_sec", 60)),
        max_staleness_sec=int(eq_cfg.get("max_staleness_sec", 120)),
        max_upside_buffer_usdt=float(eq_cfg.get("max_upside_buffer_usdt", 0)),
        require_snapshot_for_live_lite=bool(eq_cfg.get("require_snapshot_for_live_lite", True)),
    )

    # Risk engine
    rcfg = cfg.get("risk", {}) or {}
    risk_engine = RiskEngine(
        state_path=str(rcfg.get("state_path", "logs/risk_state.json")),
        max_consecutive_sl=int(rcfg.get("max_consecutive_sl", 2)),
        daily_dd_limit_pct=float(rcfg.get("max_daily_dd_pct", rcfg.get("daily_dd_limit_pct", 2.5))),
        cooldown_minutes_after_loss=int(rcfg.get("cooldown_minutes", rcfg.get("cooldown_minutes_after_loss", 30))),
        manual_pause_default=bool(rcfg.get("paused", False)),
        base_risk_pct=float(rcfg.get("base_risk_pct", rcfg.get("risk_pct", rcfg.get("max_risk_per_trade_pct", 0.5)))),
        dd_risk_map=rcfg.get("dd_risk_map") or [],
        equity_curve=equity_curve,
    )
    edge_decay = EdgeDecay(state_path="logs/edge_decay_state.json")
    edge_decay.load()
    edge_decay_last_snapshot: dict[str, Any] = {}

    def current_trade_mode() -> str:
        return str(ui_state.get("trade_mode_active", trade_mode_active)).upper()

    def current_mode_cfg() -> dict:
        return _mode_cfg(trade_modes, current_trade_mode())

    def apply_mode_to_risk_engine(mode_name: str):
        cfg_mode = _mode_cfg(trade_modes, mode_name)
        mcsl = cfg_mode.get("max_consecutive_sl")
        if mcsl is not None:
            try:
                risk_engine.max_consecutive_sl = int(mcsl)
            except Exception:
                pass

    def set_global_pause_flag(paused: bool, actor: str = "user", reason: str = ""):
        ui_state["global_pause"] = bool(paused)
        save_ui_state(ui_state_path, ui_state)
        log_ui(ui_actions_path, "GLOBAL_PAUSE" if paused else "GLOBAL_RESUME", None, True, reason, user_id=0 if actor == "system" else 1)

    def set_runtime_armed(val: bool):
        nonlocal runtime_armed
        runtime_armed = bool(val)
        ui_state["live_armed"] = runtime_armed
        save_ui_state(ui_state_path, ui_state)

    def set_trade_mode(mode_name: str, actor: str = "user", reason: str = "") -> tuple[bool, str]:
        m = str(mode_name or "").upper()
        if m not in trade_modes:
            return False, "Unknown mode"
        ui_state["trade_mode_active"] = m
        if m == "AGGRO":
            ui_state["aggro_trades_total"] = 0
            ui_state["aggro_sl_streak"] = 0
            ui_state["aggro_equity"] = ui_state.get("aggro_equity", 0.0)
            ui_state["aggro_peak_equity"] = ui_state.get("aggro_equity", 0.0)
        apply_mode_to_risk_engine(m)
        save_ui_state(ui_state_path, ui_state)
        log_ui(ui_actions_path, "MODE_SET", None, True, f"{m} {reason}", user_id=0 if actor == "system" else 1)
        return True, m

    apply_mode_to_risk_engine(current_trade_mode())
    def persist_ui_state():
        save_ui_state(ui_state_path, ui_state)

    def _pending_store() -> dict:
        if "pending_plans" not in ui_state or not isinstance(ui_state.get("pending_plans"), dict):
            ui_state["pending_plans"] = {}
        return ui_state["pending_plans"]

    def _live_plan_store() -> dict:
        if "live_plans" not in ui_state or not isinstance(ui_state.get("live_plans"), dict):
            ui_state["live_plans"] = {}
        return ui_state["live_plans"]

    def pending_plan_for(symbol: str, decision_id: str | None = None) -> dict | None:
        store = _pending_store()
        sym_plans = store.get(symbol, {})
        if decision_id:
            return sym_plans.get(decision_id)
        # return first PENDING if any
        for pid, pdata in sym_plans.items():
            if pdata.get("status") == "PENDING":
                return pdata
        return None

    def _active_pending_id(symbol: str) -> str | None:
        store = _pending_store()
        for pid, pdata in store.get(symbol, {}).items():
            if pdata.get("status") == "PENDING":
                return pid
        return None

    def set_pending_plan(symbol: str, plan: dict, ready_signature: str = ""):
        if not plan:
            return
        store = _pending_store()
        if symbol not in store:
            store[symbol] = {}
        active = _active_pending_id(symbol)
        did = str(plan.get("decision_id", ""))
        if active and active != did:
            prev = store[symbol].get(active)
            if prev:
                prev["status"] = "REPLACED"
                append_execution_log(
                    execution_log_path,
                    {
                        "ts_utc": utc_iso(),
                        "symbol": symbol,
                        "action_id": "",
                        "decision_id": prev.get("decision_id", ""),
                        "command": "PLAN_REPLACED",
                        "executed_action": "PLAN_REPLACED",
                        "trade_mode_active": current_trade_mode(),
                        "ok": "1",
                        "reason": "new_plan",
                        "user_id": 0,
                        "fsm_state_before": "",
                        "fsm_state_after": "",
                        "trade_state_before": "",
                        "trade_state_after": "",
                        "pending_before_status": "PENDING",
                        "pending_after_status": "REPLACED",
                    },
                )
        expires = datetime.now(timezone.utc).timestamp() + float(confirm_timeout_sec or 0)
        store[symbol][did] = {
            "decision_id": did,
            "plan": plan,
            "created_ts": utc_iso(),
            "expires_ts": expires,
            "status": "PENDING",
            "ready_signature": ready_signature,
        }
        persist_ui_state()

    def update_pending_status(symbol: str, decision_id: str, status: str, reason: str = ""):
        store = _pending_store()
        pdata = store.get(symbol, {}).get(decision_id)
        if not pdata:
            return
        before = pdata.get("status", "")
        pdata["status"] = status
        persist_ui_state()
        append_execution_log(
            execution_log_path,
            {
                "ts_utc": utc_iso(),
                "symbol": symbol,
                "action_id": "",
                "decision_id": pdata.get("decision_id", ""),
                "command": status,
                "executed_action": status,
                "trade_mode_active": current_trade_mode(),
                "ok": "1",
                "reason": reason,
                "user_id": 0,
                "fsm_state_before": "",
                "fsm_state_after": "",
                "trade_state_before": "",
                "trade_state_after": "",
                "pending_before_status": before,
                "pending_after_status": status,
            },
        )

    def live_plan_for(symbol: str) -> dict | None:
        store = _live_plan_store()
        lp = store.get(symbol)
        if not lp:
            return None
        return lp

    def set_live_plan(symbol: str, plan: dict):
        store = _live_plan_store()
        store[symbol] = plan
        persist_ui_state()

    def clear_live_plan(symbol: str, log_reason: str = "", log_action: bool = True, executed_action: str = "CLEAR_LIVE_PLAN"):
        store = _live_plan_store()
        lp = store.get(symbol)
        if not lp:
            return
        did = lp.get("decision_id", "")
        del store[symbol]
        persist_ui_state()
        if log_action:
            append_execution_log(
                execution_log_path,
                {
                    "ts_utc": utc_iso(),
                    "symbol": symbol,
                    "action_id": "",
                    "decision_id": did,
                    "command": executed_action,
                    "executed_action": executed_action,
                    "trade_mode_active": current_trade_mode(),
                    "ok": "1",
                    "reason": log_reason or "clear",
                    "user_id": 0,
                    "fsm_state_before": "",
                    "fsm_state_after": "",
                    "trade_state_before": "",
                    "trade_state_after": "",
                    "pending_before_status": "",
                    "pending_after_status": "",
                },
            )

    def live_plan_active(symbol: str) -> bool:
        lp = live_plan_for(symbol)
        if not lp:
            return False
        try:
            exp_ts = float(lp.get("expires_ts", 0))
        except Exception:
            exp_ts = 0
        if exp_ts and time.time() > exp_ts:
            clear_live_plan(symbol, log_reason="ttl_expired", executed_action="EXPIRE_LIVE_PLAN")
            return False
        return True

    def expire_live_plan(symbol: str, reason: str = "ttl_expired"):
        lp = live_plan_for(symbol)
        if not lp:
            return
        did = lp.get("decision_id", "")
        clear_live_plan(symbol, log_reason=reason, executed_action="EXPIRE_LIVE_PLAN", log_action=False)
        append_execution_log(
            execution_log_path,
            {
                "ts_utc": utc_iso(),
                "symbol": symbol,
                "action_id": "",
                "decision_id": did,
                "command": "EXPIRE_LIVE_PLAN",
                "executed_action": "EXPIRE_LIVE_PLAN",
                "trade_mode_active": current_trade_mode(),
                "ok": "1",
                "reason": reason,
                "user_id": 0,
                "fsm_state_before": "",
                "fsm_state_after": "",
                "trade_state_before": "",
                "trade_state_after": "",
                "pending_before_status": "",
                "pending_after_status": "",
            },
        )

    def clear_pending_plan(symbol: str, decision_id: str | None = None):
        store = _pending_store()
        if symbol in store:
            if decision_id:
                store[symbol].pop(decision_id, None)
            else:
                store.pop(symbol, None)
        persist_ui_state()

    def expire_pending_plans():
        now_ts = datetime.now(timezone.utc).timestamp()
        store = _pending_store()
        changed = False
        for sym, plans in list(store.items()):
            for did, pdata in list(plans.items()):
                status = pdata.get("status", "PENDING")
                if status != "PENDING":
                    continue
                exp = pdata.get("expires_ts") or 0
                if exp and now_ts > float(exp):
                    update_pending_status(sym, did, "STALE", "timeout")
                    store[sym].pop(did, None)
                    changed = True
        if changed:
            persist_ui_state()

    auto_off_controller = AutoOffController(
        ui_state=ui_state,
        save_ui_state_fn=persist_ui_state,
        get_mode_fn=current_trade_mode,
        get_mode_cfg_fn=lambda m=None: _mode_cfg(trade_modes, current_trade_mode() if m is None else m),
        set_mode_fn=lambda m, actor="system", reason="": set_trade_mode(m, actor=actor, reason=reason),
        set_global_pause_fn=lambda flag, actor="system", reason="": set_global_pause_flag(flag, actor=actor, reason=reason),
        emit_event_fn=lambda name, text="": asyncio.create_task(emit_event(name, text=text)),
        log_ui_action_fn=lambda action, symbol, ok, reason, user_id=0: log_ui(ui_actions_path, action, symbol, ok, reason, user_id=user_id),
    )
    outcome_tracker = OutcomeTrackerWithSinks(outcome_tracker, [auto_off_controller])

    # Time rules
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
    if trade.sent_orders is None:
        trade.sent_orders = {}

    # Exchange adapter (LIVE/LIVE_AUTO)
    adapter = None
    if mode in ("LIVE", "LIVE_AUTO"):
        try:
            adapter = BinanceCcxtAdapter(ex_cfg, fut_cfg)
            for s in symbols:
                await adapter.set_margin_mode(s, margin_mode)
                if leverage_default:
                    await adapter.set_leverage(s, leverage_default)
        except Exception as e:
            ui_state["global_pause"] = True
            persist_ui_state()
            err_msg = f"EXCHANGE INIT FAILED: {type(e).__name__}: {e}"
            if chat_id != 0:
                try:
                    await send_text(bot, chat_id, err_msg)
                except Exception:
                    pass
            adapter = None
    # FSM per-symbol
    fsm_by_symbol: dict[str, FSM] = {s: FSM(ProjectState.IDLE) for s in symbols}

    def manual_close_trade(reason: str = "MANUAL_CLOSE"):
        if not trade.has_open():
            return "No open trade"
        status = reason or "MANUAL_CLOSE"
        exit_price = trade.entry_price or 0.0
        append_csv_row(
            outcome_log_path,
            [
                "ts_eval_utc",
                "decision_id",
                "symbol",
                "ltf",
                "side",
                "entry_ts_utc",
                "entry_price",
                "sl_price",
                "tp1_price",
                "tp2_price",
                "status",
                "exit_ts_utc",
                "exit_price",
                "bars_held",
                "mfe_pct",
                "mae_pct",
                "r_multiple",
                "exit_reason",
                "pnl_usd",
                "equity_usd",
            ],
            [
                utc_iso(),
                trade.decision_id,
                trade.symbol,
                ltf,
                trade.side,
                trade.opened_at_utc,
                f"{trade.entry_price:.8f}",
                f"{trade.sl:.8f}",
                f"{trade.tp1:.8f}",
                f"{trade.tp2:.8f}",
                status,
                utc_iso(),
                f"{exit_price:.8f}",
                "",
                "",
                "",
                status,
                "",
                "",
            ],
        )
        trade.manual_close()
        trade.reset()
        save_trade_state(trade_state_path, trade)
        exposure.clear()
        for s in symbols:
            fsm_by_symbol[s].set_idle()
        return "Trade manually closed"

    def append_audit_r(r_val: float):
        if not audit_enabled:
            return
        try:
            window = ui_state.get("audit_r_window") or []
            window.append(float(r_val))
            if len(window) > audit_window_trades:
                window = window[-audit_window_trades:]
            ui_state["audit_r_window"] = window
            persist_ui_state()
        except Exception:
            pass

    async def maybe_run_self_audit():
        if not audit_enabled:
            return
        window = ui_state.get("audit_r_window") or []
        if len(window) < audit_min_trades_before:
            return
        last_window = window[-audit_window_trades:]
        if not last_window:
            return
        expectancy = sum(last_window) / len(last_window)
        if expectancy < 0:
            ui_state["global_pause"] = True
            pause_ts = time.time() + audit_pause_hours * 3600
            ui_state["audit_pause_until"] = pause_ts
            ui_state["audit_reason"] = "expectancy_decay"
            persist_ui_state()
            log_exec_simple("", "AUTO_PAUSE_EXPECTANCY_DECAY", reason=f"exp={expectancy:.4f};n={len(last_window)}")
            await emit_alert("AUTO_PAUSE_EXPECTANCY_DECAY", f"AUTO_PAUSE_EXPECTANCY_DECAY exp={expectancy:.4f}")

    async def recover_live_state():
        if adapter is None:
            return
        try:
            for s in symbols:
                pos = await call_exchange(s, "fetch_position", adapter.fetch_position, s)
                size = float(pos.get("contracts") or 0) if pos else 0.0
                if size != 0:
                    if not trade.has_open():
                        trade.symbol = s
                        trade.side = (pos.get("side") or "").upper() or ("LONG" if size > 0 else "SHORT")
                        trade.entry_price = float(pos.get("entry_price") or 0.0)
                        trade.decision_id = trade.decision_id or f"rehydrate|{s}|{int(time.time())}"
                        trade.open()
                        save_trade_state(trade_state_path, trade)
                        exposure.set_open(trade.symbol, trade.side)
                        fsm_by_symbol[s].state = ProjectState.IN_TRADE
                        append_execution_log(
                            execution_log_path,
                            {
                                "ts_utc": utc_iso(),
                                "symbol": s,
                                "action_id": "",
                                "decision_id": trade.decision_id,
                                "command": "REHYDRATE_FROM_EXCHANGE",
                                "executed_action": "REHYDRATE_FROM_EXCHANGE",
                                "trade_mode_active": current_trade_mode(),
                                "ok": "1",
                                "reason": "rehydrate_position",
                                "user_id": 0,
                                "fsm_state_before": "",
                                "fsm_state_after": ProjectState.IN_TRADE.value,
                                "trade_state_before": "",
                                "trade_state_after": getattr(trade, "state", ""),
                                "pending_before_status": "",
                                "pending_after_status": "",
                            },
                        )
                else:
                    if trade.has_open() and trade.symbol == s:
                        trade.close()
                        trade.reset()
                        save_trade_state(trade_state_path, trade)
                        exposure.clear()
                        fsm_by_symbol[s].set_idle()
                        append_execution_log(
                            execution_log_path,
                            {
                                "ts_utc": utc_iso(),
                                "symbol": s,
                                "action_id": "",
                                "decision_id": trade.decision_id,
                                "command": "ANOMALY_LOCAL_OPEN_NO_POS",
                                "executed_action": "ANOMALY_LOCAL_OPEN_NO_POS",
                                "trade_mode_active": current_trade_mode(),
                                "ok": "1",
                                "reason": "local_open_but_no_exchange_pos",
                                "user_id": 0,
                                "fsm_state_before": "",
                                "fsm_state_after": ProjectState.IDLE.value,
                                "trade_state_before": "",
                                "trade_state_after": "",
                                "pending_before_status": "",
                                "pending_after_status": "",
                            },
                        )
                # reconcile open orders
                try:
                    open_orders = await call_exchange(s, "fetch_open_orders", adapter.fetch_open_orders, s)
                except Exception:
                    open_orders = []
                sent_ids = set()
                for v in (trade.sent_orders or {}).values():
                    if v.get("order_id"):
                        sent_ids.add(v["order_id"])
                for o in open_orders:
                    oid = o.get("id")
                    if oid and oid not in sent_ids:
                        if cancel_foreign_orders:
                            try:
                                await call_exchange(s, "cancel_order", adapter.cancel_order, oid, s)
                                reason = "cancel_foreign_order"
                            except Exception:
                                reason = "foreign_not_cancelled"
                            append_execution_log(
                                execution_log_path,
                                {
                                    "ts_utc": utc_iso(),
                                    "symbol": s,
                                    "action_id": "",
                                    "decision_id": "",
                                    "command": "CANCEL_FOREIGN_ORDER",
                                    "executed_action": "CANCEL_FOREIGN_ORDER",
                                    "trade_mode_active": current_trade_mode(),
                                    "ok": "1",
                                    "reason": reason,
                                    "user_id": 0,
                                    "fsm_state_before": "",
                                    "fsm_state_after": "",
                                    "trade_state_before": "",
                                    "trade_state_after": "",
                                    "pending_before_status": "",
                                    "pending_after_status": "",
                                },
                            )
                        else:
                            append_execution_log(
                                execution_log_path,
                                {
                                    "ts_utc": utc_iso(),
                                    "symbol": s,
                                    "action_id": "",
                                    "decision_id": "",
                                    "command": "FOREIGN_ORDER",
                                    "executed_action": "FOREIGN_ORDER",
                                    "trade_mode_active": current_trade_mode(),
                                    "ok": "1",
                                    "reason": f"foreign {oid}",
                                    "user_id": 0,
                                    "fsm_state_before": "",
                                    "fsm_state_after": "",
                                    "trade_state_before": "",
                                    "trade_state_after": "",
                                    "pending_before_status": "",
                                    "pending_after_status": "",
                                },
                            )
        except Exception:
            pass
    def symbol_ui_flags(sym: str) -> dict:
        return ui_state.get("symbols", {}).get(sym, {"paused": False, "killed": False})

    def set_symbol_ui(sym: str, paused: bool | None = None, killed: bool | None = None):
        if "symbols" not in ui_state:
            ui_state["symbols"] = {}
        cur = ui_state["symbols"].get(sym, {"paused": False, "killed": False})
        if paused is not None:
            cur["paused"] = bool(paused)
        if killed is not None:
            cur["killed"] = bool(killed)
        ui_state["symbols"][sym] = cur

    async def emit_alert(key: str, text: str, min_interval: float = 90.0):
        now = time.time()
        if now - alert_dedupe.get(key, 0) < min_interval:
            return
        alert_dedupe[key] = now
        if chat_id != 0:
            await send_text(bot, chat_id, text)

    def log_exec_simple(symbol: str, command: str, reason: str = "", ok: bool = True):
        append_execution_log(
            execution_log_path,
            {
                "ts_utc": utc_iso(),
                "symbol": symbol,
                "action_id": "",
                "decision_id": "",
                "command": command,
                "executed_action": command,
                "trade_mode_active": current_trade_mode(),
                "ok": "1" if ok else "0",
                "reason": reason,
                "user_id": 0,
                "fsm_state_before": "",
                "fsm_state_after": "",
                "trade_state_before": "",
                "trade_state_after": "",
                "pending_before_status": "",
                "pending_after_status": "",
                "run_id": RUNTIME_RUN_ID,
                "mode": RUNTIME_MODE,
                "dry_run": RUNTIME_DRY_RUN,
            },
        )

    def mark_executed_open(symbol: str, decision_id: str, action_id: str = "", ts_utc: str | None = None):
        nonlocal runner_open_executed_count, runner_dedupe_violations, runner_idempotent_noop_count
        if has_executed_open(symbol, decision_id):
            runner_dedupe_violations += 1
            runner_idempotent_noop_count += 1
            return
        if symbol not in executed_open_by_symbol:
            executed_open_by_symbol[symbol] = {}
        executed_open_by_symbol[symbol] = {
            "decision_id": decision_id or "",
            "action_id": action_id or "",
            "ts_utc": ts_utc or utc_iso(),
        }
        runner_open_executed_count += 1

    def has_executed_open(symbol: str, decision_id: str) -> bool:
        info = executed_open_by_symbol.get(symbol) or {}
        return bool(info.get("decision_id") and info.get("decision_id") == decision_id)

    def write_runner_proof_snapshot() -> None:
        snapshot = {
            "ts_utc": utc_iso(),
            "runner_enabled": runner_enabled,
            "runner_tick_count": runner_tick_count,
            "runner_tick_error_count": runner_tick_error_count,
            "runner_mismatch_count": runner_mismatch_count,
            "runner_idempotent_noop_count": runner_idempotent_noop_count,
            "open_executed_count": runner_open_executed_count,
            "dedupe_violations": runner_dedupe_violations,
            "phantom_trades": runner_phantom_trades,
        }
        try:
            with open(runner_proof_path, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    proof_heartbeat_header = [
        "ts_utc",
        "pid",
        "build_id",
        "cfg_sha1",
        "mode",
        "armed",
        "live_auto",
        "dry_run",
        "global_status",
        "pause_reason",
        "exchange_ok",
        "symbols",
        "last_tick_ts",
        "errors_last_hour",
    ]
    proof_event_header = ["ts_utc", "symbol", "event_type", "decision_id", "action", "reason"]
    proof_error_header = ["ts_utc", "where", "exception_type", "message", "stack_hash"]

    def append_proof_row(path: str | None, header: list[str], row: dict):
        if not path:
            return
        ensure_parent_dir(path)
        exists = os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=header)
            if not exists:
                w.writeheader()
            out = {k: row.get(k, "") for k in header}
            w.writerow(out)

    def append_proof_event(symbol: str, event_type: str, decision_id: str = "", action: str = "", reason: str = ""):
        proof_counters[event_type] = proof_counters.get(event_type, 0) + 1
        if event_type == "BLOCKED" and reason:
            block_reason_counts[reason] = block_reason_counts.get(reason, 0) + 1
        append_proof_row(
            proof_events_path,
            proof_event_header,
            {
                "ts_utc": utc_iso(),
                "symbol": symbol,
                "event_type": event_type,
                "decision_id": decision_id,
                "action": action,
                "reason": reason,
            },
        )

    def append_proof_error(where: str, exc: Exception):
        msg = f"{type(exc).__name__}: {exc}"
        stack_hash = hashlib.sha1(msg.encode("utf-8")).hexdigest()[:8]
        append_proof_row(
            proof_errors_path,
            proof_error_header,
            {
                "ts_utc": utc_iso(),
                "where": where,
                "exception_type": type(exc).__name__,
                "message": str(exc),
                "stack_hash": stack_hash,
            },
        )
        ensure_parent_dir("logs/errors.log")
        with open("logs/errors.log", "a", encoding="utf-8") as f:
            f.write(f"{utc_iso()} {where} {msg}\n")

    def record_engine_error(where: str, exc: Exception):
        nonlocal pause_reason, global_pause_until, exchange_error_streak_global
        now = time.time()
        errors_last_hour.append(now)
        # trim >1h
        cutoff = now - 3600
        while errors_last_hour and errors_last_hour[0] < cutoff:
            errors_last_hour.pop(0)
        append_proof_error(where, exc)
        if proof_enabled and proof_crash_alerts and proof_max_errors_per_hour > 0:
            if len(errors_last_hour) >= proof_max_errors_per_hour:
                ui_state["global_pause"] = True
                pause_reason = "errors_per_hour"
                global_pause_until = now + exchange_error_pause_seconds
                persist_ui_state()
                append_proof_event("", "AUTO_PAUSE", "", "", "errors_per_hour")
                try:
                    asyncio.create_task(send_text(bot, chat_id, "AUTO_PAUSE errors_per_hour"))
                except Exception:
                    pass
    async def emit_event(event_type: str, symbol: str = "", decision_id: str = "", outcome_type: str = "", text: str = ""):
        key = f"{event_type}|{symbol}|{decision_id}|{outcome_type}"
        await emit_alert(key, text or key, min_interval=90.0)

    def _pending_age_sec(p: dict) -> float:
        try:
            ts = p.get("created_ts") or ""
            if not ts:
                return 0.0
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return max(0.0, (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds())
        except Exception:
            return 0.0

    # =========================
    # UI execution layer (mutex + dedupe)
    # =========================

    symbol_locks: dict[str, asyncio.Lock] = {}

    def get_lock(sym: str) -> asyncio.Lock:
        if sym not in symbol_locks:
            symbol_locks[sym] = asyncio.Lock()
        return symbol_locks[sym]

    @dataclass
    class ExecResult:
        ok: bool
        executed_action: str
        reason: str = ""
        decision_id: str | None = None

    def compute_ready_signature(snapshot: dict) -> str:
        return "|".join(
            [
                str(snapshot.get("decision_id", "")),
                str(snapshot.get("fsm_state", "")),
                str(snapshot.get("ms_htf_gate", "")),
                str(snapshot.get("ms_mtf_gate", "")),
                str(snapshot.get("conf_bucket", "")),
            ]
        )

    def log_exec(
        *,
        symbol: str,
        command: str,
        executed_action: str,
        ok: bool,
        reason: str,
        decision_id: str | None,
        action_id: str | None,
        fsm_before: str = "",
        fsm_after: str = "",
        trade_state_before: str = "",
        trade_state_after: str = "",
        pending_before: str = "",
        pending_after: str = "",
        user_id: int = 0,
    ):
        append_execution_log(
            execution_log_path,
            {
                "ts_utc": utc_iso(),
                "symbol": symbol,
                "action_id": action_id or "",
                "decision_id": decision_id or "",
                "command": command,
                "executed_action": executed_action,
                "trade_mode_active": current_trade_mode(),
                "ok": "1" if ok else "0",
                "reason": str(reason),
                "user_id": user_id,
                "fsm_state_before": fsm_before,
                "fsm_state_after": fsm_after,
                "trade_state_before": trade_state_before,
                "trade_state_after": trade_state_after,
                "pending_before_status": pending_before,
                "pending_after_status": pending_after,
            },
        )

    def gc_stale_plan_for_symbol(symbol: str, ts_now: float):
        pending = pending_plan_for(symbol)
        if not pending or pending.get("status") != "PENDING":
            return
        exp = pending.get("expires_ts") or 0
        if exp and ts_now > float(exp):
            before = pending.get("status", "")
            pending["status"] = "STALE"
            persist_ui_state()
            log_exec(
                symbol=symbol,
                command="GC_STALE",
                executed_action="PLAN_STALE",
                ok=True,
                reason=ConfirmRejectReason.STALE,
                decision_id=pending.get("decision_id"),
                action_id=None,
                pending_before=before,
                pending_after="STALE",
            )

    def current_ready_snapshot(symbol: str) -> dict:
        pending = pending_plan_for(symbol)
        return {
            "decision_id": pending.get("decision_id") if pending else "",
            "fsm_state": getattr(fsm_by_symbol[symbol].state, "value", fsm_by_symbol[symbol].state),
            "ms_htf_gate": pending.get("plan", {}).get("ms_htf_gate", ""),
            "ms_mtf_gate": pending.get("plan", {}).get("ms_mtf_gate", ""),
            "conf_bucket": pending.get("plan", {}).get("confidence", ""),
        }

    def open_paper_trade(symbol: str, plan: dict):
        trade.plan(
            decision_id=str(plan["decision_id"]),
            symbol=str(plan["symbol"]),
            side=str(plan["side"]),
            entry_price=float(plan["entry_price"]),
            sl=float(plan["sl_price"]),
        )
        trade.open()
        save_trade_state(trade_state_path, trade)
        exposure.set_open(trade.symbol, trade.side)
        fsm_by_symbol[symbol].transition(ProjectState.IN_TRADE, reason="user_confirm_open")

    async def execute_symbol_command(
        symbol: str,
        cmd: str,
        actor: str,
        action_id: str | None = None,
        decision_id: str | None = None,
        user_id: int = 0,
    ) -> ExecResult:
        nonlocal live_armed
        lock = get_lock(symbol or "_global")
        async with lock:
            ts = time.time()
            ui_state.setdefault("recent_action_ids", {})
            recent = ui_state["recent_action_ids"]
            fsm_before = getattr(fsm_by_symbol[symbol].state, "value", fsm_by_symbol[symbol].state) if symbol in fsm_by_symbol else ""
            trade_state_before = getattr(trade, "status", "")
            pending = pending_plan_for(symbol) if symbol else None
            pending_before = pending.get("status", "") if pending else ""

            def finish(res: ExecResult) -> ExecResult:
                if action_id and res.ok and res.executed_action != "NOOP":
                    recent[action_id] = ts
                return res

            if action_id and action_id in recent:
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="NOOP",
                    ok=True,
                    reason=ConfirmRejectReason.DUP_ACTION,
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "NOOP", ConfirmRejectReason.DUP_ACTION, decision_id))

            gc_stale_plan_for_symbol(symbol, ts)
            pending = pending_plan_for(symbol) if symbol else None
            pending_before = pending.get("status", "") if pending else ""

            if ui_state.get("global_kill") and cmd in {"CONFIRM_OPEN", "MODE_AGGRO"}:
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="REJECT",
                    ok=False,
                    reason=ConfirmRejectReason.KILLED,
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(False, "REJECT", ConfirmRejectReason.KILLED, decision_id))

            if cmd == "CONFIRM_OPEN":
                if ui_state.get("global_pause"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.PAUSED,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.PAUSED, decision_id))
                if risk_engine.should_pause():
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.RISK_PAUSED,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.RISK_PAUSED, decision_id))
                if mode != "PAPER":
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.MODE_NOT_PAPER,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.MODE_NOT_PAPER, decision_id))
                if trade.has_open():
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.TRADE_OPEN,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.TRADE_OPEN, decision_id))
                if not pending or pending.get("status") != "PENDING":
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.NO_PENDING,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.NO_PENDING, decision_id))
                if decision_id and pending.get("decision_id") != decision_id:
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.NOT_READY,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.NOT_READY, decision_id))
                if ts > float(pending.get("expires_ts") or 0):
                    before = pending.get("status", "")
                    pending["status"] = "STALE"
                    persist_ui_state()
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.STALE,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=before,
                        pending_after="STALE",
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.STALE, decision_id))
                if allow_confirm_only_when_ready:
                    snap = current_ready_snapshot(symbol)
                    if compute_ready_signature(snap) != pending.get("ready_signature"):
                        log_exec(
                            symbol=symbol,
                            command=cmd,
                            executed_action="REJECT",
                            ok=False,
                            reason=ConfirmRejectReason.NOT_READY,
                            decision_id=decision_id,
                            action_id=action_id,
                            fsm_before=fsm_before,
                            fsm_after=fsm_before,
                            trade_state_before=trade_state_before,
                            trade_state_after=trade_state_before,
                            pending_before=pending_before,
                            pending_after=pending_before,
                            user_id=user_id,
                        )
                        return finish(ExecResult(False, "REJECT", ConfirmRejectReason.NOT_READY, decision_id))
                if getattr(trade, "last_executed_decision_id", None) == pending.get("decision_id"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason=ConfirmRejectReason.ALREADY_EXECUTED,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", ConfirmRejectReason.ALREADY_EXECUTED, decision_id))

                plan = pending.get("plan") or last_ready_plan.get(symbol)
                if not plan:
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason=ConfirmRejectReason.NO_PENDING,
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", ConfirmRejectReason.NO_PENDING, decision_id))

                open_paper_trade(symbol, plan)
                pending["status"] = "CONFIRMED"
                trade.last_executed_decision_id = pending.get("decision_id")
                persist_ui_state()
                fsm_after = getattr(fsm_by_symbol[symbol].state, "value", fsm_by_symbol[symbol].state)
                trade_state_after = getattr(trade, "status", "")
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="OPEN",
                    ok=True,
                    reason="CONFIRMED_BY_USER",
                    decision_id=pending.get("decision_id"),
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_after,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_after,
                    pending_before=pending_before,
                    pending_after="CONFIRMED",
                    user_id=user_id,
                )
                return finish(ExecResult(True, "OPEN", "CONFIRMED_BY_USER", pending.get("decision_id")))

            if cmd == "CANCEL_PLAN":
                if pending and pending.get("status") == "PENDING":
                    before = pending.get("status", "")
                    pending["status"] = "CANCELLED"
                    persist_ui_state()
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="PLAN_CANCELLED",
                        ok=True,
                        reason="OK",
                        decision_id=pending.get("decision_id"),
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=before,
                        pending_after="CANCELLED",
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "PLAN_CANCELLED", "OK", pending.get("decision_id")))
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="NOOP",
                    ok=True,
                    reason=ConfirmRejectReason.NO_PENDING,
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "NOOP", ConfirmRejectReason.NO_PENDING, decision_id))

            if cmd == "REHYDRATE":
                if trade.has_open() and trade.symbol == symbol and fsm_by_symbol[symbol].state != ProjectState.IN_TRADE:
                    fsm_by_symbol[symbol].prev_state = fsm_by_symbol[symbol].state
                    fsm_by_symbol[symbol].state = ProjectState.IN_TRADE
                    fsm_after = getattr(fsm_by_symbol[symbol].state, "value", fsm_by_symbol[symbol].state)
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REHYDRATE_OK",
                        ok=True,
                        reason="OK",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_after,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "REHYDRATE_OK", "OK", decision_id))
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="REHYDRATE_NOOP",
                    ok=True,
                    reason=ConfirmRejectReason.NOTHING_TO_REHYDRATE,
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "REHYDRATE_NOOP", ConfirmRejectReason.NOTHING_TO_REHYDRATE, decision_id))

            if cmd == "CONFIRM_LIVE":
                lp = live_plan_for(symbol)
                if mode != "LIVE":
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="MODE_NOT_LIVE",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "MODE_NOT_LIVE", decision_id))
                if not ui_state.get("live_armed", live_armed):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason="DISARMED",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", "DISARMED", decision_id))
                if not lp:
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="No pending live plan",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "No pending live plan", decision_id))
                try:
                    exp_ts = float(lp.get("expires_ts", 0))
                except Exception:
                    exp_ts = 0
                if exp_ts and time.time() > exp_ts:
                    expire_live_plan(symbol, reason="expired_before_confirm")
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Plan expired",
                        decision_id=lp.get("decision_id"),
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Plan expired", lp.get("decision_id")))
                if not live_confirm_only:
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="ERROR",
                        ok=False,
                        reason="NOT_IMPLEMENTED",
                        decision_id=lp.get("decision_id"),
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "ERROR", "NOT_IMPLEMENTED", lp.get("decision_id")))
                append_execution_log(
                    execution_log_path,
                    {
                        "ts_utc": utc_iso(),
                        "symbol": symbol,
                        "action_id": action_id or "",
                        "decision_id": lp.get("decision_id", ""),
                        "command": cmd,
                        "executed_action": "CONFIRM_LIVE",
                        "trade_mode_active": current_trade_mode(),
                        "ok": "1",
                        "reason": "CONFIRMED_LIVE_DRY",
                        "user_id": user_id,
                        "fsm_state_before": fsm_before,
                        "fsm_state_after": fsm_before,
                        "trade_state_before": trade_state_before,
                        "trade_state_after": trade_state_before,
                        "pending_before_status": "PENDING",
                        "pending_after_status": "CONFIRMED",
                    },
                )
                clear_live_plan(symbol, log_reason="confirmed_live", executed_action="CONFIRM_LIVE", log_action=False)
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="CONFIRM_LIVE",
                    ok=True,
                    reason="CONFIRMED_LIVE_DRY",
                    decision_id=lp.get("decision_id"),
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "CONFIRM_LIVE", "CONFIRMED_LIVE_DRY", lp.get("decision_id")))

            if cmd == "CANCEL_LIVE":
                lp = live_plan_for(symbol)
                if not lp:
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="No pending live plan",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "No pending live plan", decision_id))
                did = lp.get("decision_id")
                clear_live_plan(symbol, log_reason="cancel_live", executed_action="CANCEL_LIVE", log_action=False)
                append_execution_log(
                    execution_log_path,
                    {
                        "ts_utc": utc_iso(),
                        "symbol": symbol,
                        "action_id": action_id or "",
                        "decision_id": did or "",
                        "command": cmd,
                        "executed_action": "CANCEL_LIVE",
                        "trade_mode_active": current_trade_mode(),
                        "ok": "1",
                        "reason": "CANCEL_LIVE",
                        "user_id": user_id,
                        "fsm_state_before": fsm_before,
                        "fsm_state_after": fsm_before,
                        "trade_state_before": trade_state_before,
                        "trade_state_after": trade_state_before,
                        "pending_before_status": "PENDING",
                        "pending_after_status": "CANCELLED",
                    },
                )
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="CANCEL_LIVE",
                    ok=True,
                    reason="CANCEL_LIVE",
                    decision_id=did,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "CANCEL_LIVE", "CANCEL_LIVE", did))

            if cmd == "GLOBAL_PAUSE":
                if ui_state.get("global_pause"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Global already paused",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Global already paused", decision_id))
                ui_state["global_pause"] = True
                ui_state["global_kill"] = ui_state.get("global_kill", False)
                persist_ui_state()
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="GLOBAL_PAUSE",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "GLOBAL_PAUSE", "OK", decision_id))

            if cmd == "GLOBAL_RESUME":
                if not ui_state.get("global_pause") and not ui_state.get("global_kill"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Global already active",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Global already active", decision_id))
                ui_state["global_pause"] = False
                ui_state["global_kill"] = False
                persist_ui_state()
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="GLOBAL_RESUME",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "GLOBAL_RESUME", "OK", decision_id))

            if cmd == "GLOBAL_KILL":
                if ui_state.get("global_kill"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Global already killed",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Global already killed", decision_id))
                ui_state["global_pause"] = True
                ui_state["global_kill"] = True
                for s in symbols:
                    set_symbol_ui(s, paused=True, killed=True)
                persist_ui_state()
                if trade.has_open() and mode == "PAPER":
                    manual_close_trade("GLOBAL_KILL")
                    asyncio.create_task(emit_event("TRADE_CLOSE", symbol=trade.symbol, decision_id=trade.decision_id, outcome_type="MANUAL_CLOSE", text=f"{trade.symbol} MANUAL_CLOSE (kill)"))
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="GLOBAL_KILL",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=getattr(trade, "status", ""),
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "GLOBAL_KILL", "OK", decision_id))

            if cmd == "PAUSE_SYMBOL":
                flags = symbol_ui_flags(symbol)
                target_state = not flags.get("paused", False)
                set_symbol_ui(symbol, paused=target_state)
                persist_ui_state()
                reason_flag = "PAUSE_SYMBOL" if target_state else "RESUME_SYMBOL"
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action=reason_flag,
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, reason_flag, "OK", decision_id))

            if cmd == "RESUME_SYMBOL":
                flags = symbol_ui_flags(symbol)
                if not flags.get("paused"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Symbol not paused",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Symbol not paused", decision_id))
                set_symbol_ui(symbol, paused=False)
                persist_ui_state()
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="RESUME_SYMBOL",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "RESUME_SYMBOL", "OK", decision_id))

            if cmd == "KILL_SYMBOL":
                flags = symbol_ui_flags(symbol)
                if flags.get("killed"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Symbol already killed",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=getattr(trade, "status", ""),
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Symbol already killed", decision_id))
                set_symbol_ui(symbol, paused=True, killed=True)
                persist_ui_state()
                if trade.has_open() and trade.symbol == symbol and mode == "PAPER":
                    manual_close_trade("KILL_SYMBOL")
                    asyncio.create_task(emit_event("TRADE_CLOSE", symbol=trade.symbol, decision_id=trade.decision_id, outcome_type="MANUAL_CLOSE", text=f"{trade.symbol} MANUAL_CLOSE (kill)"))
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="KILL_SYMBOL",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=getattr(trade, "status", ""),
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "KILL_SYMBOL", "OK", decision_id))

            if cmd == "UNKILL_SYMBOL":
                flags = symbol_ui_flags(symbol)
                if not flags.get("killed"):
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Symbol not killed",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Symbol not killed", decision_id))
                set_symbol_ui(symbol, killed=False, paused=False)
                persist_ui_state()
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="UNKILL_SYMBOL",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "UNKILL_SYMBOL", "Symbol un-killed", decision_id))

            if cmd == "RESET_FSM":
                if trade.has_open() and trade.symbol == symbol:
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="REJECT",
                        ok=False,
                        reason="TRADE_OPEN",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(False, "REJECT", "TRADE_OPEN", decision_id))
                fsm_by_symbol[symbol].set_idle()
                fsm_after = getattr(fsm_by_symbol[symbol].state, "value", fsm_by_symbol[symbol].state)
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="FSM_RESET",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_after,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "FSM_RESET", "OK", decision_id))

            if cmd == "ARM":
                ui_state["live_armed"] = not ui_state.get("live_armed", False)
                live_armed = ui_state["live_armed"]
                persist_ui_state()
                asyncio.create_task(emit_event("ARM_TOGGLE", text=f"ARM={'ON' if ui_state['live_armed'] else 'OFF'}"))
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action="ARM" if ui_state["live_armed"] else "DISARM",
                    ok=True,
                    reason="OK",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, "ARM" if ui_state["live_armed"] else "DISARM", "OK", decision_id))

            if cmd in {"WATCH_ON", "WATCH_OFF"}:
                desired = cmd == "WATCH_ON"
                ws = ui_state.get("watch_symbols", {})
                current = bool(ws.get(symbol, False))
                if current == desired:
                    log_exec(
                        symbol=symbol,
                        command=cmd,
                        executed_action="NOOP",
                        ok=True,
                        reason="Watch already on" if desired else "Watch already off",
                        decision_id=decision_id,
                        action_id=action_id,
                        fsm_before=fsm_before,
                        fsm_after=fsm_before,
                        trade_state_before=trade_state_before,
                        trade_state_after=trade_state_before,
                        pending_before=pending_before,
                        pending_after=pending_before,
                        user_id=user_id,
                    )
                    return finish(ExecResult(True, "NOOP", "Watch already set", decision_id))
                ws[symbol] = desired
                ui_state["watch_symbols"] = ws
                persist_ui_state()
                log_exec(
                    symbol=symbol,
                    command=cmd,
                    executed_action=cmd,
                    ok=True,
                    reason="Watch on" if desired else "Watch off",
                    decision_id=decision_id,
                    action_id=action_id,
                    fsm_before=fsm_before,
                    fsm_after=fsm_before,
                    trade_state_before=trade_state_before,
                    trade_state_after=trade_state_before,
                    pending_before=pending_before,
                    pending_after=pending_before,
                    user_id=user_id,
                )
                return finish(ExecResult(True, cmd, "Watch on" if desired else "Watch off", decision_id))

            log_exec(
                symbol=symbol,
                command=cmd,
                executed_action="NOOP",
                ok=True,
                reason="UNSUPPORTED_CMD",
                decision_id=decision_id,
                action_id=action_id,
                fsm_before=fsm_before,
                fsm_after=fsm_before,
                trade_state_before=trade_state_before,
                trade_state_after=trade_state_before,
                pending_before=pending_before,
                pending_after=pending_before,
                user_id=user_id,
            )
            return finish(ExecResult(True, "NOOP", "UNSUPPORTED_CMD", decision_id))

    async def handle_ui_command(action: str, symbol: str | None, user_id: int, decision_id: str | None = None, action_id: str | None = None) -> ExecResult:
        action_upper = (action or "").upper()
        sym = symbol or (symbols[0] if symbols else "")
        try:
            res = await execute_symbol_command(
                sym,
                action_upper,
                actor="user",
                action_id=action_id,
                decision_id=decision_id,
                user_id=user_id,
            )
            log_ui_action(
                ui_actions_path,
                utc_iso(),
                user_id,
                action_upper,
                symbol,
                res.ok,
                res.reason,
                action_id=action_id or "",
                callback_data=cb.data if "cb" in locals() else "",
            )
            return res
        except Exception as e:
            log_ui_action(
                ui_actions_path,
                utc_iso(),
                user_id,
                action_upper,
                symbol,
                False,
                f"error:{type(e).__name__}",
                action_id=action_id or "",
                callback_data=cb.data if "cb" in locals() else "",
            )
            return ExecResult(False, "ERROR", f"error: {type(e).__name__}", decision_id=decision_id)

    # Runtime memory
    last_lfeat_exec = {s: None for s in symbols}
    ready_since_utc: dict[str, str] = {s: "" for s in symbols}
    edge_lost_dedupe = {"key": ""}
    runner_mismatch_dedupe: dict[str, float] = {}
    executed_open_by_symbol: dict[str, dict[str, str]] = {s: {} for s in symbols}
    outcome_ignore_dedupe: dict[str, float] = {}
    runner_tick_count = 0
    runner_tick_error_count = 0
    runner_mismatch_count = 0
    runner_idempotent_noop_count = 0
    runner_open_executed_count = 0
    runner_dedupe_violations = 0
    runner_phantom_trades = 0
    runner_last_action: dict[str, dict[str, tuple[str, str]]] = {s: {} for s in symbols}
    write_runner_proof_snapshot()

    # Decision dedupe across restarts
    decision_ids: set[str] = load_existing_decision_ids(decision_log_path)

    # Last READY plan cache (for /plan_open)
    last_ready_plan: dict[str, dict] = {}
    watch_last_snapshot: dict[str, dict] = {s: None for s in symbols}
    last_live_would_ts: dict[str, float] = {s: 0.0 for s in symbols}
    last_live_open_ts: dict[str, float] = {s: 0.0 for s in symbols}
    exchange_backoff_until: dict[str, float] = {s: 0.0 for s in symbols}
    exchange_error_streak_symbol: dict[str, int] = {s: 0 for s in symbols}
    exchange_error_streak_global: int = 0
    global_pause_until: float | None = None
    pause_reason: str = ""

    audit_cfg = cfg.get("audit", {}) or {}
    audit_enabled = bool(audit_cfg.get("enabled", False))
    audit_window_trades = int(audit_cfg.get("window_trades", 30))
    audit_pause_hours = float(audit_cfg.get("pause_hours", 24))
    audit_min_trades_before = int(audit_cfg.get("min_trades_before_audit", 30))
    ui_state.setdefault("audit_r_window", [])
    ui_state.setdefault("audit_pause_until", None)
    ui_state.setdefault("audit_reason", None)

    # USER-LEVEL DEDUP: (symbol, fsm.state, action, block_reason)
    user_last_sig: dict[str, tuple] = {}
    ui_action_seen: set[str] = set()
    # Scenario state cache (for dedupe + prev)
    prev_scenario: dict[str, object] = {s: None for s in symbols}
    last_scenario_sig: dict[str, tuple] = {}

    # vNext engines (MVP)
    scenario_engine = ScenarioEngineV1()
    edge_engine = EdgeEngineV1()
    capital_engine = CapitalRegimeEngineV1()
    exec_engine = ExecutionEngineV1()

    # =========================
    # Helpers
    # =========================

    def parse_symbol_from_text(text: str | None) -> tuple[str, str | None]:
        parts = (text or "").split()
        symbol = parts[1].upper() if len(parts) > 1 else symbols[0]
        if symbol not in symbols:
            return symbols[0], f"Unknown symbol: {symbol}\nAvailable: {', '.join(symbols)}"
        return symbol, None

    def make_order_key(symbol: str, decision_id: str, side: str, intent: str) -> str:
        return f"{symbol}|{decision_id}|{side}|{intent}"

    async def wait_order_fill(symbol: str, order_id: str, timeout_sec: float) -> dict:
        deadline = time.time() + timeout_sec
        last = {"filled": 0.0, "remaining": 0.0, "avg_price": 0.0, "status": "UNKNOWN"}
        while time.time() < deadline:
            await asyncio.sleep(0.5)
            try:
                fo = await call_exchange(symbol, "fetch_order", adapter.fetch_order, order_id, symbol)
                last = {
                    "filled": float(fo.get("filled", 0) or 0),
                    "remaining": float(fo.get("remaining", 0) or 0),
                    "avg_price": float(fo.get("avg_price") or fo.get("price") or 0.0),
                    "status": fo.get("status", ""),
                }
                if fo.get("status") in {"closed", "canceled"}:
                    break
            except Exception:
                break
        return last

    async def safe_get_price(symbol: str) -> tuple[float, str]:
        src_used = price_source
        try:
            px = await call_exchange(symbol, "fetch_price", adapter.fetch_price, symbol, price_source)
            return float(px), src_used
        except Exception:
            if price_source == "mark":
                try:
                    px = await call_exchange(symbol, "fetch_price", adapter.fetch_price, symbol, "last")
                    log_exec_simple(symbol, "MARK_FALLBACK", reason="mark_fallback_last")
                    return float(px), "mark_fallback_last"
                except Exception:
                    pass
        return 0.0, "unknown"

    async def call_exchange(symbol: str, op_name: str, coro, *args, **kwargs):
        nonlocal exchange_error_streak_global, global_pause_until, pause_reason
        nonlocal dry_order_seq
        if live_dry_run and op_name in {"create_order", "cancel_order"}:
            dry_order_seq += 1
            fake_id = f"DRY_{int(time.time())}_{dry_order_seq}"
            append_execution_log(
                execution_log_path,
                {
                    "ts_utc": utc_iso(),
                    "symbol": symbol,
                    "action_id": "",
                    "decision_id": kwargs.get("decision_id", "") if kwargs else "",
                    "command": f"WOULD_{op_name.upper()}",
                    "executed_action": f"WOULD_{op_name.upper()}",
                    "trade_mode_active": current_trade_mode(),
                    "ok": "1",
                    "reason": "dry_run",
                    "user_id": 0,
                    "fsm_state_before": "",
                    "fsm_state_after": "",
                    "trade_state_before": "",
                    "trade_state_after": "",
                    "pending_before_status": "",
                    "pending_after_status": "",
                },
            )
            append_proof_event(symbol, "WOULD_CREATE_ORDER", "", f"{op_name}", "dry_run")
            return {"id": fake_id, "status": "dry_run"}
        now = time.time()
        if now < exchange_backoff_until.get(symbol, 0):
            raise RuntimeError("BACKOFF_ACTIVE")
        try:
            res = await coro(*args, **kwargs)
            exchange_error_streak_symbol[symbol] = 0
            exchange_error_streak_global = max(0, exchange_error_streak_global - 1)
            return res
        except Exception as e:
            exchange_error_streak_symbol[symbol] += 1
            exchange_error_streak_global += 1
            delay = min(exchange_backoff_cap_sec, exchange_backoff_base_sec * (2 ** max(exchange_error_streak_symbol[symbol]-1, 0)))
            exchange_backoff_until[symbol] = now + delay
            log_exec_simple(symbol, "EXCHANGE_BACKOFF", reason=f"{op_name}:{type(e).__name__}:{delay}s")
            if exchange_error_streak_global >= exchange_error_streak_pause:
                ui_state["global_pause"] = True
                global_pause_until = now + exchange_error_pause_seconds
                pause_reason = "exchange_errors"
                persist_ui_state()
                log_exec_simple(symbol, "AUTO_PAUSE_EXCHANGE_ERRORS", reason=f"streak={exchange_error_streak_global}")
                await emit_alert("AUTO_PAUSE_EXCHANGE_ERRORS", "AUTO_PAUSE_EXCHANGE_ERRORS")
                exchange_error_streak_global = 0
            raise

    def watch_enabled_for(symbol: str) -> bool:
        if not watch_enabled:
            return False
        if ui_state.get("watch_global"):
            return True
        return bool(ui_state.get("watch_symbols", {}).get(symbol, False))

    def infer_side_from_state(state) -> str:
        v = str(getattr(state, "value", "")).upper()
        if "UP" in v:
            return "LONG"
        if "DOWN" in v:
            return "SHORT"
        return "NONE"

    def build_watch_snapshot(view: dict) -> dict:
        return {
            "global_status": "KILLED" if view.get("global_kill") else ("PAUSED" if view.get("global_pause") else "OK"),
            "symbol_status": (
                "KILLED"
                if view.get("ui_flags", {}).get("killed")
                else ("PAUSED" if view.get("ui_flags", {}).get("paused") else "OK")
            ),
            "armed": bool(view.get("armed")),
            "primary": str(view.get("primary_blocker") or ""),
            "market_state": str(view.get("market_state", "")),
            "ltf_ready": bool(view.get("entry_raw") == "READY"),
            "conf_bucket": conf_bucket_for(view.get("confidence", 0), watch_conf_buckets),
        }

    def diff_watch(prev: dict | None, curr: dict) -> list[tuple[str, str, str]]:
        if prev is None:
            return [
                ("CONTROL_GLOBAL", "", curr["global_status"]),
                ("CONTROL_SYMBOL", "", curr["symbol_status"]),
                ("ARMED", "", str(curr["armed"])),
                ("PRIMARY", "", curr["primary"]),
                ("MARKET_STATE", "", curr["market_state"]),
                ("LTF_READY", "", str(curr["ltf_ready"])),
                ("CONF_BUCKET", "", curr["conf_bucket"]),
            ]
        out = []
        if prev.get("global_status") != curr.get("global_status"):
            out.append(("CONTROL_GLOBAL", prev.get("global_status", ""), curr["global_status"]))
        if prev.get("symbol_status") != curr.get("symbol_status"):
            out.append(("CONTROL_SYMBOL", prev.get("symbol_status", ""), curr["symbol_status"]))
        if prev.get("armed") != curr.get("armed"):
            out.append(("ARMED", str(prev.get("armed")), str(curr["armed"])))
        if prev.get("primary") != curr.get("primary"):
            out.append(("PRIMARY", prev.get("primary", ""), curr["primary"]))
        if prev.get("market_state") != curr.get("market_state"):
            out.append(("MARKET_STATE", prev.get("market_state", ""), curr["market_state"]))
        if prev.get("ltf_ready") != curr.get("ltf_ready"):
            out.append(("LTF_READY", str(prev.get("ltf_ready")), str(curr["ltf_ready"])))
        if prev.get("conf_bucket") != curr.get("conf_bucket"):
            out.append(("CONF_BUCKET", prev.get("conf_bucket", ""), curr["conf_bucket"]))
        return out

    async def get_derivs_for(symbol: str) -> tuple[object, str | None]:
        if not deriv_enabled:
            return None, None
        key = f"{symbol}_{oi_tf}_{oi_limit}_{funding_limit}_{z_window}"
        now = asyncio.get_event_loop().time()
        if key in deriv_cache:
            deriv, ts = deriv_cache[key]
            if now - ts < cache_ttl_sec:
                return deriv, None
        try:
            deriv = await asyncio.to_thread(
                compute_deriv_features,
                symbol,
                oi_period=oi_tf,
                oi_limit=oi_limit,
                funding_limit=funding_limit,
                z_window=z_window,
            )
            deriv_cache[key] = (deriv, now)
            return deriv, None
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

    def decision_id_for(symbol: str, state, ldf) -> str:
        bar_id = bar_epoch_from_df(ldf)
        side = infer_side_from_state(state)
        return f"{symbol}|{ltf}|{bar_id}|{state.value}|{side}"

    def _calc_position_size(balance, risk_pct, entry, sl):
        rp = max(0.0, float(risk_pct)) / 100.0
        dist = abs(entry - sl)
        if balance <= 0 or rp <= 0 or dist <= 0:
            return 0.0, 0.0
        risk_amount = balance * rp
        size_units = risk_amount / dist
        return size_units, risk_amount

    def _default_sl_tp(entry_price: float, side: str) -> tuple[float, float, float, float]:
        """Returns (sl, tp1, tp2, rr2) with safe defaults.

        This is intentionally conservative and deterministic.
        For v1/paper, it provides enough structure for Decision Log + OutcomeTracker.
        """
        e = float(entry_price)
        s = str(side).upper()

        # Default stop distance: 0.4% (configurable later via YAML)
        sl_pct = float((cfg.get("risk", {}) or {}).get("sl_pct_default", 0.004))
        sl_pct = max(0.0005, min(sl_pct, 0.02))

        if s == "LONG":
            sl = e * (1.0 - sl_pct)
            risk = e - sl
            tp1 = e + risk * 1.5
            tp2 = e + risk * 2.5
        else:
            sl = e * (1.0 + sl_pct)
            risk = sl - e
            tp1 = e - risk * 1.5
            tp2 = e - risk * 2.5

        rr2 = 2.5
        return float(sl), float(tp1), float(tp2), float(rr2)

    def build_ready_plan(symbol: str, state, conf_final: int, ldf) -> dict:
        side = infer_side_from_state(state)
        entry = float(ldf["close"].iloc[-1])
        sl, tp1, tp2, rr = _default_sl_tp(entry, side)

        r_cfg = cfg.get("risk", {}) or {}
        mode_active = current_trade_mode()
        mode_cfg = _mode_cfg(trade_modes, mode_active)
        acct = cfg.get("account", {}) or {}
        balance = float(acct.get("balance", 0.0) or 0.0)
        account_id = cfg.get("exchange", {}).get("name", "binance")
        eq = risk_engine.get_current_equity_usd(account_id) or float(ui_state.get("aggro_equity", balance) or balance)
        peak = float(ui_state.get("aggro_peak_equity", eq) or eq)
        base_risk_pct = float(mode_cfg.get("risk_per_trade_pct", r_cfg.get("base_risk_pct", r_cfg.get("risk_pct", r_cfg.get("max_risk_per_trade_pct", 0.5)))))
        dd_map_cfg = r_cfg.get("dd_risk_map") or []
        # best-effort configure risk engine map/base
        try:
            risk_engine.base_risk_pct = max(risk_engine.base_risk_pct, base_risk_pct) if hasattr(risk_engine, "base_risk_pct") else base_risk_pct
            if dd_map_cfg:
                risk_engine.dd_risk_map = risk_engine._normalize_dd_map(dd_map_cfg)
        except Exception:
            pass
        effective_risk_pct, risk_tier, dd_current = risk_engine.get_effective_risk_pct(eq, peak)
        risk_pct = effective_risk_pct

        size, _risk_amount = _calc_position_size(balance, risk_pct, entry, sl)

        did = decision_id_for(symbol, state, ldf)
        return {
            "decision_id": did,
            "symbol": symbol,
            "side": side,
            "confidence": int(conf_final),
            "entry_price": float(entry),
            "sl_price": float(sl),
            "tp1_price": float(tp1),
            "tp2_price": float(tp2),
            "rr": float(rr),
            "risk_pct": float(risk_pct),
            "dd_current": dd_current,
            "risk_tier": risk_tier,
            "effective_risk_pct": float(risk_pct),
            "position_size": float(size),
        }

    def compute_block_reasons(
        *,
        fsm_state: ProjectState,
        state,
        conf_final: int | float | None,
        conf_base: int | float | None,
        entry_raw: str,
        rr: float | None,
        symbol: str,
        ui_state: dict,
        risk_block_reason: str = "",
    ) -> list[str]:
        reasons: list[str] = []
        side_effective = infer_side_from_state(state)

        if mode == "OBSERVE":
            reasons.append("Mode: OBSERVE")

        if ui_state.get("global_kill"):
            reasons.append("Global: killed")
        if ui_state.get("global_pause"):
            reasons.append("Global: paused")
        sym_flags = ui_state.get("symbols", {}).get(symbol, {})
        if sym_flags.get("killed"):
            reasons.append("Symbol: killed")
        elif sym_flags.get("paused"):
            reasons.append("Symbol: paused")

        if mode == "LIVE" and not ui_state.get("live_armed", False):
            reasons.append("Execution: not armed")

        if fsm_state == ProjectState.PAUSED or risk_engine.should_pause():
            reasons.append("System: PAUSED")

        # confidence sanity
        conf_val = None
        if is_finite_num(conf_final):
            conf_val = int(float(conf_final))
        elif is_finite_num(conf_base):
            conf_val = int(float(conf_base))
        else:
            conf_val = 0
            reasons.append("Data: confidence missing")

        allowed_state = str(getattr(state, "value", state)) in allow_states_gate
        conf_ok = int(conf_val) >= IMPORTANT_CONF
        if not allowed_state:
            reasons.append("Gate closed (HTF state not allowed)")
        if not conf_ok:
            reasons.append(f"Gate closed (confidence < {IMPORTANT_CONF})")

        # Policy gate
        if policy_enabled and policy_data:
            allowed_states = policy_data.get("allowed", {}).get("market_states", [])
            if allowed_states and str(getattr(state, "value", state)) not in allowed_states:
                reasons.append(f"Policy: blocked market state {getattr(state, 'value', state)}")
            conf_min = policy_data.get("allowed", {}).get("confidence_min", 0)
            if int(conf_final) < conf_min:
                reasons.append(f"Policy: confidence < {conf_min}")

        if entry_raw != "READY":
            reasons.append("No valid entry (LTF not READY)")

        if trade.has_open():
            reasons.append("Trade already OPEN")

        plan_rr_valid = True
        if entry_raw == "READY":
            if rr is None or not is_finite_num(rr) or float(rr) <= 0:
                plan_rr_valid = False
                reasons.append("Plan: invalid RR")

        can_exp, exp_reason = exposure.can_open(symbol)
        if not can_exp:
            reasons.append(str(exp_reason))

        if risk_block_reason:
            reasons.append(risk_block_reason)

        if plan_rr_valid and conf_ok:
            risk_decision = risk_engine.can_trade(conf_val, float(rr or 0.0), fsm_state)
            if not risk_decision.ok:
                if risk_decision.reason_raw:
                    reasons.append(str(risk_decision.reason_raw))
                elif risk_decision.reason_code:
                    reasons.append(f"Risk: {risk_decision.reason_code}")
                else:
                    reasons.append("Risk: reject")
        blocked_edge, _edge_reason = edge_decay.is_blocked(symbol, side_effective)
        if blocked_edge:
            snap = edge_decay_last_snapshot or {}
            e50 = snap.get("E50")
            e100 = snap.get("E100")
            reason = "EdgeDecay: blocked"
            parts = []
            if e50 is not None:
                parts.append(f"E50={e50:.3f}")
            if e100 is not None:
                parts.append(f"E100={e100:.3f}")
            if snap.get("triggers_hit"):
                parts.append(f"triggers={','.join(snap.get('triggers_hit'))}")
            if parts:
                reason = f"{reason} ({', '.join(parts)})"
            reasons.append(reason)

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

    def should_notify_watch(change_type: str) -> bool:
        if change_type in {"CONTROL_GLOBAL", "CONTROL_SYMBOL", "ARMED"}:
            return notify_control
        if change_type == "PRIMARY":
            return notify_primary
        if change_type == "MARKET_STATE":
            return notify_market_state
        if change_type == "LTF_READY":
            return notify_ltf_ready
        if change_type == "CONF_BUCKET":
            return notify_conf_bucket
        return False

    rehydrate_done: dict[str, bool] = {s: False for s in symbols}

    async def maybe_send_watch(symbol: str, view: dict):
        if not watch_enabled_for(symbol):
            watch_last_snapshot[symbol] = build_watch_snapshot(view)
            return
        snap = build_watch_snapshot(view)
        prev = watch_last_snapshot.get(symbol)
        diffs = diff_watch(prev, snap)
        diffs = [d for d in diffs if should_notify_watch(d[0])]
        now = time.time()
        if not diffs:
            watch_last_snapshot[symbol] = snap
            return

        # process rate limits and build one combined message
        send_items: list[tuple[str, str, str]] = []
        for change_type, old, new in diffs:
            key_symbol = f"watch|{symbol}|{change_type}|{new}"
            last_sent = float(ui_state.get("watch_last_sent", {}).get(key_symbol, 0))
            last_sym = float(ui_state.get("watch_last_sent", {}).get(f"watch|{symbol}|last", 0))
            suppressed = False
            reason = ""
            is_priority = change_type in {"CONTROL_GLOBAL", "CONTROL_SYMBOL", "ARMED", "PRIMARY"}
            sym_interval = 0 if is_priority else watch_min_interval
            type_interval = 0 if is_priority else watch_type_interval
            if sym_interval > 0 and now - last_sym < sym_interval:
                suppressed = True
                reason = "symbol_rate_limit"
            if type_interval > 0 and now - last_sent < type_interval:
                suppressed = True
                reason = "type_rate_limit"
            log_watch_event(
                watch_events_path,
                {
                    "ts_utc": utc_iso(),
                    "symbol": symbol,
                    "change_type": change_type,
                    "old": old,
                    "new": new,
                    "suppressed": "1" if suppressed else "0",
                    "reason": reason,
                },
            )
            if suppressed:
                continue
            send_items.append((change_type, old, new))

        if not send_items:
            watch_last_snapshot[symbol] = snap
            return

        change_labels = ", ".join([c[0] for c in send_items])
        deltas = "\n".join([f"{c[0]}: {c[1]} → {c[2]}" for c in send_items])
        text_state = format_state_view(view)
        header = f"🔔 WATCH {symbol}\nΔ {change_labels}"
        if deltas:
            header = f"{header}\n{deltas}"

        flags = symbol_ui_flags(symbol)
        sym_killed = flags.get("killed", False)
        pending = pending_plan_for(symbol)
        live_active = live_plan_active(symbol)
        kb = state_keyboard(
            symbol=symbol,
            global_pause=ui_state.get("global_pause", False),
            global_killed=ui_state.get("global_kill", False),
            live_armed=ui_state.get("live_armed", live_armed),
            symbol_paused=flags.get("paused", False),
            symbol_killed=sym_killed,
            has_open_trade=trade.has_open() and trade.symbol == symbol,
            has_plan=bool(pending or last_ready_plan.get(symbol) or (trade.has_planned() and trade.symbol == symbol)),
            pending_decision_id=(pending.get("decision_id") if pending else ""),
            has_live_plan=live_active,
            allow_rehydrate=trade.has_open() and trade.symbol == symbol and fsm_by_symbol[symbol].state != ProjectState.IN_TRADE,
            mode=mode,
            watch_enabled=watch_enabled_for(symbol),
        )
        await send_text(bot, chat_id, f"{header}\n\n{text_state}", reply_markup=kb)

        for change_type, _old, new in send_items:
            key_symbol = f"watch|{symbol}|{change_type}|{new}"
            ui_state["watch_last_sent"][key_symbol] = now
        ui_state["watch_last_sent"][f"watch|{symbol}|last"] = now
        save_ui_state(ui_state_path, ui_state)
        watch_last_snapshot[symbol] = snap

    def fsm_tick_for_symbol(symbol: str, gate_is_open: bool, entry_raw: str, dry_run: bool = False) -> tuple[ProjectState, ProjectState]:
        fsm = fsm_by_symbol[symbol]
        target = fsm if not dry_run else FSM(fsm.state)
        prev = fsm.state

        if target.state == ProjectState.PAUSED:
            return prev, target.state

        if trade.has_open():
            if trade.symbol == symbol:
                if target.state != ProjectState.IN_TRADE:
                    if dry_run:
                        target.state = ProjectState.IN_TRADE
                    else:
                        if not rehydrate_done.get(symbol, False):
                            target.rehydrate_to_in_trade()
                            rehydrate_done[symbol] = True
            else:
                if target.state != ProjectState.GATE_CLOSED:
                    if dry_run:
                        target.state = ProjectState.GATE_CLOSED
                    else:
                        target.transition(ProjectState.GATE_CLOSED, reason="other_symbol_while_trade_open")
            return prev, target.state

        if gate_is_open:
            if target.state in (ProjectState.IDLE, ProjectState.GATE_CLOSED):
                target.transition(ProjectState.GATE_OPEN, reason="")
            if target.state == ProjectState.GATE_OPEN:
                target.transition(ProjectState.WAIT_ENTRY, reason="")
            if target.state == ProjectState.WAIT_ENTRY and entry_raw == "READY":
                target.transition(ProjectState.READY, reason="")
            if target.state == ProjectState.READY and entry_raw != "READY":
                target.transition(ProjectState.WAIT_ENTRY, reason="entry_not_ready")
        else:
            if target.state in (ProjectState.GATE_OPEN, ProjectState.WAIT_ENTRY, ProjectState.READY):
                target.transition(ProjectState.GATE_CLOSED, reason="gate_closed")
            elif target.state == ProjectState.IDLE:
                target.transition(ProjectState.GATE_CLOSED, reason="gate_closed")

        return prev, target.state

    def log_scenario_event(
        *,
        symbol: str,
        scenario,
        edge,
        capital,
        exec_plan,
    ) -> None:
        # dedupe: state/side/edge/regime/action only
        sig = (
            getattr(scenario.state, "value", str(scenario.state)),
            str(getattr(scenario, "side", "")),
            getattr(edge.edge, "value", str(edge.edge)),
            getattr(capital.regime, "value", str(capital.regime)),
            str(getattr(exec_plan, "action", "")),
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
                getattr(edge.edge, "value", str(edge.edge)),
                getattr(capital.regime, "value", str(capital.regime)),
                safe_float(getattr(capital, "leverage", 0.0)),
                safe_float(getattr(capital, "risk_pct", 0.0)),
                safe_float(getattr(capital, "position_usd", 0.0)),
                str(getattr(exec_plan, "action", "")),
                rs,
                bs,
            ],
        )

    # =========================
    # vNext evaluation helper
    # =========================

    async def eval_vnext(symbol: str, hdf, mdf, ldf, deriv):
        ctx = ScenarioContext(symbol=symbol, htf=htf, mtf=mtf, ltf=ltf)
        prev = prev_scenario.get(symbol)
        sc = scenario_engine.evaluate(ctx=ctx, htf_df=hdf, mtf_df=mdf, deriv=deriv, prev=prev)
        prev_scenario[symbol] = sc

        # correlation/session MVP: true (пока не формализовал)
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
        # Prefer dynamic equity from equity_curve.csv if configured
        equity_cfg = cfg.get("risk", {}) or {}
        equity_source = str(equity_cfg.get("equity_source", "equity_curve")).strip()
        equity = 0.0
        if equity_source == "equity_curve":
            try:
                eq_path = Path("logs/equity_curve.csv")
                if eq_path.exists():
                    with open(eq_path, "r", encoding="utf-8-sig") as f:
                        reader = csv.DictReader(f)
                        rows = list(reader)
                        if rows:
                            last_row = rows[-1]
                            equity = float(last_row.get("equity_usd", 0.0) or 0.0)
            except Exception:
                equity = 0.0
        if equity <= 0:
            equity = float(acct.get("balance", 0.0) or 0.0)
        cap = capital_engine.choose(equity_usd=equity, edge=ed)
        # Clamp risk to base_risk_pct from config (percent scale). Example: 2.0 = 2%.
        try:
            base_cap = float(cfg.get("risk", {}).get("base_risk_pct", 0.0) or 0.0)
            if base_cap > 0 and float(getattr(cap, "risk_pct", 0.0) or 0.0) > base_cap:
                cap.risk_pct = base_cap
        except Exception:
            pass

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

        der, _ = await get_derivs_for(symbol)

        # v1 gate-classifier
        out_gate = classify_state(hdf, mdf, deriv=der)
        state, conf, conf_base, hfeat, _mfeat = unpack_state_out(out_gate)

        # Psychology modifier
        psy = None
        if der is not None and evaluate_psychology is not None:
            try:
                psy = evaluate_psychology(deriv=der)
                conf = max(0, min(100, int(conf_base) + int(psy.score)))
            except Exception:
                pass

        lfeat = compute_exec_feats(hdf, ldf)
        if lfeat is None:
            gate_is_open = False
            entry_raw = "DO NOTHING"
        else:
            entry_raw = entry_status(state, hfeat, lfeat, last_lfeat_exec.get(symbol))
            last_lfeat_exec[symbol] = lfeat
            gate_is_open = gate_ok(state, int(conf))

        prev_fsm, now_fsm = fsm_tick_for_symbol(symbol, gate_is_open, entry_raw, dry_run=True)

        block_reasons = compute_block_reasons(
            fsm_state=now_fsm,
            state=state,
            conf_final=int(conf),
            conf_base=int(conf_base) if conf_base is not None else None,
            entry_raw=entry_raw,
            rr=None,
            symbol=symbol,
            ui_state=ui_state,
            risk_block_reason="",
        )
        if psy and getattr(psy, 'risk', False):
            block_reasons.append("Psychology: squeeze risk")
        trade_ok = trade_ok_from_reasons(block_reasons)
        entry_view = user_entry_view(gate_is_open, entry_raw, trade_ok)

        # Categorize blockers for UX
        # Control status (always show both)
        sym_flags = ui_state.get("symbols", {}).get(symbol, {})
        global_status = "KILLED" if ui_state.get("global_kill") else ("PAUSED" if ui_state.get("global_pause") else "OK")
        symbol_status = "KILLED" if sym_flags.get("killed") else ("PAUSED" if sym_flags.get("paused") else "OK")
        control_blockers: list[str] = [f"Global: {global_status}", f"Symbol: {symbol_status}"]

        gates_blockers: list[str] = [r for r in block_reasons if r.startswith("Gate closed") or r.startswith("Policy:") or r.startswith("No valid entry")]
        risk_blockers: list[str] = [r for r in block_reasons if r not in gates_blockers]

        # Market facts for display (remove service wording)
        market_items: list[str] = []
        mstate_val = getattr(state, "value", state)
        market_items.append(f"HTF: {mstate_val}")
        if int(conf) < IMPORTANT_CONF:
            market_items.append(f"Confidence: {int(conf)} (<{IMPORTANT_CONF})")
        else:
            market_items.append(f"Confidence: {int(conf)}")
        if entry_raw != "READY":
            market_items.append("LTF: NOT READY")

        # Risk: suppress duplicate confidence messages
        risk_blockers = [
            r for r in risk_blockers if not (r.startswith("Risk: invalid confidence") and int(conf) < IMPORTANT_CONF)
        ]

        def _pretty_primary(text: str) -> str:
            if text.startswith("Global:"):
                return "GLOBAL " + text.split(":", 1)[1].strip().upper()
            if text.startswith("Symbol:"):
                return "SYMBOL " + text.split(":", 1)[1].strip().upper()
            if text.startswith("Execution:"):
                return "EXECUTION " + text.split(":", 1)[1].strip().upper()
            if text.startswith("Policy:"):
                return "MARKET " + text.split(":", 1)[1].strip()
            if text.startswith("Gate"):
                return "MARKET " + text.split(")", 1)[-1].strip()
            return text.upper()

        primary_blocker = ""
        if symbol_status != "OK":
            primary_blocker = f"SYMBOL {symbol_status}"
        elif global_status != "OK":
            primary_blocker = f"GLOBAL {global_status}"
        elif gates_blockers:
            primary_blocker = f"MARKET ({gates_blockers[0].replace('Gate closed','').strip()})"
        elif risk_blockers:
            primary_blocker = _pretty_primary(risk_blockers[0])

        live_plan = None
        if mode == "LIVE":
            lp = live_plan_for(symbol)
            if lp:
                try:
                    exp_ts = float(lp.get("expires_ts", 0))
                    live_plan = {
                        "decision_id": lp.get("decision_id", ""),
                        "expires_in_sec": max(0, int(exp_ts - time.time())),
                    }
                except Exception:
                    live_plan = {"decision_id": lp.get("decision_id", ""), "expires_in_sec": 0}

        return {
            "symbol": symbol,
            "tf": f"{htf}/{mtf}/{ltf}",
            "mode": mode,
            "armed": ui_state.get("live_armed", live_armed),
            "paper_auto_open": paper_auto_open,
            "market_state": getattr(state, "value", state),
            "confidence": int(conf),
            "confidence_base": conf_base,
            "prev_fsm": prev_fsm,
            "fsm": now_fsm,
            "fsm_state": getattr(now_fsm, "value", now_fsm),
            "trade_state": getattr(trade.state, "value", trade.state),
            "gate_blockers": block_reasons,
            "control_blockers": control_blockers,
            "gates_blockers": gates_blockers,
            "risk_blockers": risk_blockers,
            "market_items": market_items,
            "primary_blocker": primary_blocker,
            "entry_raw": entry_raw,
            "entry_view": entry_view,
            "last_decision": last_ready_plan.get(symbol),
            "trade_ok": trade_ok,
            "ui_flags": ui_state.get("symbols", {}).get(symbol, {}),
            "global_pause": ui_state.get("global_pause", False),
            "global_kill": ui_state.get("global_kill", False),
            "watch_enabled": watch_enabled_for(symbol),
            "live_plan": live_plan,
        }

    async def render_state_for(symbol: str) -> str:
        v = await build_user_view(symbol)
        return format_state_view(v)

    async def render_debug_for(symbol: str) -> str:
        v = await build_user_view(symbol)
        info = {
            "symbol": v["symbol"],
            "fsm_state": getattr(v["fsm"], "value", v["fsm"]),
            "trade_state": getattr(trade.state, "value", trade.state),
            "market_state": v.get("market_state"),
            "confidence": v.get("confidence"),
            "blockers": v.get("gate_blockers", []),
            "decision_action": "OPEN" if v.get("entry_view") == "READY" else v.get("entry_view"),
            "executed_action": "BLOCKED" if v.get("gate_blockers") else v.get("entry_view"),
            "blocked_by": ["ui"] if v.get("gate_blockers") else [],
            "block_reasons": v.get("gate_blockers", []),
            "features": {},
        }
        if trade.has_open() and trade.symbol == symbol:
            info["open_trade"] = {
                "side": trade.side,
                "entry_price": trade.entry_price,
                "sl": trade.sl,
                "tp1": trade.tp1,
                "tp2": trade.tp2,
                "time_in_trade": trade.opened_at_utc,
            }
        return format_debug_view(info)

    def render_last_for(symbol: str) -> str:
        if not os.path.exists(outcome_log_path):
            return "No history yet."
        try:
            with open(outcome_log_path, "r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            rows = [r for r in rows if (not symbol or r.get("symbol") == symbol)]
            if not rows:
                return "No history yet."
            r = rows[-1]
            data = {
                "symbol": r.get("symbol", symbol),
                "decision_id": r.get("decision_id", ""),
                "side": r.get("side", ""),
                "outcome": r.get("status", ""),
                "r_multiple": r.get("r_multiple", ""),
                "opened_at": r.get("entry_ts_utc", ""),
                "closed_at": r.get("exit_ts_utc", ""),
                "exit_reason": r.get("exit_reason", ""),
            }
            return format_last_view(data)
        except Exception:
            return "No history yet."

    def get_active_run_state() -> str:
        """Get current active run state from run_meta.json or events log (per OPS/UX spec 3.3)."""
        run_meta_path = Path('logs/run_meta.json')
        if not run_meta_path.exists():
            return "⚪ No active run detected"
        
        try:
            with open(run_meta_path, 'r') as f:
                run_meta = json.load(f)
            
            run_id = run_meta.get('run_id', 'UNKNOWN')
            mode = run_meta.get('mode', 'UNKNOWN')
            armed = run_meta.get('armed', False)
            ts_start = run_meta.get('ts_start', '')[:19]  # YYYY-MM-DDTHH:MM:SS
            symbols = run_meta.get('symbols', [])
            
            # Determine status: check pause/kill files
            pause_file = Path('runtime/pause')
            kill_file = Path('runtime/kill')
            status_icon = "🔴 PAUSED" if pause_file.exists() else ("❌ STOPPED" if kill_file.exists() else ("🟢 RUNNING" if armed else "⚪ STANDBY"))
            
            # Calculate uptime
            start_dt = datetime.fromisoformat(run_meta['ts_start'].replace('Z', '+00:00')) if run_meta.get('ts_start') else None
            uptime_str = ""
            if start_dt:
                elapsed_sec = (datetime.now(timezone.utc) - start_dt).total_seconds()
                uptime_h = int(elapsed_sec // 3600)
                uptime_m = int((elapsed_sec % 3600) // 60)
                uptime_s = int(elapsed_sec % 60)
                uptime_str = f"{uptime_h:02d}:{uptime_m:02d}:{uptime_s:02d}"
            
            # Get equity, free margin, DD from last LIVE_SESSION_STARTED or runtime snapshot
            equity = 0.0
            free_margin = 0.0
            dd_pct = 0.0
            last_snapshot_ts = ""
            position_status = "NONE"
            
            # Try to read from runtime/account_snapshot.json (most recent)
            snapshot_path = Path('runtime/account_snapshot.json')
            if snapshot_path.exists():
                try:
                    with open(snapshot_path, 'r') as f:
                        snap = json.load(f)
                        equity = float(snap.get('equity', 0))
                        free_margin = float(snap.get('free_margin', 0))
                        last_snapshot_ts = snap.get('ts_utc', '')[:16]  # YYYY-MM-DDTHH:MM
                        position_status = f"{snap.get('positions', 0)} open" if snap.get('positions', 0) > 0 else "NONE"
                except Exception:
                    pass
            
            # Check for recent LIVE_SESSION_STARTED event for DD calculation
            events_path = Path('logs/events_unified.csv')
            session_ts = ""
            if events_path.exists():
                try:
                    with open(events_path, 'r', encoding='utf-8') as f:
                        reader = csv.DictReader(f)
                        rows = list(reader) if reader else []
                        # Find last LIVE_SESSION_STARTED
                        for row in reversed(rows):
                            if row.get('event_type') == 'LIVE_SESSION_STARTED':
                                session_ts = row.get('ts_utc', '')[:16]
                                try:
                                    payload_str = row.get('payload', '{}')
                                    if payload_str:
                                        payload_data = json.loads(payload_str)
                                        session_equity = float(payload_data.get('equity', equity))
                                        # Calculate DD from session start
                                        if session_equity > 0 and equity > 0:
                                            dd_pct = max(0.0, (session_equity - equity) / session_equity * 100.0)
                                except Exception:
                                    pass
                                break
                except Exception:
                    pass
            
            # Format response per OPS/UX spec 3.3
            risk_pct_str = "Risk: N/A"
            # Try to get risk from config if available
            try:
                with open('config.yaml', 'r') as f:
                    cfg = yaml.safe_load(f)
                    risk_pct = cfg.get('risk', {}).get('base_risk_pct', 0.0)
                    risk_pct_str = f"Risk: {risk_pct:.1f}%"
            except Exception:
                pass
            
            lines = [
                status_icon,
                f"mode: {mode}",
                f"run_id: {run_id}",
                f"symbols: {', '.join(symbols) if symbols else 'N/A'}",
                "",
                f"Equity: {equity:.2f} USDT",
                f"Free margin: {free_margin:.2f} USDT",
                risk_pct_str,
                f"DD: {dd_pct:.1f}%",
                "",
                f"Uptime: {uptime_str}" if uptime_str else "Uptime: unknown",
                f"Last snapshot: {last_snapshot_ts}" if last_snapshot_ts else "Last snapshot: never",
                f"Position: {position_status}",
            ]
            
            return "\n".join([line for line in lines if line])  # Filter empty lines
        except Exception as e:
            return f"⚪ Error reading run state: {str(e)}"

    # =========================
    # Handlers
    # =========================

    @dp.message(F.text == "/id")
    async def cmd_id(msg: Message):
        await msg.answer(f"chat_id = {msg.chat.id}")

    def mode_keyboard():
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="MODE: NORMAL", callback_data="mode:NORMAL")],
            [InlineKeyboardButton(text="MODE: AGGRO", callback_data="mode:AGGRO")],
        ])
        return kb

    def mode_summary_text() -> str:
        m_active = current_trade_mode()
        cfg_mode = current_mode_cfg()
        eq = float(ui_state.get("aggro_equity", 0.0) or 0.0)
        peak = float(ui_state.get("aggro_peak_equity", eq) or eq)
        dd_pct = (peak - eq) / peak * 100.0 if peak > 0 else 0.0
        return "\n".join([
            f"Mode: {m_active}",
            f"Risk % per trade: {cfg_mode.get('risk_per_trade_pct', '?')}",
            f"Max DD from peak: {cfg_mode.get('max_dd_from_peak_pct', '?')}%",
            f"Max SL streak: {cfg_mode.get('max_consecutive_sl', '?')}",
            f"Max trades: {cfg_mode.get('max_trades_total', '?')}",
            f"AGGRO counters: sl_streak={ui_state.get('aggro_sl_streak',0)} trades_total={ui_state.get('aggro_trades_total',0)} eq={eq:.2f} peak={peak:.2f} dd={dd_pct:.2f}%",
        ])

    @dp.message(Command("mode"))
    async def cmd_mode(msg: Message):
        await msg.answer(mode_summary_text(), reply_markup=mode_keyboard())

    @dp.message(Command("config"))
    async def cmd_config(msg: Message):
        await msg.answer(config_summary_text())

    def proof_status_text() -> str:
        if not proof_enabled:
            return "Proof mode disabled"
        elapsed = time.time() - proof_start_ts
        remaining = max(0.0, proof_duration_hours * 3600 - elapsed)
        return "\n".join(
            [
                f"run_id={proof_run_id}",
                f"started_at={datetime.fromtimestamp(proof_start_ts, tz=timezone.utc).isoformat()}",
                f"elapsed={elapsed/3600:.2f}h",
                f"remaining={remaining/3600:.2f}h",
                f"completed={proof_completed}",
                f"after_action={proof_after_action}",
            ]
        )

    @dp.message(Command("proof"))
    async def cmd_proof(msg: Message):
        await msg.answer(proof_status_text())

    @dp.message(Command("version"))
    async def cmd_version(msg: Message):
        await msg.answer(
            f"app_sha1={app_sha_short}\n"
            f"build_id={build_id}\n"
            f"cfg_sha1={cfg_sha_short}\n"
            f"cfg_path={cfg_fp['path']}\n"
            f"pid={os.getpid()}"
        )

    @dp.callback_query(F.data.startswith("mode:"))
    async def on_mode_callback(cb: CallbackQuery):
        try:
            await cb.answer()
        except Exception:
            pass
        req = str(cb.data.split(":", 1)[1]).upper() if cb.data else ""
        uid = getattr(cb.from_user, "id", 0) or 0
        ok = True
        reason = ""

        if not req or req not in trade_modes:
            ok, reason = False, "Unknown mode"
        elif req == "AGGRO":
            if mode != "PAPER":
                ok, reason = False, "AGGRO allowed only in PAPER"
            elif ui_state.get("global_pause"):
                ok, reason = False, "Global pause active"
            elif risk_engine.should_pause():
                ok, reason = False, "Risk paused"
            elif trade.has_open():
                ok, reason = False, "Trade open"
        if ok:
            ok, reason = set_trade_mode(req, actor="user", reason="ui_mode")
            if not ok:
                reason = reason or "Mode switch failed"
        log_ui(ui_actions_path, "MODE_SWITCH", None, ok, reason if reason else f"{req}", user_id=uid)
        text = reason if not ok else f"Mode set to {req}"
        try:
            await cb.message.edit_text(mode_summary_text(), reply_markup=mode_keyboard())
        except Exception:
            await cb.message.answer(mode_summary_text())
        if not ok:
            await cb.message.answer(f"❌ {text}")
    @dp.message(Command("help"))
    async def cmd_help(msg: Message):
        await msg.answer(HELP_TEXT, reply_markup=help_keyboard(symbols))

    @dp.message(F.text == "/start")
    async def cmd_start(msg: Message):
        await msg.answer(HELP_TEXT, reply_markup=help_keyboard(symbols))

    @dp.message(Command("pause"))
    async def cmd_pause(msg: Message):
        res = await handle_ui_command("GLOBAL_PAUSE", None, getattr(msg.from_user, "id", 0))
        await msg.answer(res.reason if res.ok else f"Error: {res.reason}")

    @dp.message(Command("resume"))
    async def cmd_resume(msg: Message):
        res = await handle_ui_command("GLOBAL_RESUME", None, getattr(msg.from_user, "id", 0))
        await msg.answer(res.reason if res.ok else f"Error: {res.reason}")

    @dp.message(Command("state"))
    async def cmd_state(msg: Message):
        """Show active run state summary."""
        state_text = get_active_run_state()
        await msg.answer(state_text)

    @dp.message(Command("plan_open"))
    async def cmd_plan_open(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return
        pending = pending_plan_for(symbol)
        decision_id = pending.get("decision_id") if pending else None
        res = await handle_ui_command("CONFIRM_OPEN", symbol, getattr(msg.from_user, "id", 0), decision_id, None)
        await msg.answer(res.reason if res.ok else f"Error: {res.reason}")

    @dp.message(Command("watch"))
    async def cmd_watch(msg: Message):
        parts = (msg.text or "").split()
        target_symbol = None
        toggle = None
        if len(parts) >= 2:
            if parts[1].upper() in {"ON", "OFF"}:
                toggle = parts[1].upper()
            else:
                target_symbol = parts[1].upper()
        if len(parts) >= 3:
            toggle = parts[2].upper()

        if target_symbol and target_symbol not in symbols:
            await msg.answer(f"Unknown symbol: {target_symbol}\nAvailable: {', '.join(symbols)}")
            return

        if toggle in {"ON", "OFF"}:
            flag = toggle == "ON"
            if target_symbol:
                ui_state["watch_symbols"][target_symbol] = flag
            else:
                ui_state["watch_global"] = flag
            save_ui_state(ui_state_path, ui_state)

        sym_status = ", ".join([f"{s}:{'on' if watch_enabled_for(s) else 'off'}" for s in symbols])
        await msg.answer(
            f"WATCH GLOBAL: {'on' if ui_state.get('watch_global') else 'off'}\n"
            f"WATCH SYMBOLS: {sym_status}"
        )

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
        text = await render_state_for(symbol)
        flags = symbol_ui_flags(symbol)
        pending = pending_plan_for(symbol)
        live_active = live_plan_active(symbol)
        kb = state_keyboard(
            symbol=symbol,
            global_pause=ui_state.get("global_pause", False),
            global_killed=ui_state.get("global_kill", False),
            live_armed=ui_state.get("live_armed", live_armed),
            symbol_paused=flags.get("paused", False),
            symbol_killed=flags.get("killed", False),
            has_open_trade=trade.has_open() and trade.symbol == symbol,
            has_plan=bool(pending or last_ready_plan.get(symbol) or (trade.has_planned() and trade.symbol == symbol)),
            pending_decision_id=(pending.get("decision_id") if pending else ""),
            has_live_plan=live_active,
            allow_rehydrate=trade.has_open() and trade.symbol == symbol and fsm_by_symbol[symbol].state != ProjectState.IN_TRADE,
            mode=mode,
            watch_enabled=watch_enabled_for(symbol),
        )
        await msg.answer(text, reply_markup=kb)

    @dp.message(F.text.startswith("/debug"))
    async def cmd_debug(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return
        await msg.answer(await render_debug_for(symbol))

    @dp.message(F.text.startswith("/last"))
    async def cmd_last(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return
        await msg.answer(render_last_for(symbol))

    @dp.message(F.text.startswith("/levels"))
    async def cmd_levels(msg: Message):
        symbol, err = parse_symbol_from_text(msg.text)
        if err:
            await msg.answer(err)
            return

        v = await build_user_view(symbol)
        if not v["trade_ok"]:
            await msg.answer("TRADE_OK is false.")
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
            try:
                await cb.answer()
            except Exception:
                pass
            if cb.message:
                await cb.message.answer(f"Unknown symbol: {symbol}\nAvailable: {', '.join(symbols)}")
            return

        try:
            await cb.answer()
        except Exception:
            # Ignore stale/old query errors
            pass

        if not cb.message:
            return

        if mode_btn == "state":
            text = await render_state_for(symbol)
            flags = symbol_ui_flags(symbol)
            sym_killed = flags.get("killed", False)
            pending = pending_plan_for(symbol)
            live_active = live_plan_active(symbol)
            kb = state_keyboard(
                symbol=symbol,
                global_pause=ui_state.get("global_pause", False),
                global_killed=ui_state.get("global_kill", False),
                live_armed=ui_state.get("live_armed", live_armed),
                symbol_paused=flags.get("paused", False),
                symbol_killed=sym_killed,
                has_open_trade=trade.has_open() and trade.symbol == symbol,
                has_plan=bool(pending or last_ready_plan.get(symbol) or (trade.has_planned() and trade.symbol == symbol)),
                pending_decision_id=(pending.get("decision_id") if pending else ""),
                has_live_plan=live_active,
                allow_rehydrate=trade.has_open() and trade.symbol == symbol and fsm_by_symbol[symbol].state != ProjectState.IN_TRADE,
                mode=mode,
                watch_enabled=watch_enabled_for(symbol),
            )
            await cb.message.answer(text, reply_markup=kb)
        else:
            await cb.message.answer(await render_debug_for(symbol))

    @dp.callback_query(lambda c: c.data and c.data.startswith("ui:"))
    async def on_ui_button(cb: CallbackQuery):
        data = cb.data or ""
        parts = data.split(":")
        action_id = data  # full callback as idempotency key
        if len(parts) < 3:
            try:
                await cb.answer()
            except Exception:
                pass
            await bot.send_message(chat_id=chat_id, text=f"BAD CALLBACK: {data}")
            return
        _, symbol, action = parts[0], parts[1], parts[2]
        decision_id = None
        if len(parts) == 5:
            decision_id = parts[3]
        elif len(parts) > 5:
            decision_id = parts[3]
        raw_action = action.upper()
        try:
            await cb.answer()
        except Exception:
            pass
        def snap(sym: str):
            flags = symbol_ui_flags(sym)
            watch_flag = watch_enabled_for(sym)
            return {
                "global": "KILLED" if ui_state.get("global_kill") else ("PAUSED" if ui_state.get("global_pause") else "OK"),
                "symbol": "KILLED" if flags.get("killed") else ("PAUSED" if flags.get("paused") else "OK"),
                "armed": ui_state.get("live_armed", live_armed),
                "watch": "ON" if watch_flag else "OFF",
            }
        before = snap(symbol) if symbol else {}
        res = await handle_ui_command(raw_action, symbol, getattr(cb.from_user, "id", 0), decision_id, action_id)
        after = snap(symbol) if symbol else {}

        diffs = []
        for k in ["global", "symbol", "armed", "watch"]:
            if before and before.get(k) != after.get(k):
                diffs.append(f"{k.upper()} {before.get(k)} -> {after.get(k)}")
        if not diffs and before:
            diffs.append("no state change")

        if not res.ok:
            ack = "❌ Error"
        elif res.executed_action == "NOOP":
            ack = "ℹ️ No change"
        else:
            ack = "✅ Applied"
        diff_text = "; ".join(diffs) if diffs else ""
        ack_line = f"{ack} {raw_action} (raw={raw_action}): {res.reason or ''}".strip()
        if diff_text:
            ack_line = f"{ack_line} | {diff_text}"

        if cb.message and symbol:
            text = await render_state_for(symbol)
            flags = symbol_ui_flags(symbol)
            sym_killed = flags.get("killed", False)
            pending = pending_plan_for(symbol)
            live_active = live_plan_active(symbol)
            kb = state_keyboard(
                symbol=symbol,
                global_pause=ui_state.get("global_pause", False),
                global_killed=ui_state.get("global_kill", False),
                live_armed=ui_state.get("live_armed", live_armed),
                symbol_paused=flags.get("paused", False),
                symbol_killed=sym_killed,
                has_open_trade=trade.has_open() and trade.symbol == symbol,
                has_plan=bool(pending or last_ready_plan.get(symbol) or (trade.has_planned() and trade.symbol == symbol)),
                pending_decision_id=(pending.get("decision_id") if pending else ""),
                has_live_plan=live_active,
                allow_rehydrate=trade.has_open() and trade.symbol == symbol and fsm_by_symbol[symbol].state != ProjectState.IN_TRADE,
                mode=mode,
                watch_enabled=watch_enabled_for(symbol),
            )
            await cb.message.answer(f"{ack_line}\n\n{text}", reply_markup=kb)
        elif cb.message:
            await cb.message.answer(ack_line)
        else:
            await bot.send_message(chat_id=chat_id, text=ack_line)

    @dp.message(F.text)
    async def fallback(msg: Message):
        await msg.answer(HELP_TEXT, reply_markup=help_keyboard(symbols))

    # Heartbeat for DRY-RUN in LIVE mode
    heartbeat_instance = None
    if proof_enabled:
        base_dir = Path(__file__).resolve().parent
        runtime_dir = base_dir / "runtime"
        logs_dir = base_dir / "logs"
        runtime_dir.mkdir(exist_ok=True)
        logs_dir.mkdir(exist_ok=True)
        heartbeat_file = runtime_dir / "heartbeat.json"
        heartbeat_csv = logs_dir / "heartbeat_log.csv"
        events_csv = logs_dir / "events_unified.csv"
        print(f"PATHS runtime={runtime_dir} logs={logs_dir} heartbeat_csv={heartbeat_csv} events_unified={events_csv}")
        events_csv.touch(exist_ok=True)
        heartbeat_instance = Heartbeat(str(heartbeat_file), interval=5)
        heartbeat_instance.update_payload(
            mode=mode,
            armed=runtime_armed,
            dry_run=runtime_dry_run,
            execution_enabled=runtime_armed and not runtime_dry_run,
            config_hash=cfg_fp['sha1'],
            symbol=symbols[0] if symbols else 'BTCUSDT',
            policy_count=1,
            open_positions=0,
            risk_pct=1.0,
            dd_pct=0.0
        )
        heartbeat_instance.start()

    # =========================
    # Loops
    # =========================

    async def engine_loop():
        nonlocal chat_id, pause_reason, global_pause_until, last_tick_ts
        nonlocal runner_tick_count, runner_tick_error_count, runner_mismatch_count
        nonlocal runner_idempotent_noop_count, runner_open_executed_count, runner_dedupe_violations, runner_phantom_trades

        while True:
            try:
                last_tick_ts = time.time()

                # MAX TIME IN TRADE => EDGE LOST
                if trade.has_open() and time_rules.trade_expired(trade.opened_at_utc) and chat_id != 0:
                    key = f"EDGE_LOST|TIME_MAX|{trade.decision_id}"
                    if edge_lost_dedupe["key"] != key:
                        sym = trade.symbol or ""
                        fsm = fsm_by_symbol.get(sym)
                        prev_state = fsm.state if fsm else ProjectState.IN_TRADE
                        msg = (
                            f"{sym}\n"
                            f"FSM: {prev_state.value} (unchanged)\n"
                            "ACTION: DO NOTHING\n"
                            "EDGE LOST — EXIT IMMEDIATELY\n"
                            "Reason: MAX_TIME_IN_TRADE"
                        )
                        await send_text(bot, chat_id, msg)
                        edge_lost_dedupe["key"] = key

                for s in symbols:
                    runner_result = None
                    # auto-resume after pauses
                    if ui_state.get("global_pause") and pause_reason == "exchange_errors" and global_pause_until and time.time() >= global_pause_until:
                        ui_state["global_pause"] = False
                        pause_reason = ""
                        global_pause_until = None
                        persist_ui_state()
                        log_exec_simple(s, "AUTO_RESUME_AFTER_EXCHANGE_PAUSE", reason="exchange_pause_elapsed")
                        await emit_alert("AUTO_RESUME_AFTER_EXCHANGE_PAUSE", "AUTO_RESUME_AFTER_EXCHANGE_PAUSE")
                    if ui_state.get("global_pause") and ui_state.get("audit_reason") == "expectancy_decay":
                        apu = ui_state.get("audit_pause_until")
                        if apu and time.time() >= apu:
                            ui_state["global_pause"] = False
                            ui_state["audit_pause_until"] = None
                            ui_state["audit_reason"] = None
                            persist_ui_state()
                            log_exec_simple(s, "AUTO_RESUME_AFTER_AUDIT_PAUSE", reason="audit_pause_elapsed")
                            await emit_alert("AUTO_RESUME_AFTER_AUDIT_PAUSE", "AUTO_RESUME_AFTER_AUDIT_PAUSE")

                    hdf = fetch_ohlcv_df(ex, s, htf, limit)
                    mdf = fetch_ohlcv_df(ex, s, mtf, limit)
                    ldf = fetch_ohlcv_df(ex, s, ltf, limit)

                    # expire live plan if needed
                    live_plan_active(s)

                    der, _ = await get_derivs_for(s)

                    # vNext evaluated each loop for logging
                    await eval_vnext(s, hdf, mdf, ldf, der)

                    # v1 gate-classifier logic (unchanged)
                    out_gate = classify_state(hdf, mdf, deriv=der)
                    state, conf, conf_base, hfeat, _mfeat = unpack_state_out(out_gate)

                    lfeat = compute_exec_feats(hdf, ldf)
                    if lfeat is None:
                        gate_is_open = False
                        entry_raw = "DO NOTHING"
                    else:
                        entry_raw = entry_status(state, hfeat, lfeat, last_lfeat_exec.get(s))
                        last_lfeat_exec[s] = lfeat
                        gate_is_open = gate_ok(state, int(conf))

                    prev_fsm, now_fsm = fsm_tick_for_symbol(s, gate_is_open, entry_raw)

                    # READY lifetime
                    if entry_raw == "READY":
                        if not ready_since_utc[s]:
                            ready_since_utc[s] = utc_iso()
                        if time_rules.ready_expired(ready_since_utc[s]):
                            entry_raw = "WAIT"
                            ready_since_utc[s] = ""
                            prev_fsm, now_fsm = fsm_tick_for_symbol(s, gate_is_open, entry_raw)
                    else:
                        ready_since_utc[s] = ""

                    # Build PLAN + Decision Log on READY
                    rr = None
                    plan = None
                    if entry_raw == "READY" and gate_is_open:
                        try:
                            plan = build_ready_plan(s, state, int(conf), ldf)
                            rr = float(plan.get("rr", 0.0) or 0.0)
                        except Exception:
                            plan = None

                    block_reasons = compute_block_reasons(
                        fsm_state=now_fsm,
                        state=state,
                        conf_final=conf,
                        conf_base=conf_base,
                        entry_raw=entry_raw,
                        rr=rr,
                        symbol=s,
                        ui_state=ui_state,
                        risk_block_reason=(plan.get("risk_block_reason") if plan else ""),
                    )
                    trade_ok = trade_ok_from_reasons(block_reasons)
                    if block_reasons:
                        emit_unified_event(
                            {
                                "ts_utc": utc_iso(),
                                "run_id": RUNTIME_RUN_ID,
                                "symbol": s,
                                "decision_id": plan.get("decision_id") if plan else "",
                                "action_id": "",
                                "event_type": "BLOCKED",
                                "side": plan.get("side") if plan else "",
                                "price": "",
                                "qty": "",
                                "r_multiple": "",
                                "equity": "",
                                "confidence_final": int(conf),
                                "market_state": getattr(state, "value", state),
                                "fsm_state": getattr(now_fsm, "value", now_fsm),
                                "reason": ";".join(block_reasons),
                                "source": mode.lower(),
                            }
                        )
                    if proof_enabled:
                        reason_key = ";".join(block_reasons) if block_reasons else "NONE"
                        if last_blocker_key.get(s) != reason_key:
                            append_proof_event(s, "BLOCKED", "", "", reason_key)
                            last_blocker_key[s] = reason_key
                    entry_view = user_entry_view(gate_is_open, entry_raw, trade_ok)
                    # Runner compute-only snapshot
                    if runner_enabled and runner_instance:
                        runner_tick_count += 1
                        try:
                            plan_hash_val = ""
                            if plan:
                                plan_hash_val = hashlib.sha1(
                                    f"{plan.get('side')}|{plan.get('entry_price')}|{plan.get('sl_price')}|{plan.get('tp1_price')}|{plan.get('tp2_price')}".encode(
                                        "utf-8"
                                    )
                                ).hexdigest()[:8]
                            runner_result = runner_instance.tick(
                                s,
                                {
                                    "ts_utc": utc_iso(),
                                    "decision_id": plan.get("decision_id") if plan else "",
                                    "decision_action": entry_view,
                                    "trade_ok": trade_ok,
                                    "block_reasons": block_reasons,
                                    "blocked_by": "",  # unchanged for now
                                    "plan": plan,
                                    "plan_hash": plan_hash_val,
                                },
                            )
                            bar_key = ""
                            if plan and plan.get("bar_ts_utc"):
                                bar_key = str(plan.get("bar_ts_utc"))
                            elif plan and plan.get("ts_utc"):
                                bar_key = str(plan.get("ts_utc"))
                            else:
                                bar_key = utc_iso()
                            cur_decision = runner_result.get("decision_id") or (plan.get("decision_id") if plan else "")
                            cur_action = runner_result.get("executed_action") or runner_result.get("decision_action") or entry_view
                            prev = runner_last_action.get(s, {}).get(bar_key)
                            if prev and prev[0] == cur_decision and prev[1] != cur_action:
                                runner_mismatch_count += 1
                                log_exec_simple(s, "RUNNER_MISMATCH", reason="decision_action_changed", ok=False)
                            runner_last_action.setdefault(s, {})[bar_key] = (cur_decision, cur_action)
                            # mismatch compare
                            mismatch_reason = ""
                            if entry_view != runner_result.get("decision_action"):
                                mismatch_reason += f"decision_action old={entry_view} new={runner_result.get('decision_action')};"
                            if bool(trade_ok) != bool(runner_result.get("trade_ok")):
                                mismatch_reason += f"trade_ok old={trade_ok} new={runner_result.get('trade_ok')};"
                            if plan_hash_val and runner_result.get("plan_hash") and plan_hash_val != runner_result.get("plan_hash"):
                                mismatch_reason += f"plan_hash old={plan_hash_val} new={runner_result.get('plan_hash')};"
                            if mismatch_reason:
                                now_ts = time.time()
                                last_ts = runner_mismatch_dedupe.get(s, 0.0)
                                if now_ts - last_ts >= 60.0:
                                    runner_mismatch_dedupe[s] = now_ts
                                    log_exec_simple(s, "RUNNER_MISMATCH", reason=mismatch_reason, ok=False)
                            write_runner_proof_snapshot()
                        except Exception as e:
                            runner_tick_error_count += 1
                            log_exec_simple(s, "RUNNER_TICK_ERROR", reason=str(e), ok=False)
                            write_runner_proof_snapshot()

                    if entry_view == "READY" and trade_ok and plan:
                        last_ready_plan[s] = dict(plan)

                        did = str(plan["decision_id"])
                        if did not in decision_ids:
                            decision_ids.add(did)
                            append_csv_row(
                                decision_log_path,
                                decision_header,
                                [
                                    utc_iso(),
                                    did,
                                    s,
                                    htf,
                                    mtf,
                                    ltf,
                                    current_trade_mode(),
                                    str(getattr(state, "value", state)),
                                    str(plan.get("side", "")),
                                    int(conf),
                                    safe_float(plan.get("entry_price", 0.0)),
                                    safe_float(plan.get("sl_price", 0.0)),
                                    safe_float(plan.get("tp1_price", 0.0)),
                                    safe_float(plan.get("tp2_price", 0.0)),
                                    safe_float(plan.get("rr", 0.0)),
                                    safe_float(plan.get("risk_pct", 0.0)),
                                    safe_float(plan.get("position_size", 0.0)),
                                    RUNTIME_RUN_ID,
                                    "",  # regime_v2
                                    "PLAN" if entry_view == "READY" else "NO_TRADE",
                                    hashlib.sha1(
                                        f"{plan.get('side')}|{plan.get('entry_price')}|{plan.get('sl_price')}|{plan.get('tp1_price')}|{plan.get('tp2_price')}".encode(
                                            "utf-8"
                                        )
                                    ).hexdigest()[:8]
                                    if plan
                                    else "",
                                    "",  # policy_id
                                    int(conf_base),
                                    int(conf),
                                    safe_float(plan.get("dd_current", 0.0)),
                                    int(plan.get("risk_tier", -1)),
                                ],
                            )
                            outcome_tracker.register_decision(did)

                        # Cache pending plan for confirm-flow (PAPER)
                        pending_existing = pending_plan_for(s)
                        if (not pending_existing) or pending_existing.get("decision_id") != did:
                            plan_with_regime = dict(plan)
                            plan_with_regime["ms_htf_gate"] = str(getattr(state, "value", state))
                            plan_with_regime["ms_mtf_gate"] = str(getattr(state, "value", state))
                            ready_sig = compute_ready_signature(
                                {
                                    "decision_id": did,
                                    "fsm_state": getattr(now_fsm, "value", now_fsm),
                                    "ms_htf_gate": plan_with_regime["ms_htf_gate"],
                                    "ms_mtf_gate": plan_with_regime["ms_mtf_gate"],
                                    "conf_bucket": int(conf),
                                }
                            )
                            set_pending_plan(s, plan_with_regime, ready_sig)
                        else:
                            pending_existing["created_ts"] = utc_iso()
                            persist_ui_state()

                    # LIVE dry-run WOULD_OPEN
                    if mode == "LIVE" and ui_state.get("live_armed", live_armed) and live_confirm_only:
                        if entry_view == "READY" and trade_ok and plan:
                            lp = live_plan_for(s)
                            now_ts = time.time()
                            same_plan = lp and lp.get("decision_id") == did and not (float(lp.get("expires_ts", 0) or 0) and now_ts > float(lp.get("expires_ts", 0) or 0))
                            if not same_plan and now_ts - last_live_would_ts.get(s, 0) >= live_would_cooldown_sec:
                                if lp and float(lp.get("expires_ts", 0) or 0) and now_ts > float(lp.get("expires_ts", 0) or 0):
                                    expire_live_plan(s, reason="ttl_expired_before_would")
                                ttl = now_ts + live_plan_ttl_sec
                                live_plan = {
                                    "decision_id": did,
                                    "created_ts": now_ts,
                                    "expires_ts": ttl,
                                    "plan": {
                                        "side": plan.get("side"),
                                        "entry_price": plan.get("entry_price"),
                                        "sl_price": plan.get("sl_price"),
                                        "tp1_price": plan.get("tp1_price"),
                                        "tp2_price": plan.get("tp2_price"),
                                        "rr": plan.get("rr"),
                                    },
                                    "reason": "READY gates ok",
                                }
                                set_live_plan(s, live_plan)
                                last_live_would_ts[s] = now_ts
                                append_execution_log(
                                    execution_log_path,
                                    {
                                        "ts_utc": utc_iso(),
                                        "symbol": s,
                                        "action_id": "",
                                        "decision_id": did,
                                        "command": "WOULD_OPEN_LIVE",
                                        "executed_action": "WOULD_OPEN_LIVE",
                                        "trade_mode_active": current_trade_mode(),
                                        "ok": "1",
                                        "reason": "WOULD_OPEN_LIVE",
                                        "user_id": 0,
                                        "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                        "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                        "trade_state_before": getattr(trade.state, "value", trade.state),
                                        "trade_state_after": getattr(trade.state, "value", trade.state),
                                        "pending_before_status": "",
                                        "pending_after_status": "PENDING",
                                    },
                                )
                                plan_txt = (
                                    f"side: {plan.get('side')} rr: {plan.get('rr')}\n"
                                    f"entry: {plan.get('entry_price')} sl: {plan.get('sl_price')} tp1: {plan.get('tp1_price')} tp2: {plan.get('tp2_price')}"
                                )
                                flags = symbol_ui_flags(s)
                                sym_killed = flags.get("killed", False)
                                pending = pending_plan_for(s)
                                live_active = live_plan_active(s)
                                kb = state_keyboard(
                                    symbol=s,
                                    global_pause=ui_state.get("global_pause", False),
                                    global_killed=ui_state.get("global_kill", False),
                                    live_armed=ui_state.get("live_armed", live_armed),
                                    symbol_paused=flags.get("paused", False),
                                    symbol_killed=sym_killed,
                                    has_open_trade=trade.has_open() and trade.symbol == s,
                                    has_plan=bool(pending or last_ready_plan.get(s) or (trade.has_planned() and trade.symbol == s)),
                                    pending_decision_id=(pending.get("decision_id") if pending else ""),
                                    has_live_plan=live_active,
                                    allow_rehydrate=trade.has_open() and trade.symbol == s and fsm_by_symbol[s].state != ProjectState.IN_TRADE,
                                    mode=mode,
                                    watch_enabled=watch_enabled_for(s),
                                )
                                await send_text(bot, chat_id, f"🚨 WOULD_OPEN_LIVE {s}\n{plan_txt}", reply_markup=kb)

                    # LIVE_AUTO open flow (real execution)
                    if mode == "LIVE_AUTO" and live_auto_enabled and ui_state.get("live_armed", live_armed):
                        flags = symbol_ui_flags(s)
                        if not flags.get("killed") and not flags.get("paused") and not ui_state.get("global_pause") and not ui_state.get("global_kill"):
                            if not trade.has_open():
                                now_ts = time.time()
                                if now_ts - last_live_open_ts.get(s, 0) >= min_seconds_between_opens:
                                    if trade_ok and plan and adapter is not None:
                                        did = str(plan.get("decision_id", ""))
                                        side_plan = str(plan.get("side", "")).upper()
                                        if live_dry_run:
                                            append_execution_log(
                                                execution_log_path,
                                                {
                                                    "ts_utc": utc_iso(),
                                                    "symbol": s,
                                                    "action_id": "",
                                                    "decision_id": did,
                                                    "command": "WOULD_OPEN_LIVE",
                                                    "executed_action": "WOULD_OPEN_LIVE",
                                                    "trade_mode_active": current_trade_mode(),
                                                    "ok": "1",
                                                    "reason": "dry_run",
                                                    "user_id": 0,
                                                    "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                    "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                    "trade_state_before": getattr(trade.state, "value", trade.state),
                                                    "trade_state_after": getattr(trade.state, "value", trade.state),
                                                    "pending_before_status": "",
                                                    "pending_after_status": "",
                                                    "run_id": RUNTIME_RUN_ID,
                                                    "mode": RUNTIME_MODE,
                                                    "dry_run": RUNTIME_DRY_RUN,
                                                },
                                            )
                                            emit_unified_event(
                                                {
                                                    "ts_utc": utc_iso(),
                                                    "run_id": RUNTIME_RUN_ID,
                                                    "symbol": s,
                                                    "decision_id": did,
                                                    "action_id": "",
                                                    "event_type": "WOULD_OPEN",
                                                    "side": side_plan,
                                                    "price": plan.get("entry_price", ""),
                                                    "qty": plan.get("position_size", ""),
                                                    "r_multiple": "",
                                                    "equity": "",
                                                    "confidence_final": int(conf),
                                                    "market_state": getattr(state, "value", state),
                                                    "fsm_state": getattr(now_fsm, "value", now_fsm),
                                                    "reason": "dry_run",
                                                    "source": mode.lower(),
                                                }
                                            )
                                            append_proof_event(s, "WOULD_OPEN_LIVE", did, "dry_run", "dry_run")
                                            continue
                                        # one-position check from exchange
                                        try:
                                            pos_check = await call_exchange(s, "fetch_position", adapter.fetch_position, s)
                                            if pos_check and abs(float(pos_check.get("contracts") or 0)) > 0:
                                                log_exec_simple(s, "BLOCK_OPEN_ALREADY_HAS_POS", reason="exchange_position_present")
                                                if not trade.has_open():
                                                    trade.symbol = s
                                                    trade.side = side_plan or trade.side or ("LONG" if (pos_check.get("side") or "").upper() == "LONG" else "SHORT")
                                                    trade.entry_price = float(pos_check.get("entry_price") or 0.0)
                                                    trade.decision_id = did or trade.decision_id or f"rehydrate|{s}|{int(time.time())}"
                                                    trade.open()
                                                    save_trade_state(trade_state_path, trade)
                                                    fsm_by_symbol[s].state = ProjectState.IN_TRADE
                                                continue
                                        except Exception:
                                            pass
                                        order_key = make_order_key(s, did, side_plan, "OPEN")
                                        if trade.has_order(order_key):
                                            append_execution_log(
                                                execution_log_path,
                                                {
                                                    "ts_utc": utc_iso(),
                                                    "symbol": s,
                                                    "action_id": "",
                                                    "decision_id": did,
                                                    "command": "LIVE_OPEN_DEDUP",
                                                    "executed_action": "LIVE_OPEN_DEDUP",
                                                    "trade_mode_active": current_trade_mode(),
                                                    "ok": "1",
                                                    "reason": "dedupe",
                                                    "user_id": 0,
                                                    "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                    "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                    "trade_state_before": getattr(trade.state, "value", trade.state),
                                                    "trade_state_after": getattr(trade.state, "value", trade.state),
                                                    "pending_before_status": "",
                                                    "pending_after_status": "",
                                                },
                                            )
                                        else:
                                            amt = float(plan.get("position_size") or 0.0)
                                            if amt > 0:
                                                side_ex = "buy" if side_plan == "LONG" else "sell"
                                                try:
                                                    o = await call_exchange(
                                                        s,
                                                        "create_order",
                                                        adapter.create_order,
                                                        s,
                                                        side=side_ex,
                                                        amount=amt,
                                                        order_type=order_type_live,
                                                        reduce_only=False,
                                                    )
                                                    trade.register_order(order_key, o.get("id", ""), "OPEN", o.get("status", "SENT"))
                                                    append_execution_log(
                                                        execution_log_path,
                                                        {
                                                            "ts_utc": utc_iso(),
                                                            "symbol": s,
                                                            "action_id": "",
                                                            "decision_id": did,
                                                            "command": "LIVE_OPEN_SENT",
                                                            "executed_action": "LIVE_OPEN_SENT",
                                                            "trade_mode_active": current_trade_mode(),
                                                            "ok": "1",
                                                            "reason": o.get("status", ""),
                                                            "user_id": 0,
                                                            "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                            "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                            "trade_state_before": getattr(trade.state, "value", trade.state),
                                                            "trade_state_after": getattr(trade.state, "value", trade.state),
                                                            "pending_before_status": "",
                                                            "pending_after_status": "",
                                                        },
                                                    )
                                                    fill_res = await wait_order_fill(s, o.get("id"), partial_fill_open_seconds)
                                                    filled = float(fill_res.get("filled", 0))
                                                    avg_px = float(fill_res.get("avg_price", 0))
                                                    if filled > 0 and avg_px > 0:
                                                        filled_pct = filled / max(amt, 1e-9)
                                                        if filled_pct >= partial_fill_min_filled_pct:
                                                            trade.mark_order_terminal(order_key, fill_res.get("status", "FILLED" if filled_pct >= 1 else "PARTIAL"))
                                                            trade.symbol = s
                                                            trade.side = side_plan
                                                            trade.entry_price = avg_px
                                                            trade.sl = float(plan.get("sl_price") or 0.0)
                                                            trade.tp1 = float(plan.get("tp1_price") or 0.0)
                                                            trade.tp2 = float(plan.get("tp2_price") or 0.0)
                                                            trade.decision_id = did
                                                            trade.last_executed_decision_id = did
                                                            trade.open()
                                                            save_trade_state(trade_state_path, trade)
                                                            exposure.set_open(trade.symbol, trade.side)
                                                            fsm_by_symbol[s].state = ProjectState.IN_TRADE
                                                            last_live_open_ts[s] = now_ts
                                                            mark_executed_open(s, did, action_id="", ts_utc=utc_iso())
                                                            action_log = "LIVE_OPEN_FILLED" if filled_pct >= 1 else "LIVE_OPEN_PARTIAL_OK"
                                                            append_execution_log(
                                                                execution_log_path,
                                                                {
                                                                    "ts_utc": utc_iso(),
                                                                    "symbol": s,
                                                                    "action_id": "",
                                                                    "decision_id": did,
                                                                    "command": action_log,
                                                                    "executed_action": action_log,
                                                                    "trade_mode_active": current_trade_mode(),
                                                                    "ok": "1",
                                                                    "reason": f"filled={filled_pct:.2f}",
                                                                    "user_id": 0,
                                                                    "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                                    "fsm_state_after": ProjectState.IN_TRADE.value,
                                                                    "trade_state_before": "",
                                                                    "trade_state_after": getattr(trade.state, "value", trade.state),
                                                                    "pending_before_status": "",
                                                                    "pending_after_status": "",
                                                                    "run_id": RUNTIME_RUN_ID,
                                                                    "mode": RUNTIME_MODE,
                                                                    "dry_run": RUNTIME_DRY_RUN,
                                                                },
                                                            )
                                                            asyncio.create_task(emit_event("TRADE_OPEN", symbol=s, decision_id=did, outcome_type="LIVE"))
                                                            if unified_events_enabled:
                                                                emit_unified_event(
                                                                    {
                                                                        "ts_utc": utc_iso(),
                                                                        "run_id": RUNTIME_RUN_ID,
                                                                        "symbol": s,
                                                                        "decision_id": did,
                                                                        "action_id": "",
                                                                        "event_type": "OPEN_EXECUTED",
                                                                        "side": trade.side,
                                                                        "price": trade.entry_price,
                                                                        "qty": plan.get("position_size", ""),
                                                                        "r_multiple": "",
                                                                        "equity": "",
                                                                        "confidence_final": int(conf),
                                                                        "market_state": getattr(state, "value", state),
                                                                        "fsm_state": ProjectState.IN_TRADE.value,
                                                                        "reason": action_log,
                                                                        "source": mode.lower(),
                                                                    }
                                                                )
                                                        else:
                                                            append_execution_log(
                                                                execution_log_path,
                                                                {
                                                                    "ts_utc": utc_iso(),
                                                                    "symbol": s,
                                                                    "action_id": "",
                                                                    "decision_id": did,
                                                                    "command": "LIVE_OPEN_PENDING_TIMEOUT",
                                                                    "executed_action": "LIVE_OPEN_PENDING_TIMEOUT",
                                                                    "trade_mode_active": current_trade_mode(),
                                                                    "ok": "1",
                                                                    "reason": f"filled={filled_pct:.2f}",
                                                                    "user_id": 0,
                                                                    "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                                    "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                                    "trade_state_before": getattr(trade.state, "value", trade.state),
                                                                    "trade_state_after": getattr(trade.state, "value", trade.state),
                                                                    "pending_before_status": "",
                                                                    "pending_after_status": "",
                                                                },
                                                            )
                                                    else:
                                                        append_execution_log(
                                                            execution_log_path,
                                                            {
                                                                "ts_utc": utc_iso(),
                                                                "symbol": s,
                                                                "action_id": "",
                                                                "decision_id": did,
                                                                "command": "LIVE_OPEN_PENDING_TIMEOUT",
                                                                "executed_action": "LIVE_OPEN_PENDING_TIMEOUT",
                                                                "trade_mode_active": current_trade_mode(),
                                                                "ok": "1",
                                                                "reason": "not_filled",
                                                                "user_id": 0,
                                                                "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                                "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                                "trade_state_before": getattr(trade.state, "value", trade.state),
                                                                "trade_state_after": getattr(trade.state, "value", trade.state),
                                                                "pending_before_status": "",
                                                                "pending_after_status": "",
                                                            },
                                                        )
                                                except Exception as e:
                                                    append_execution_log(
                                                        execution_log_path,
                                                        {
                                                            "ts_utc": utc_iso(),
                                                            "symbol": s,
                                                            "action_id": "",
                                                            "decision_id": did,
                                                            "command": "LIVE_OPEN_ERROR",
                                                            "executed_action": "LIVE_OPEN_ERROR",
                                                            "trade_mode_active": current_trade_mode(),
                                                            "ok": "0",
                                                            "reason": f"{type(e).__name__}: {e}",
                                                            "user_id": 0,
                                                            "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                            "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                            "trade_state_before": getattr(trade.state, "value", trade.state),
                                                            "trade_state_after": getattr(trade.state, "value", trade.state),
                                                            "pending_before_status": "",
                                                            "pending_after_status": "",
                                                        },
                                                    )

                    # LIVE_AUTO close flow (local SL/TP)
                    if mode == "LIVE_AUTO" and trade.has_open() and trade.symbol == s and adapter is not None:
                        price, price_used = await safe_get_price(s)
                        close_reason = ""
                        if trade.side.upper() == "LONG":
                            if trade.sl and price <= trade.sl:
                                close_reason = "SL"
                            elif trade.tp2 and price >= trade.tp2:
                                close_reason = "TP2"
                            elif trade.tp1 and price >= trade.tp1:
                                close_reason = "TP1"
                        else:
                            if trade.sl and price >= trade.sl:
                                close_reason = "SL"
                            elif trade.tp2 and price <= trade.tp2:
                                close_reason = "TP2"
                            elif trade.tp1 and price <= trade.tp1:
                                close_reason = "TP1"
                        if close_reason:
                            intent = f"CLOSE_{close_reason}"
                            did_close = trade.decision_id
                            close_count = (trade.close_parts or {}).get(did_close, 0)
                            suffix = f"part{close_count+1}" if close_count > 0 else ""
                            intent_full = intent if not suffix else f"{intent}|{suffix}"
                            order_key = make_order_key(s, did_close, trade.side, intent_full)
                            if live_dry_run:
                                append_execution_log(
                                    execution_log_path,
                                    {
                                        "ts_utc": utc_iso(),
                                        "symbol": s,
                                        "action_id": "",
                                        "decision_id": did_close,
                                        "command": "WOULD_CLOSE_LIVE",
                                        "executed_action": "WOULD_CLOSE_LIVE",
                                        "trade_mode_active": current_trade_mode(),
                                        "ok": "1",
                                        "reason": f"{intent_full}|dry_run",
                                        "user_id": 0,
                                        "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                        "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                        "trade_state_before": getattr(trade.state, "value", trade.state),
                                        "trade_state_after": getattr(trade.state, "value", trade.state),
                                        "pending_before_status": "",
                                        "pending_after_status": "",
                                    },
                                )
                                emit_unified_event(
                                    {
                                        "ts_utc": utc_iso(),
                                        "run_id": RUNTIME_RUN_ID,
                                        "symbol": s,
                                        "decision_id": did_close,
                                        "action_id": "",
                                        "event_type": "WOULD_CLOSE",
                                        "side": trade.side,
                                        "price": price,
                                        "qty": "",
                                        "r_multiple": "",
                                        "equity": "",
                                        "confidence_final": "",
                                        "market_state": "",
                                        "fsm_state": getattr(now_fsm, "value", now_fsm),
                                        "reason": f"{intent_full}|dry_run",
                                        "source": mode.lower(),
                                    }
                                )
                                append_proof_event(s, "WOULD_CLOSE_LIVE", did_close, intent_full, "dry_run")
                                continue
                            if not trade.has_order(order_key):
                                side_ex = "sell" if trade.side.upper() == "LONG" else "buy"
                                try:
                                    pos_info = await call_exchange(s, "fetch_position", adapter.fetch_position, s)
                                    amt = abs(float(pos_info.get("contracts") or 0.0))
                                except Exception:
                                    amt = 0.0
                                if amt <= 0:
                                    append_execution_log(
                                        execution_log_path,
                                        {
                                            "ts_utc": utc_iso(),
                                            "symbol": s,
                                            "action_id": "",
                                            "decision_id": did_close,
                                            "command": "LIVE_CLOSE_PENDING_TIMEOUT",
                                            "executed_action": "LIVE_CLOSE_PENDING_TIMEOUT",
                                            "trade_mode_active": current_trade_mode(),
                                            "ok": "1",
                                            "reason": "no_position",
                                            "user_id": 0,
                                            "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                            "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                            "trade_state_before": getattr(trade.state, "value", trade.state),
                                            "trade_state_after": getattr(trade.state, "value", trade.state),
                                            "pending_before_status": "",
                                            "pending_after_status": "",
                                        },
                                    )
                                    continue
                                try:
                                    o = await call_exchange(
                                        s,
                                        "create_order",
                                        adapter.create_order,
                                        s,
                                        side=side_ex,
                                        amount=amt,
                                        order_type=order_type_live,
                                        reduce_only=True,
                                    )
                                    trade.register_order(order_key, o.get("id", ""), intent, o.get("status", "SENT"))
                                    if suffix or close_count > 0:
                                        trade.close_parts[did_close] = close_count + (1 if suffix else 0)
                                    append_execution_log(
                                        execution_log_path,
                                        {
                                            "ts_utc": utc_iso(),
                                            "symbol": s,
                                            "action_id": "",
                                            "decision_id": did_close,
                                            "command": "LIVE_CLOSE_SENT",
                                            "executed_action": "LIVE_CLOSE_SENT",
                                            "trade_mode_active": current_trade_mode(),
                                            "ok": "1",
                                            "reason": f"{intent};src={price_used}",
                                            "user_id": 0,
                                            "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                            "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                            "trade_state_before": getattr(trade.state, "value", trade.state),
                                            "trade_state_after": getattr(trade.state, "value", trade.state),
                                            "pending_before_status": "",
                                            "pending_after_status": "",
                                        },
                                    )
                                    res_fill = await wait_order_fill(s, o.get("id"), partial_fill_close_seconds)
                                    filled_close = float(res_fill.get("filled", 0))
                                    rem_close = float(res_fill.get("remaining", 0))
                                    if filled_close > 0:
                                        trade.mark_order_terminal(order_key, res_fill.get("status", "FILLED"))
                                        pos_after = {}
                                        try:
                                            pos_after = await call_exchange(s, "fetch_position", adapter.fetch_position, s)
                                        except Exception:
                                            pos_after = {}
                                        pos_sz = abs(float(pos_after.get("contracts") or 0)) if pos_after else 0.0
                                        if pos_sz <= 0 or rem_close <= 0:
                                            # compute r_multiple for audit
                                            risk_dist = abs(trade.entry_price - trade.sl) if trade.sl else 0.0
                                            r_mult = 0.0
                                            if risk_dist > 0:
                                                if trade.side.upper() == "LONG":
                                                    r_mult = (price - trade.entry_price) / risk_dist
                                                else:
                                                    r_mult = (trade.entry_price - price) / risk_dist
                                            trade.close()
                                            save_trade_state(trade_state_path, trade)
                                            exposure.clear()
                                            fsm_by_symbol[s].set_idle()
                                            append_audit_r(r_mult)
                                            await maybe_run_self_audit()
                                            append_execution_log(
                                                execution_log_path,
                                                {
                                                    "ts_utc": utc_iso(),
                                                    "symbol": s,
                                                    "action_id": "",
                                                    "decision_id": did_close,
                                                    "command": "LIVE_CLOSE_FILLED",
                                                    "executed_action": "LIVE_CLOSE_FILLED",
                                                    "trade_mode_active": current_trade_mode(),
                                                    "ok": "1",
                                                    "reason": f"{intent};src={price_used}",
                                                    "user_id": 0,
                                                    "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                    "fsm_state_after": ProjectState.IDLE.value,
                                                    "trade_state_before": "",
                                                    "trade_state_after": getattr(trade.state, "value", trade.state),
                                                    "pending_before_status": "",
                                                    "pending_after_status": "",
                                                    "run_id": RUNTIME_RUN_ID,
                                                    "mode": RUNTIME_MODE,
                                                    "dry_run": RUNTIME_DRY_RUN,
                                                },
                                            )
                                            asyncio.create_task(emit_event("TRADE_CLOSE", symbol=s, decision_id=did_close, outcome_type=close_reason, text=f"{s} {close_reason}"))
                                            append_event_log(
                                                unified_events_path,
                                                {
                                                    "ts_utc": utc_iso(),
                                                    "run_id": RUNTIME_RUN_ID,
                                                    "symbol": s,
                                                    "decision_id": did_close,
                                                    "action_id": "",
                                                    "event_type": close_reason,
                                                    "side": trade.side,
                                                    "price": price,
                                                    "qty": "",
                                                    "r_multiple": r_mult,
                                                    "equity": "",
                                                    "confidence_final": "",
                                                    "market_state": "",
                                                    "fsm_state": ProjectState.IDLE.value,
                                                    "reason": f"{intent};src={price_used}",
                                                    "source": mode.lower(),
                                                },
                                            )
                                        else:
                                            trade.sent_orders.pop(order_key, None)
                                            trade.close_parts[did_close] = close_count + 1
                                            suffix = f"part{trade.close_parts[did_close]}"
                                            append_execution_log(
                                                execution_log_path,
                                                {
                                                    "ts_utc": utc_iso(),
                                                    "symbol": s,
                                                    "action_id": "",
                                                    "decision_id": did_close,
                                                    "command": "LIVE_CLOSE_PARTIAL",
                                                    "executed_action": "LIVE_CLOSE_PARTIAL",
                                                    "trade_mode_active": current_trade_mode(),
                                                    "ok": "1",
                                                    "reason": f"{intent}|{suffix};src={price_used}",
                                                    "user_id": 0,
                                                    "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                    "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                    "trade_state_before": getattr(trade.state, "value", trade.state),
                                                    "trade_state_after": getattr(trade.state, "value", trade.state),
                                                    "pending_before_status": "",
                                                    "pending_after_status": "",
                                                },
                                            )
                                    else:
                                        append_execution_log(
                                            execution_log_path,
                                            {
                                                "ts_utc": utc_iso(),
                                                "symbol": s,
                                                "action_id": "",
                                                "decision_id": did_close,
                                                "command": "LIVE_CLOSE_PENDING_TIMEOUT",
                                                "executed_action": "LIVE_CLOSE_PENDING_TIMEOUT",
                                                "trade_mode_active": current_trade_mode(),
                                                "ok": "1",
                                                "reason": f"{intent};src={price_used}",
                                                "user_id": 0,
                                                "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                                "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                                "trade_state_before": getattr(trade.state, "value", trade.state),
                                                "trade_state_after": getattr(trade.state, "value", trade.state),
                                                "pending_before_status": "",
                                                "pending_after_status": "",
                                            },
                                        )
                                except Exception as e:
                                    append_execution_log(
                                        execution_log_path,
                                        {
                                            "ts_utc": utc_iso(),
                                            "symbol": s,
                                            "action_id": "",
                                            "decision_id": did_close,
                                            "command": "LIVE_CLOSE_ERROR",
                                            "executed_action": "LIVE_CLOSE_ERROR",
                                            "trade_mode_active": current_trade_mode(),
                                            "ok": "0",
                                            "reason": f"{type(e).__name__}: {e}",
                                            "user_id": 0,
                                            "fsm_state_before": getattr(now_fsm, "value", now_fsm),
                                            "fsm_state_after": getattr(now_fsm, "value", now_fsm),
                                            "trade_state_before": getattr(trade.state, "value", trade.state),
                                            "trade_state_after": getattr(trade.state, "value", trade.state),
                                            "pending_before_status": "",
                                            "pending_after_status": "",
                                        },
                                    )

                    # WATCH notifications (diff-based)
                    try:
                        view = await build_user_view(s)
                        await maybe_send_watch(s, view)
                    except Exception:
                        pass

                    # NOTE: READY/PLAN pipeline intentionally kept as-is (v1)
                    # vNext execution OPEN/CLOSE is shown in /debug and logged into scenario_log.csv

                # NOTE: All other auto-alerts removed

            except Exception as e:
                record_engine_error("engine_loop", e)
                if chat_id != 0 and proof_crash_alerts:
                    await send_text(bot, chat_id, f"Engine error: {type(e).__name__}: {e}")

            await asyncio.sleep(poll_s)

    async def outcome_loop():
        nonlocal edge_decay_last_snapshot
        while True:
            try:
                finals = await outcome_tracker.evaluate()
                for out in finals:
                    status = str(out.get("status") or out.get("exit_type") or "").strip().upper()
                    rm = safe_float(out.get("r_multiple"), None)
                    did = str(out.get("decision_id") or "")
                    sym_out = str(out.get("symbol") or "")
                    # executed open invariant
                    if not has_executed_open(sym_out, did):
                        now_ts = time.time()
                        last_ts = outcome_ignore_dedupe.get(sym_out, 0.0)
                        if now_ts - last_ts >= 60.0:
                            outcome_ignore_dedupe[sym_out] = now_ts
                            log_exec_simple(sym_out, "OUTCOME_IGNORED_NO_EXECUTED_OPEN", reason=f"{did}|{status}", ok=False)
                        continue

                    if rm is not None:
                        risk_engine.register_outcome(r_multiple=float(rm), exit_type=status)
                        try:
                            edge_decay_last_snapshot = edge_decay.update_on_close(
                                symbol=sym_out,
                                side=str(out.get("side") or ""),
                                r_multiple=rm,
                                ts_utc=out.get("ts_eval_utc") or utc_iso(),
                                market_state=None,
                            )
                            if edge_decay_last_snapshot.get("baseline_set"):
                                emit_unified_event(
                                    {
                                        "ts_utc": out.get("ts_eval_utc") or utc_iso(),
                                        "run_id": RUNTIME_RUN_ID,
                                        "symbol": sym_out,
                                        "decision_id": did,
                                        "action_id": "",
                                        "event_type": "EDGE_DECAY_BASELINE_SET",
                                        "side": out.get("side", ""),
                                        "price": out.get("exit_price", ""),
                                        "qty": "",
                                        "r_multiple": out.get("r_multiple", ""),
                                        "equity": "",
                                        "confidence_final": "",
                                        "market_state": "",
                                        "fsm_state": "",
                                        "reason": "",
                                        "source": "edge_decay",
                                    }
                                )
                            if edge_decay_last_snapshot.get("governance_triggered"):
                                emit_unified_event(
                                    {
                                        "ts_utc": out.get("ts_eval_utc") or utc_iso(),
                                        "run_id": RUNTIME_RUN_ID,
                                        "symbol": sym_out,
                                        "decision_id": did,
                                        "action_id": "",
                                        "event_type": "EDGE_DECAY_TRIGGERED",
                                        "side": out.get("side", ""),
                                        "price": out.get("exit_price", ""),
                                        "qty": "",
                                        "r_multiple": out.get("r_multiple", ""),
                                        "equity": "",
                                        "confidence_final": "",
                                        "market_state": "",
                                        "fsm_state": "",
                                        "reason": f"triggers={','.join(edge_decay_last_snapshot.get('triggers_hit', []))}",
                                        "source": "edge_decay",
                                    }
                                )
                            if edge_decay_last_snapshot.get("cut_applied"):
                                emit_unified_event(
                                    {
                                        "ts_utc": out.get("ts_eval_utc") or utc_iso(),
                                        "run_id": RUNTIME_RUN_ID,
                                        "symbol": sym_out,
                                        "decision_id": did,
                                        "action_id": "",
                                        "event_type": "POLICY_AUTO_CUT_APPLIED",
                                        "side": out.get("side", ""),
                                        "price": out.get("exit_price", ""),
                                        "qty": "",
                                        "r_multiple": out.get("r_multiple", ""),
                                        "equity": "",
                                        "confidence_final": "",
                                        "market_state": "",
                                        "fsm_state": "",
                                        "reason": f"triggers={','.join(edge_decay_last_snapshot.get('triggers_hit', []))}",
                                        "source": "edge_decay",
                                    }
                                )
                        except Exception:
                            pass
                        try:
                            edge_decay_last_snapshot = edge_decay.update_on_close(
                                symbol=sym_out,
                                side=str(out.get("side") or ""),
                                r_multiple=rm,
                                ts_utc=out.get("ts_eval_utc") or utc_iso(),
                            )
                            if edge_decay_last_snapshot.get("cut_applied"):
                                emit_unified_event(
                                    {
                                        "ts_utc": out.get("ts_eval_utc") or utc_iso(),
                                        "run_id": RUNTIME_RUN_ID,
                                        "symbol": sym_out,
                                        "decision_id": did,
                                        "action_id": "",
                                        "event_type": "POLICY_AUTO_CUT_APPLIED",
                                        "side": out.get("side", ""),
                                        "price": out.get("exit_price", ""),
                                        "qty": "",
                                        "r_multiple": out.get("r_multiple", ""),
                                        "equity": "",
                                        "confidence_final": "",
                                        "market_state": "",
                                        "fsm_state": "",
                                        "reason": f"E50={edge_decay_last_snapshot.get('E50')} E100={edge_decay_last_snapshot.get('E100')}",
                                        "source": "edge_decay",
                                    }
                                )
                        except Exception:
                            pass

                    # If we are tracking a local open trade, clear it on FINAL outcome
                    if unified_events_enabled:
                        emit_unified_event(
                            {
                                "ts_utc": out.get("ts_eval_utc") or utc_iso(),
                                "run_id": RUNTIME_RUN_ID,
                                "symbol": sym_out,
                                "decision_id": did,
                                "action_id": "",
                                "event_type": status if status in {"TP1","TP2","SL","EXPIRED"} else "CLOSE_EXECUTED",
                                "side": out.get("side", ""),
                                "price": out.get("exit_price", ""),
                                "qty": "",
                                "r_multiple": out.get("r_multiple", ""),
                                "equity": "",
                                "confidence_final": "",
                                "market_state": "",
                                "fsm_state": "",
                                "reason": out.get("exit_reason", ""),
                                "source": "outcome",
                            }
                        )
                    if did and status and trade.has_open() and trade.decision_id == did:
                        asyncio.create_task(emit_event("TRADE_CLOSE", symbol=trade.symbol, decision_id=did, outcome_type=status, text=f"{trade.symbol} {status}"))
                        trade.close()
                        trade.reset()
                        save_trade_state(trade_state_path, trade)
                        exposure.clear()
                        for s in symbols:
                            fsm_by_symbol[s].set_idle()
            except Exception:
                pass
            await asyncio.sleep(outcome_poll_s)

    async def heartbeat_loop():
        nonlocal heartbeat_counter
        interval = proof_heartbeat_minutes * 60 if proof_enabled else 21600
        while True:
            try:
                last_open_ts = max([last_live_open_ts.get(s, 0.0) for s in symbols]) if last_live_open_ts else 0.0
                last_open_str = datetime.fromtimestamp(last_open_ts, tz=timezone.utc).isoformat() if last_open_ts else "none"
                risk_reason = ""
                try:
                    risk_reason = risk_engine.get_pause_reason()
                except Exception:
                    risk_reason = ""
                global_status = "KILLED" if ui_state.get("global_kill") else ("PAUSED" if ui_state.get("global_pause") else "OK")
                reason_bits = []
                if ui_state.get("global_pause"):
                    if pause_reason:
                        reason_bits.append(pause_reason)
                    if risk_reason:
                        reason_bits.append(risk_reason)
                txt = (
                    f"ALIVE{' 24H' if proof_enabled else ''} | mode={mode} | armed={runtime_armed} | "
                    f"live_auto={runtime_live_auto} | dry_run={runtime_dry_run} | cfg={cfg_sha_short} | "
                    f"global={global_status}{'(' + ';'.join(reason_bits) + ')' if reason_bits else ''} | "
                    f"symbols={len(symbols)} | last_open={last_open_str} | err1h={len(errors_last_hour)}"
                )
                send_tg = True
                heartbeat_counter_local = heartbeat_counter + 1
                heartbeat_counter = heartbeat_counter_local
                if proof_enabled:
                    if proof_heartbeat_to_tg:
                        send_tg = heartbeat_counter_local % max(1, proof_heartbeat_tg_every_n) == 0
                    else:
                        send_tg = False
                if chat_id != 0 and send_tg:
                    await send_text(bot, chat_id, txt)
                if proof_enabled and proof_heartbeat_to_csv:
                    append_proof_row(
                        proof_heartbeat_path,
                        proof_heartbeat_header,
                        {
                            "ts_utc": utc_iso(),
                            "pid": os.getpid(),
                            "build_id": build_id,
                            "cfg_sha1": cfg_fp["sha1"],
                            "mode": mode,
                            "armed": runtime_armed,
                            "live_auto": runtime_live_auto,
                            "dry_run": runtime_dry_run,
                            "global_status": global_status,
                            "pause_reason": ";".join(reason_bits),
                            "exchange_ok": "OK" if pause_reason != "exchange_errors" else "ERR",
                            "symbols": len(symbols),
                            "last_tick_ts": datetime.fromtimestamp(last_tick_ts, tz=timezone.utc).isoformat() if last_tick_ts else "",
                            "errors_last_hour": len(errors_last_hour),
                        },
                    )
            except Exception:
                pass
            await asyncio.sleep(interval)

    async def summary_loop():
        if not proof_enabled:
            return
        while True:
            try:
                await asyncio.sleep(proof_summary_minutes * 60)
                blocked_total = proof_counters.get("BLOCKED", 0)
                top_blockers = sorted(block_reason_counts.items(), key=lambda x: x[1], reverse=True)[:3]
                blocked_top_txt = ", ".join([f"{k}={v}" for k, v in top_blockers]) if top_blockers else "none"
                txt = (
                    f"{proof_summary_minutes}m SUMMARY | BLOCKED={blocked_total} ({blocked_top_txt}) "
                    f"| WOULD_OPEN={proof_counters.get('WOULD_OPEN_LIVE',0)} "
                    f"| WOULD_CLOSE={proof_counters.get('WOULD_CLOSE_LIVE',0)} "
                    f"| err1h={len(errors_last_hour)} | global={'PAUSED' if ui_state.get('global_pause') else 'OK'}"
                )
                append_proof_event("", "SUMMARY", "", "", txt)
                if chat_id != 0:
                    await send_text(bot, chat_id, txt)
            except Exception as e:
                record_engine_error("summary_loop", e)

    async def proof_report_loop():
        if not proof_enabled:
            return
        await asyncio.sleep(proof_duration_hours * 3600)
        uptime_sec = max(0, time.time() - proof_start_ts)
        nonlocal proof_completed, pause_reason, global_pause_until
        proof_completed = True
        report = {
            "run_id": proof_run_id,
            "started_at": datetime.fromtimestamp(proof_start_ts, tz=timezone.utc).isoformat(),
            "finished_at": utc_iso(),
            "duration_hours": proof_duration_hours,
            "uptime_sec": uptime_sec,
            "status": "COMPLETED",
            "events": proof_counters,
            "blockers_top": sorted(block_reason_counts.items(), key=lambda x: x[1], reverse=True),
            "errors_total": 0,
        }
        try:
            if proof_errors_path and os.path.exists(proof_errors_path):
                report["errors_total"] = max(0, sum(1 for _ in open(proof_errors_path, "r", encoding="utf-8")) - 1)
        except Exception:
            pass
        if proof_dir:
            try:
                with open(os.path.join(proof_dir, "proof_report.json"), "w", encoding="utf-8") as f:
                    json.dump(report, f, indent=2)
            except Exception:
                pass
            try:
                txt = (
                    f"PROOF REPORT {report.get('run_id')}\n"
                    f"uptime={uptime_sec/3600:.2f}h errors={report.get('errors_total',0)}\n"
                    f"events={report.get('events',{})}\n"
                    f"blockers_top={report.get('blockers_top',[])}"
                )
                with open(os.path.join(proof_dir, "proof_report.txt"), "w", encoding="utf-8") as f:
                    f.write(txt)
                if chat_id != 0:
                    await send_text(bot, chat_id, txt)
            except Exception:
                pass
        # Post-action
        if proof_after_action == "PAUSE":
            ui_state["global_pause"] = True
            pause_reason = "proof_completed"
            persist_ui_state()
        elif proof_after_action == "EXIT" or proof_stop_after_completion:
            try:
                await send_text(bot, chat_id, "Proof completed, exiting (per config)")
            except Exception:
                pass
            os._exit(0)

    if mode in ("LIVE", "LIVE_AUTO"):
        await recover_live_state()

    asyncio.create_task(engine_loop())
    asyncio.create_task(outcome_loop())
    asyncio.create_task(heartbeat_loop())
    asyncio.create_task(summary_loop())
    asyncio.create_task(proof_report_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
