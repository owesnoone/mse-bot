# tools/replay.py (REPLACE FULL) - Money Replay v1 + Exit taxonomy metrics + Runner + Bar fill policy
from __future__ import annotations

import os, sys, argparse, json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from data.feed import make_exchange
from data.cache_ohlcv import CacheCfg, load_cached, save_cached
from core.engine_step import EngineStep
from core.tml import build_tml


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def ensure_dir(p: str) -> None:
    os.makedirs(p, exist_ok=True)

def _get(d: Any, name: str, default=None):
    return getattr(d, name, default) if d is not None else default

def _val(x: Any) -> str:
    return getattr(x, "value", x)

def fetch_full_ohlcv(ex, symbol: str, tf: str, since_ms: Optional[int], limit: int = 1000) -> pd.DataFrame:
    all_rows = []
    cur = since_ms
    while True:
        rows = ex.fetch_ohlcv(symbol, timeframe=tf, since=cur, limit=limit)
        if not rows:
            break
        all_rows.extend(rows)
        last_ts = rows[-1][0]
        if cur is not None and last_ts <= cur:
            break
        cur = last_ts + 1
        if len(rows) < limit:
            break
    df = pd.DataFrame(all_rows, columns=["ts","open","high","low","close","volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.set_index("ts").sort_index()
    return df

def slice_asof(df: pd.DataFrame, end_ts: pd.Timestamp, bars: int) -> pd.DataFrame:
    cut = df.loc[:end_ts]
    return cut.tail(bars) if len(cut) > bars else cut

def bar_ambiguous(side: str, high: float, low: float, sl: float, tp: float) -> bool:
    if not sl or not tp:
        return False
    side = str(side).upper()
    if side == "LONG":
        return (low <= sl) and (high >= tp)
    return (high >= sl) and (low <= tp)

def first_hit(side: str, high: float, low: float, sl: float, tp1: float, tp2: float, policy: str) -> Optional[Tuple[str, float]]:
    """
    policy:
      - worst: SL first
      - best:  TP first (TP2 > TP1)
    """
    side = str(side).upper()
    policy = (policy or "worst").lower()

    if side == "LONG":
        sl_hit = sl and low <= sl
        tp2_hit = tp2 and high >= tp2
        tp1_hit = tp1 and high >= tp1

        if policy == "best":
            if tp2_hit: return ("TP2", tp2)
            if tp1_hit: return ("TP1", tp1)
            if sl_hit:  return ("SL", sl)
        # worst/default
        if sl_hit:  return ("SL", sl)
        if tp2_hit: return ("TP2", tp2)
        if tp1_hit: return ("TP1", tp1)
        return None

    if side == "SHORT":
        sl_hit = sl and high >= sl
        tp2_hit = tp2 and low <= tp2
        tp1_hit = tp1 and low <= tp1

        if policy == "best":
            if tp2_hit: return ("TP2", tp2)
            if tp1_hit: return ("TP1", tp1)
            if sl_hit:  return ("SL", sl)
        if sl_hit:  return ("SL", sl)
        if tp2_hit: return ("TP2", tp2)
        if tp1_hit: return ("TP1", tp1)
        return None

    return None

def r_multiple(side: str, entry: float, sl: float, exit_price: float) -> float:
    denom = abs(float(entry) - float(sl))
    if denom <= 1e-12:
        return 0.0
    side = str(side).upper()
    if side == "LONG":
        return (float(exit_price) - float(entry)) / denom
    if side == "SHORT":
        return (float(entry) - float(exit_price)) / denom
    return 0.0

def pnl_usd(side: str, qty: float, entry: float, exit_price: float) -> float:
    side = str(side).upper()
    if side == "LONG":
        return qty * (exit_price - entry)
    if side == "SHORT":
        return qty * (entry - exit_price)
    return 0.0

def fee_usd(commission_bps: float, notional: float) -> float:
    return abs(notional) * (float(commission_bps) / 10000.0)

def apply_slippage(side: str, price: float, slippage_bps: float, *, is_entry: bool) -> float:
    side = str(side).upper()
    slip = float(slippage_bps) / 10000.0
    if slip <= 0:
        return float(price)

    # Worst-case slippage: entry worse, exit worse
    if is_entry:
        if side == "LONG":  # buy higher
            return float(price) * (1.0 + slip)
        else:               # sell lower
            return float(price) * (1.0 - slip)
    else:
        # exit: if long, selling lower; if short, buying higher
        if side == "LONG":
            return float(price) * (1.0 - slip)
        else:
            return float(price) * (1.0 + slip)

def enforce_min_exit_r(side: str, entry: float, sl: float, desired_exit: float, min_exit_r: float) -> float:
    risk = abs(entry - sl)
    if risk <= 1e-12:
        return desired_exit
    side = str(side).upper()
    r_floor = max(float(min_exit_r), 0.0)
    if side == "LONG":
        floor_price = entry + r_floor * risk
        return max(desired_exit, floor_price)
    else:
        ceil_price = entry - r_floor * risk
        return min(desired_exit, ceil_price)

@dataclass
class TradeSim:
    symbol: str
    side: str
    decision_id: str
    entry: float
    sl: float
    tp1: float
    tp2: float

    opened_ts: str
    bars_in_trade: int = 0
    mfe_r: float = 0.0
    mae_r: float = 0.0

    risk_pct: float = 0.0
    risk_usd: float = 0.0
    qty_total: float = 0.0
    qty_main: float = 0.0
    qty_runner: float = 0.0
    tp1_taken: bool = False

    fees_paid_usd: float = 0.0

    def risk_per_unit(self) -> float:
        d = abs(self.entry - self.sl)
        return d if d > 1e-12 else 1e-12

    def update_mfe_mae(self, high: float, low: float) -> None:
        self.bars_in_trade += 1
        rpu = self.risk_per_unit()
        if self.side.upper() == "LONG":
            mfe = (high - self.entry) / rpu
            mae = (low - self.entry) / rpu
        else:
            mfe = (self.entry - low) / rpu
            mae = (self.entry - high) / rpu
        if mfe > self.mfe_r: self.mfe_r = float(mfe)
        if mae < self.mae_r: self.mae_r = float(mae)

def compute_position_size(
    equity: float,
    entry: float,
    sl: float,
    *,
    risk_pct: float,
    position_usd: float,
    leverage: float,
) -> Tuple[float, float, float]:
    """
    Returns (qty_total, risk_usd_effective, notional)
    """
    rp = max(float(risk_pct), 0.0) / 100.0
    risk_usd = equity * rp
    dist = abs(entry - sl)
    if dist <= 1e-12 or risk_usd <= 0:
        return 0.0, 0.0, 0.0
    qty = risk_usd / dist
    notional = qty * entry

    # cap by capital allocation (position_usd * leverage)
    pos_usd = max(float(position_usd or 0.0), 0.0)
    lev = max(float(leverage or 0.0), 0.0)
    notional_cap = (pos_usd * lev) if lev > 0 else pos_usd
    if notional_cap > 0 and notional > notional_cap:
        scale = notional_cap / notional
        qty *= scale
        notional = qty * entry
        risk_usd = qty * dist  # effective risk after cap
    return float(qty), float(risk_usd), float(notional)

def compute_metrics(trades: List[Dict[str, Any]], equity_curve: List[Tuple[str, float]], *, ambiguous_bars: int, blocked_opens: int) -> Dict[str, Any]:
    if not equity_curve:
        return {"trades": 0}

    # Max DD
    peak = equity_curve[0][1]
    maxdd_pct = 0.0
    for _, v in equity_curve:
        peak = max(peak, v)
        dd = (peak - v) / peak * 100.0 if peak > 0 else 0.0
        maxdd_pct = max(maxdd_pct, dd)

    finals = [t for t in trades if t.get("exit_type")]
    rs = [float(t.get("exit_r", 0.0)) for t in finals]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    wr = (len(wins) / len(rs)) if rs else 0.0
    expectancy = sum(rs) / len(rs) if rs else 0.0

    # by exit type
    by_type: Dict[str, List[float]] = {}
    count_by_type: Dict[str, int] = {}
    for t in finals:
        et = str(t.get("exit_type", "UNKNOWN"))
        by_type.setdefault(et, []).append(float(t.get("exit_r", 0.0)))
        count_by_type[et] = count_by_type.get(et, 0) + 1
    avg_by_type = {k: (sum(v) / len(v) if v else 0.0) for k, v in by_type.items()}

    # money stats
    net = sum(float(t.get("pnl_usd", 0.0)) for t in finals)
    fees = sum(float(t.get("fees_usd", 0.0)) for t in finals)
    gross_profit = sum(float(t.get("pnl_usd", 0.0)) for t in finals if float(t.get("pnl_usd", 0.0)) > 0)
    gross_loss = -sum(float(t.get("pnl_usd", 0.0)) for t in finals if float(t.get("pnl_usd", 0.0)) < 0)
    pf = (gross_profit / gross_loss) if gross_loss > 1e-12 else None

    neg_close_after_mfe = 0
    for t in finals:
        if str(t.get("exit_type","")) == "CLOSE_SOFT" and float(t.get("mfe_r",0.0)) >= float(t.get("x_mfe_lock_r",0.6)) and float(t.get("exit_r",0.0)) < 0:
            neg_close_after_mfe += 1

    return {
        "trades": int(len(rs)),
        "winrate": round(wr, 4),
        "expectancy_r": round(expectancy, 4),
        "avg_win_r": round(sum(wins)/len(wins), 4) if wins else 0.0,
        "avg_loss_r": round(sum(losses)/len(losses), 4) if losses else 0.0,
        "equity_start_usd": float(equity_curve[0][1]),
        "equity_end_usd": float(equity_curve[-1][1]),
        "net_profit_usd": float(net),
        "fees_paid_usd": float(fees),
        "profit_factor": None if pf is None else round(pf, 4),
        "max_dd_pct": round(maxdd_pct, 4),
        "ambiguous_bars_count": int(ambiguous_bars),
        "blocked_opens_tml_invalid": int(blocked_opens),
        "avg_exit_r_by_type": {k: round(v, 4) for k, v in avg_by_type.items()},
        "count_by_exit_type": count_by_type,
        "close_negative_after_mfe_x": int(neg_close_after_mfe),
    }

def _map_close_type(meta: Dict[str, Any]) -> str:
    ct = str(meta.get("close_type") or meta.get("exit_type") or "").upper()
    if "HARD" in ct:
        return "CLOSE_HARD"
    if "TIME" in ct:
        return "CLOSE_TIME"
    if "EDGE" in ct:
        return "CLOSE_EDGE_DECAY"
    if ct:
        return "CLOSE_SOFT"
    return "CLOSE_SOFT"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--from", dest="date_from", required=True)
    ap.add_argument("--to", dest="date_to", required=True)
    ap.add_argument("--min_bars", type=int, default=200)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    cfg = yaml.safe_load(open(args.config, "r", encoding="utf-8"))
    market = cfg["market"]
    htf = market["htf"]
    mtf = market.get("mtf", "15m")
    ltf = market["ltf"]
    ohlcv_limit = int(market.get("ohlcv_limit", market.get("limit", 300)))

    eng_cfg = cfg.get("engine", {}) or {}
    allow_states = eng_cfg.get("allow_states_gate", ["TREND_UP","TREND_DOWN","PULLBACK_UP","PULLBACK_DOWN"])
    min_conf = int(eng_cfg.get("min_confidence", 55))

    exec_cfg = cfg.get("execution", {}) or {}
    commission_bps = float(exec_cfg.get("simulate_fees_bps", 0.0) or 0.0)
    slippage_bps = float(exec_cfg.get("simulate_slippage_bps", 0.0) or 0.0)

    exit_cfg = cfg.get("exit", {}) or {}
    x_mfe_lock_r = float(exit_cfg.get("x_mfe_lock_r", 0.6))
    min_exit_r = float(exit_cfg.get("min_exit_r", 0.0))
    be_buffer_r = float(exit_cfg.get("be_buffer_r", 0.0))
    min_exit_r_effective = max(0.0, min_exit_r + be_buffer_r)

    runner_cfg = cfg.get("runner", {}) or {}
    runner_enabled = bool(runner_cfg.get("enabled", True))
    tp1_frac = float(runner_cfg.get("tp1_fraction", 0.6))
    run_frac = float(runner_cfg.get("runner_fraction", 0.4))
    if tp1_frac < 0: tp1_frac = 0.0
    if run_frac < 0: run_frac = 0.0
    if abs((tp1_frac + run_frac) - 1.0) > 1e-6 and (tp1_frac + run_frac) > 0:
        s = tp1_frac + run_frac
        tp1_frac /= s
        run_frac /= s

    replay_cfg = cfg.get("replay", {}) or {}
    bar_fill_policy = str(replay_cfg.get("bar_fill_policy", "worst"))
    cache_cfg = CacheCfg(root=replay_cfg.get("cache_root", "data_cache/ohlcv"))

    ex_cfg = cfg["exchange"]
    ex = make_exchange(ex_cfg["name"], bool(ex_cfg.get("use_keys", False)), ex_cfg.get("api_key",""), ex_cfg.get("api_secret",""))

    dt_from = pd.Timestamp(args.date_from, tz="UTC")
    dt_to = pd.Timestamp(args.date_to, tz="UTC") + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
    since_ms = int(dt_from.timestamp() * 1000)

    def get_df(symbol: str, tf: str) -> pd.DataFrame:
        df = load_cached(cache_cfg, symbol, tf)
        if df is None or df.empty or df.index.min() > dt_from or df.index.max() < dt_to:
            df = fetch_full_ohlcv(ex, symbol, tf, since_ms)
            save_cached(cache_cfg, symbol, tf, df)
        return df

    df_h = get_df(args.symbol, htf)
    df_m = get_df(args.symbol, mtf)
    df_l = get_df(args.symbol, ltf)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = args.out or os.path.join("logs", "replay", run_id)
    ensure_dir(out_dir)

    stepper = EngineStep(
        htf=htf, mtf=mtf, ltf=ltf,
        allow_states_gate=[str(x) for x in allow_states],
        min_confidence=min_conf,
        exec_cfg={"exit": exit_cfg, "runner": runner_cfg},
    )

    trades_path = os.path.join(out_dir, "trades.csv")
    eq_path = os.path.join(out_dir, "equity_curve_usd.csv")
    metrics_path = os.path.join(out_dir, "metrics_money.json")
    scenario_path = os.path.join(out_dir, "scenario_log.csv")
    report_path = os.path.join(out_dir, "report.json")

    trade_cols = [
        "ts_open_utc","ts_close_utc","symbol","decision_id",
        "side","entry","sl","tp1","tp2",
        "qty_total","qty_main","qty_runner",
        "risk_pct","risk_usd","notional_usd",
        "exit_type","exit_reason","exit_price",
        "exit_r","pnl_usd","fees_usd",
        "mfe_r","mae_r","bars_in_trade",
        "ambiguous_bar",
        "x_mfe_lock_r",
    ]
    with open(trades_path, "w", encoding="utf-8") as f:
        f.write(",".join(trade_cols) + "\n")
    with open(eq_path, "w", encoding="utf-8") as f:
        f.write("ts_utc,equity_usd\n")
    with open(scenario_path, "w", encoding="utf-8") as f:
        f.write("ts_utc,symbol,mse_state,conf_final,scenario_state,edge,exec_action,blockers\n")

    def log_trade(row: Dict[str, Any]) -> None:
        with open(trades_path, "a", encoding="utf-8") as f:
            f.write(",".join(str(row.get(c,"")).replace(",",";") for c in trade_cols) + "\n")

    def log_eq(ts: str, eq: float) -> None:
        with open(eq_path, "a", encoding="utf-8") as f:
            f.write(f"{ts},{eq}\n")

    def log_scenario(ts: str, res, blockers: List[str]) -> None:
        scen_state = str(_val(_get(res.scenario, "state", "")))
        edge_state = str(_val(_get(res.edge, "edge", "")))
        mse_state = str(_val(res.state))
        with open(scenario_path, "a", encoding="utf-8") as f:
            f.write(",".join([
                ts, args.symbol, mse_state, str(res.conf_final),
                scen_state, edge_state, str(_get(res.exec_plan, "action", "")),
                "|".join(blockers[:8]),
            ]) + "\n")

    equity = float((cfg.get("account", {}) or {}).get("balance", 1000.0) or 1000.0)
    equity_curve: List[Tuple[str,float]] = [(utc_iso(), equity)]
    log_eq(equity_curve[0][0], equity)

    trade: Optional[TradeSim] = None
    prev_scenario = None
    ambiguous_bars = 0
    blocked_opens = 0
    trades_out: List[Dict[str, Any]] = []

    base_index = df_l.loc[dt_from:dt_to].index
    if len(base_index) == 0:
        raise SystemExit("No LTF bars in requested range.")

    # minimal duck-trade object for EngineStep (only has_open needed)
    class _DuckTrade:
        def has_open(self) -> bool:
            return trade is not None

    duck_trade = _DuckTrade()

    for ts in base_index:
        hdf = slice_asof(df_h, ts, bars=ohlcv_limit)
        mdf = slice_asof(df_m, ts, bars=ohlcv_limit)
        ldf = slice_asof(df_l, ts, bars=ohlcv_limit)
        if len(hdf) < args.min_bars or len(mdf) < args.min_bars or len(ldf) < args.min_bars:
            continue

        res = stepper.step(
            symbol=args.symbol,
            htf_df=hdf,
            mtf_df=mdf,
            ltf_df=ldf,
            deriv=None,
            prev_scenario=prev_scenario,
            trade=duck_trade,
            equity_usd=equity,
            correlation_ok=True,
            session_ok=True,
        )
        prev_scenario = res.scenario

        last_close = float(ldf["close"].iloc[-1])
        bar_high = float(ldf["high"].iloc[-1])
        bar_low = float(ldf["low"].iloc[-1])

        # Update trade stats + TP/SL hits
        if trade is not None:
            trade.update_mfe_mae(bar_high, bar_low)

            amb = bar_ambiguous(trade.side, bar_high, bar_low, trade.sl, (trade.tp2 or trade.tp1))
            if amb:
                ambiguous_bars += 1

            hit = first_hit(trade.side, bar_high, bar_low, trade.sl, trade.tp1, trade.tp2, bar_fill_policy)
            if hit:
                kind, raw_px = hit
                exit_px = apply_slippage(trade.side, raw_px, slippage_bps, is_entry=False)
                exit_r = r_multiple(trade.side, trade.entry, trade.sl, exit_px)

                def close_leg(qty_leg: float, exit_type: str, exit_reason: str):
                    nonlocal equity
                    pnl = pnl_usd(trade.side, qty_leg, trade.entry, exit_px)
                    fees = fee_usd(commission_bps, qty_leg * trade.entry) + fee_usd(commission_bps, qty_leg * exit_px)
                    equity += (pnl - fees)

                    now = utc_iso()
                    equity_curve.append((now, equity))
                    log_eq(now, equity)

                    row = {
                        "ts_open_utc": trade.opened_ts,
                        "ts_close_utc": now,
                        "symbol": trade.symbol,
                        "decision_id": trade.decision_id,
                        "side": trade.side,
                        "entry": f"{trade.entry:.8f}",
                        "sl": f"{trade.sl:.8f}",
                        "tp1": f"{trade.tp1:.8f}",
                        "tp2": f"{trade.tp2:.8f}",
                        "qty_total": f"{trade.qty_total:.8f}",
                        "qty_main": f"{trade.qty_main:.8f}",
                        "qty_runner": f"{trade.qty_runner:.8f}",
                        "risk_pct": f"{trade.risk_pct:.4f}",
                        "risk_usd": f"{trade.risk_usd:.4f}",
                        "notional_usd": f"{(trade.qty_total*trade.entry):.4f}",
                        "exit_type": exit_type,
                        "exit_reason": exit_reason,
                        "exit_price": f"{exit_px:.8f}",
                        "exit_r": f"{exit_r:.4f}",
                        "pnl_usd": f"{pnl:.4f}",
                        "fees_usd": f"{fees:.4f}",
                        "mfe_r": f"{trade.mfe_r:.4f}",
                        "mae_r": f"{trade.mae_r:.4f}",
                        "bars_in_trade": str(trade.bars_in_trade),
                        "ambiguous_bar": str(int(amb)),
                        "x_mfe_lock_r": str(x_mfe_lock_r),
                    }
                    log_trade(row)
                    trades_out.append({
                        "exit_type": exit_type,
                        "exit_r": float(exit_r),
                        "pnl_usd": float(pnl - fees),
                        "fees_usd": float(fees),
                        "mfe_r": float(trade.mfe_r),
                        "x_mfe_lock_r": float(x_mfe_lock_r),
                    })

                # Runner partials
                if kind == "TP1" and runner_enabled and (not trade.tp1_taken) and trade.qty_runner > 0:
                    trade.tp1_taken = True
                    close_leg(trade.qty_main, "TP1", "TP1_PARTIAL")
                    continue

                if kind == "TP2" and runner_enabled and trade.tp1_taken and trade.qty_runner > 0:
                    close_leg(trade.qty_runner, "TP2_RUNNER", "TP2_RUNNER")
                    trade = None
                    continue

                # Full close
                qty_to_close = trade.qty_total if not trade.tp1_taken else trade.qty_runner
                et = "SL" if kind == "SL" else ("TP2" if kind == "TP2" else "TP1")
                close_leg(qty_to_close, et, kind)
                trade = None
                continue

        # Exec CLOSE (taxonomy + MFE lock)
        if trade is not None and str(_get(res.exec_plan, "action", "")).upper() == "CLOSE":
            meta = _get(res.exec_plan, "meta", {}) or {}
            exit_type = _map_close_type(meta)
            exit_reason = str(meta.get("reason", ""))[:160]

            exit_px = apply_slippage(trade.side, last_close, slippage_bps, is_entry=False)
            exit_r = r_multiple(trade.side, trade.entry, trade.sl, exit_px)

            # MFE-lock applies to SOFT/TIME/EDGE closes
            if trade.mfe_r >= x_mfe_lock_r and exit_type in ("CLOSE_SOFT", "CLOSE_EDGE_DECAY", "CLOSE_TIME"):
                exit_px = enforce_min_exit_r(trade.side, trade.entry, trade.sl, exit_px, min_exit_r_effective)
                exit_r = r_multiple(trade.side, trade.entry, trade.sl, exit_px)

            qty_to_close = trade.qty_total if (not trade.tp1_taken) else trade.qty_runner
            pnl = pnl_usd(trade.side, qty_to_close, trade.entry, exit_px)
            fees = fee_usd(commission_bps, qty_to_close * trade.entry) + fee_usd(commission_bps, qty_to_close * exit_px)
            equity += (pnl - fees)

            now = utc_iso()
            equity_curve.append((now, equity))
            log_eq(now, equity)

            row = {
                "ts_open_utc": trade.opened_ts,
                "ts_close_utc": now,
                "symbol": trade.symbol,
                "decision_id": trade.decision_id,
                "side": trade.side,
                "entry": f"{trade.entry:.8f}",
                "sl": f"{trade.sl:.8f}",
                "tp1": f"{trade.tp1:.8f}",
                "tp2": f"{trade.tp2:.8f}",
                "qty_total": f"{trade.qty_total:.8f}",
                "qty_main": f"{trade.qty_main:.8f}",
                "qty_runner": f"{trade.qty_runner:.8f}",
                "risk_pct": f"{trade.risk_pct:.4f}",
                "risk_usd": f"{trade.risk_usd:.4f}",
                "notional_usd": f"{(trade.qty_total*trade.entry):.4f}",
                "exit_type": exit_type,
                "exit_reason": exit_reason,
                "exit_price": f"{exit_px:.8f}",
                "exit_r": f"{exit_r:.4f}",
                "pnl_usd": f"{pnl:.4f}",
                "fees_usd": f"{fees:.4f}",
                "mfe_r": f"{trade.mfe_r:.4f}",
                "mae_r": f"{trade.mae_r:.4f}",
                "bars_in_trade": str(trade.bars_in_trade),
                "ambiguous_bar": "0",
                "x_mfe_lock_r": str(x_mfe_lock_r),
            }
            log_trade(row)
            trades_out.append({
                "exit_type": exit_type,
                "exit_r": float(exit_r),
                "pnl_usd": float(pnl - fees),
                "fees_usd": float(fees),
                "mfe_r": float(trade.mfe_r),
                "x_mfe_lock_r": float(x_mfe_lock_r),
            })
            trade = None
            continue

        # OPEN
        if trade is None and str(_get(res.exec_plan, "action", "")).upper() == "OPEN":
            side = str(_get(res.scenario, "side", "")).upper()
            if side not in ("LONG","SHORT"):
                continue

            entry_px_raw = last_close

            # Build TML at open time
            tml = build_tml(
                htf_df=hdf,
                ltf_df=ldf,
                state=res.state,
                entry={"action":"READY","side":side,"price":entry_px_raw},
                conf_final=res.conf_final,
            )

            if not getattr(tml, "is_valid", True) or tml.sl is None or not getattr(tml, "targets", []):
                blocked_opens += 1
                continue

            sl = float(tml.sl.price)
            tp1 = float(tml.targets[0].price) if len(tml.targets) > 0 else 0.0
            tp2 = float(tml.targets[1].price) if len(tml.targets) > 1 else 0.0

            # TML invariants hard-check
            if side == "LONG":
                ok = (sl < entry_px_raw < tp1) and (tp2 == 0.0 or tp1 <= tp2)
            else:
                ok = (tp1 < entry_px_raw < sl) and (tp2 == 0.0 or tp2 <= tp1)
            if not ok:
                blocked_opens += 1
                continue

            cap = res.capital
            risk_pct = float(_get(cap, "risk_pct", 0.0) or 0.0)
            leverage = float(_get(cap, "leverage", 0.0) or 0.0)
            position_usd = float(_get(cap, "position_usd", 0.0) or 0.0)
            if risk_pct <= 0:
                continue

            entry_px = apply_slippage(side, entry_px_raw, slippage_bps, is_entry=True)

            qty_total, risk_usd_eff, _ = compute_position_size(
                equity=equity,
                entry=entry_px,
                sl=sl,
                risk_pct=risk_pct,
                position_usd=position_usd,
                leverage=leverage,
            )
            if qty_total <= 0:
                continue

            qty_main = qty_total
            qty_runner = 0.0
            if runner_enabled and tp2 != 0.0 and run_frac > 0:
                qty_main = qty_total * tp1_frac
                qty_runner = qty_total * run_frac

            did = str(_get(res.scenario, "decision_id", "")) or utc_iso()
            trade = TradeSim(
                symbol=args.symbol,
                side=side,
                decision_id=did,
                entry=entry_px,
                sl=sl,
                tp1=tp1,
                tp2=tp2,
                opened_ts=utc_iso(),
                risk_pct=risk_pct,
                risk_usd=risk_usd_eff,
                qty_total=qty_total,
                qty_main=qty_main,
                qty_runner=qty_runner,
            )

            # Pay entry fee immediately (entry-side commission)
            entry_fee = fee_usd(commission_bps, qty_total * entry_px)
            equity -= entry_fee
            now = utc_iso()
            equity_curve.append((now, equity))
            log_eq(now, equity)

        # scenario log
        blockers = list(getattr(res, "blockers", []) or [])
        log_scenario(utc_iso(), res, blockers)

    # If open at end: close at last close as TIME_END
    if trade is not None:
        exit_px = apply_slippage(trade.side, float(df_l["close"].iloc[-1]), slippage_bps, is_entry=False)
        exit_r = r_multiple(trade.side, trade.entry, trade.sl, exit_px)
        qty_to_close = trade.qty_total if not trade.tp1_taken else trade.qty_runner
        pnl = pnl_usd(trade.side, qty_to_close, trade.entry, exit_px)
        fees = fee_usd(commission_bps, qty_to_close * exit_px)
        equity += (pnl - fees)
        now = utc_iso()
        equity_curve.append((now, equity))
        log_eq(now, equity)
        trades_out.append({
            "exit_type": "TIME_END",
            "exit_r": float(exit_r),
            "pnl_usd": float(pnl - fees),
            "fees_usd": float(fees),
            "mfe_r": float(trade.mfe_r),
            "x_mfe_lock_r": float(x_mfe_lock_r),
        })

    metrics = compute_metrics(trades_out, equity_curve, ambiguous_bars=ambiguous_bars, blocked_opens=blocked_opens)
    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)

    report = {
        "run_id": run_id,
        "symbol": args.symbol,
        "from": args.date_from,
        "to": args.date_to,
        "htf": htf, "mtf": mtf, "ltf": ltf,
        "bar_fill_policy": bar_fill_policy,
        "commission_bps": commission_bps,
        "slippage_bps": slippage_bps,
        "exit": exit_cfg,
        "runner": runner_cfg,
        "notes": "Replay v2 money: qty sizing via risk_pct & SL distance; USD equity; exit taxonomy metrics; runner partial TP1.",
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"OK: {out_dir}")
    print(json.dumps(metrics, ensure_ascii=False))

if __name__ == "__main__":
    main()
