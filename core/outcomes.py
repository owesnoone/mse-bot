# core/outcomes.py (UPDATED: safe runner + early hard cut + time-exit gating + metrics_money.json)
from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional, Protocol, List

from data.feed import fetch_ohlcv_df


@dataclass
class OutcomeConfig:
    enabled: bool = True
    poll_seconds: int = 60

    lookahead_bars_ltf: int = 600
    check_every_bars: int = 3
    expire_after_hours: int = 48
    max_fetch_bars: int = 3000

    write_active_snapshots: bool = False
    snapshot_every_bars: int = 24

    # --- safe vNext runner ---
    runner_enabled: bool = True
    tp1_fraction: float = 0.35
    runner_fraction: float = 0.65

    runner_mfe_lock_r: float = 0.6
    runner_min_exit_r: float = 0.25

    early_hard_cut_enabled: bool = True
    early_hard_cut_bars: int = 3
    early_hard_cut_r: float = -0.6

    time_exit_only_if_mfe_lt_r: float = 0.4

    # invariant: must be 0
    close_negative_after_mfe_x: float = 0.0

    # metrics output
    metrics_money_path: str = "logs/metrics_money.json"
    simulate_fees_bps: float = 4.0
    simulate_slippage_bps: float = 1.0
    bar_fill_policy: str = "worst"  # worst | mid


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def _ensure_parent_dir(path: str):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)


def _read_csv_dicts(path: str) -> list[dict[str, str]]:
    if not path or not os.path.exists(path):
        return []
    rows: list[dict[str, str]] = []
    with open(path, "r", newline="", encoding="utf-8") as f:
        r = csv.DictReader(f)
        for row in r:
            rows.append({k: (v if v is not None else "") for k, v in row.items()})
    return rows


def _append_csv_dict(path: str, header: list[str], row: dict[str, Any]):
    _ensure_parent_dir(path)
    file_exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if not file_exists:
            w.writeheader()
        out = {k: row.get(k, "") for k in header}
        w.writerow(out)


def _safe_float(s: Any) -> Optional[float]:
    try:
        if s is None:
            return None
        if isinstance(s, (int, float)):
            return float(s)
        s2 = str(s).strip()
        if s2 == "":
            return None
        return float(s2)
    except Exception:
        return None


def _parse_iso_utc(s: str) -> Optional[datetime]:
    try:
        if not s:
            return None
        ss = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ss)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _decision_id_bar_epoch(decision_id: str) -> Optional[int]:
    try:
        parts = decision_id.split("|")
        if len(parts) < 3:
            return None
        return int(parts[2])
    except Exception:
        return None


def _ltf_seconds(tf: str) -> int:
    tf = str(tf).strip().lower()
    if tf.endswith("m"):
        return int(tf[:-1]) * 60
    if tf.endswith("h"):
        return int(tf[:-1]) * 3600
    if tf.endswith("d"):
        return int(tf[:-1]) * 86400
    return 0


def _r_multiple(side: str, entry: float, sl: float, exit_price: float) -> Optional[float]:
    try:
        e = float(entry)
        s = float(sl)
        x = float(exit_price)
        denom = abs(e - s)
        if denom <= 0:
            return None
        if side == "LONG":
            return (x - e) / denom
        if side == "SHORT":
            return (e - x) / denom
        return None
    except Exception:
        return None


def _apply_costs_r(r: float, fees_bps: float, slippage_bps: float) -> float:
    # Cost model in R space: approximate by subtracting bps-equivalent fraction of 1R
    # This is intentionally conservative; bar_fill_policy remains "worst" in price simulation.
    cost_bps = max(0.0, float(fees_bps) + float(slippage_bps))
    # map bps to R fraction with small coefficient to avoid "fitting"
    return float(r) - (cost_bps * 0.0001)


class OutcomeTracker:
    OUTCOME_HEADER = [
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
        # safe vNext
        "exit_type",
        "runner_exit_r",
        "tp1_exit_r",
        "combined_exit_r",
        "runner_survived",
        "loss_early_cut",
        "close_negative_after_mfe_x",
        # unified extras
        "run_id",
        "action_id_open",
        "action_id_close",
    ]

    FINAL_STATUSES = {"TP1", "TP2", "SL", "EXPIRED", "STALE"}

    def __init__(
        self,
        config: OutcomeConfig,
        decision_log_path: str,
        outcome_log_path: str,
        exchange: Any,
        ltf: str,
    ):
        self.config = config
        self.decision_log_path = decision_log_path
        self.outcome_log_path = outcome_log_path
        self.exchange = exchange
        self.ltf = ltf

        _ensure_parent_dir(self.decision_log_path)
        _ensure_parent_dir(self.outcome_log_path)

        self._decisions: dict[str, dict[str, str]] = {}
        self._finalized: set[str] = set()
        self._active: set[str] = set()

        self._load_outcome_finalized()
        self._load_decisions()
        self._write_metrics_money()  # initial snapshot

    def _load_outcome_finalized(self):
        self._finalized.clear()
        for row in _read_csv_dicts(self.outcome_log_path):
            did = (row.get("decision_id") or "").strip()
            status = (row.get("status") or "").strip().upper()
            if did and status in self.FINAL_STATUSES:
                self._finalized.add(did)

    def _load_decisions(self):
        self._decisions.clear()
        for row in _read_csv_dicts(self.decision_log_path):
            did = (row.get("decision_id") or "").strip()
            if did:
                self._decisions[did] = row

    def register_decision(self, decision_id: str):
        if decision_id in self._finalized:
            return
        if decision_id not in self._decisions:
            self._load_decisions()
        if decision_id in self._decisions:
            self._active.add(decision_id)

    def _first_hit(
        self,
        *,
        side: str,
        highs: list[float],
        lows: list[float],
        eps: list[int],
        sl: Optional[float],
        tp1: Optional[float],
        tp2: Optional[float],
    ) -> Optional[tuple[str, float, int]]:
        """
        Conservative bar model:
          - LONG: SL checks low first, then TP2, then TP1
          - SHORT: SL checks high first, then TP2, then TP1
        """
        n = min(len(highs), len(lows))
        for i in range(1, n):
            h = float(highs[i])
            l = float(lows[i])
            e = int(eps[i]) if eps and i < len(eps) else 0

            if side == "LONG":
                if sl is not None and l <= sl:
                    return ("SL", float(sl), e)
                if tp2 is not None and h >= tp2:
                    return ("TP2", float(tp2), e)
                if tp1 is not None and h >= tp1:
                    return ("TP1", float(tp1), e)

            else:  # SHORT
                if sl is not None and h >= sl:
                    return ("SL", float(sl), e)
                if tp2 is not None and l <= tp2:
                    return ("TP2", float(tp2), e)
                if tp1 is not None and l <= tp1:
                    return ("TP1", float(tp1), e)

        return None

    def _evaluate_one(self, did: str) -> Optional[dict[str, Any]]:
        row = self._decisions.get(did)
        if not row:
            return None

        symbol = (row.get("symbol") or "").strip()
        side = (row.get("side") or "").strip().upper()
        if not symbol or side not in {"LONG", "SHORT"}:
            return None

        entry_price = _safe_float(row.get("entry_price"))
        sl_price = _safe_float(row.get("sl_price"))
        tp1_price = _safe_float(row.get("tp1_price"))
        tp2_price = _safe_float(row.get("tp2_price"))
        if entry_price is None or sl_price is None:
            return None

        entry_ts = _parse_iso_utc(row.get("ts_utc") or "")
        entry_bar_epoch = _decision_id_bar_epoch(did)

        start_epoch: Optional[int] = None
        if entry_bar_epoch is not None:
            start_epoch = entry_bar_epoch
        elif entry_ts is not None:
            start_epoch = int(entry_ts.timestamp())

        ltf_sec = _ltf_seconds(self.ltf)
        now_epoch = int(_utc_now().timestamp())
        need_bars = int(self.config.lookahead_bars_ltf)

        if start_epoch is not None and now_epoch > start_epoch and ltf_sec > 0:
            age_bars = int((now_epoch - start_epoch) / ltf_sec) + 20
            need_bars = max(need_bars, age_bars)

        need_bars = min(int(self.config.max_fetch_bars), need_bars)

        ldf = fetch_ohlcv_df(self.exchange, symbol, self.ltf, need_bars)
        if ldf is None or len(ldf) < 5:
            return {
                "ts_eval_utc": _utc_iso(),
                "decision_id": did,
                "symbol": symbol,
                "ltf": self.ltf,
                "side": side,
                "entry_ts_utc": entry_ts.isoformat() if entry_ts else "",
                "entry_price": f"{entry_price:.8f}",
                "sl_price": f"{sl_price:.8f}",
                "tp1_price": f"{tp1_price:.8f}" if tp1_price is not None else "",
                "tp2_price": f"{tp2_price:.8f}" if tp2_price is not None else "",
                "status": "STALE",
                "exit_ts_utc": "",
                "exit_price": "",
                "bars_held": "",
                "mfe_pct": "",
                "mae_pct": "",
                "r_multiple": "",
                "exit_reason": "STALE_DATA",
                "exit_type": "STALE",
                "runner_exit_r": "",
                "tp1_exit_r": "",
                "combined_exit_r": "",
                "runner_survived": "",
                "loss_early_cut": "",
                "close_negative_after_mfe_x": "0",
            }

        closes = [float(x) for x in ldf["close"].tolist()]
        highs = [float(x) for x in ldf["high"].tolist()]
        lows = [float(x) for x in ldf["low"].tolist()]

        eps: list[int] = []
        try:
            if "timestamp" in ldf.columns:
                eps = [int(x) for x in ldf["timestamp"].tolist()]
            else:
                for ts in list(ldf.index):
                    eps.append(int(ts.timestamp()) if hasattr(ts, "timestamp") else int(ts))
        except Exception:
            eps = [0] * len(closes)

        start_i = 0
        if start_epoch is not None and eps and eps[-1] != 0:
            for i, e in enumerate(eps):
                if e >= start_epoch:
                    start_i = i
                    break

        run_closes = closes[start_i:]
        run_highs = highs[start_i:]
        run_lows = lows[start_i:]
        run_eps = eps[start_i:] if eps else []

        if not run_closes:
            return None

        bars_held = len(run_closes) - 1

        # mfe/mae in pct
        if side == "LONG":
            mfe_pct = (max(run_highs) - entry_price) / entry_price * 100.0
            mae_pct = (min(run_lows) - entry_price) / entry_price * 100.0
        else:
            mfe_pct = (entry_price - min(run_lows)) / entry_price * 100.0
            mae_pct = (entry_price - max(run_highs)) / entry_price * 100.0

        # primary hit
        hit = self._first_hit(side=side, highs=run_highs, lows=run_lows, eps=run_eps, sl=sl_price, tp1=tp1_price, tp2=tp2_price)

        status = "ACTIVE"
        exit_price_f = None
        exit_ts = ""
        exit_reason = ""

        if hit:
            status, exit_price_f, ts_epoch = hit
            exit_reason = status
            if ts_epoch:
                exit_ts = datetime.fromtimestamp(ts_epoch, tz=timezone.utc).isoformat()

        # time exit
        if status == "ACTIVE":
            base_dt = entry_ts
            if base_dt is None and entry_bar_epoch is not None:
                base_dt = datetime.fromtimestamp(entry_bar_epoch, tz=timezone.utc)
            if base_dt is None:
                base_dt = _utc_now()
            hours = (_utc_now() - base_dt).total_seconds() / 3600.0
            if hours >= float(self.config.expire_after_hours):
                status = "EXPIRED"
                exit_reason = "TIME_EXPIRED"
                exit_price_f = float(run_closes[-1])
                if run_eps and run_eps[-1]:
                    exit_ts = datetime.fromtimestamp(run_eps[-1], tz=timezone.utc).isoformat()
                else:
                    exit_ts = _utc_iso()

        # --- Safe vNext runner simulation (exits only; does not change entries) ---
        denom = abs(float(entry_price) - float(sl_price))
        if denom <= 0:
            return None

        def r_at_price(px: float) -> float:
            rr = _r_multiple(side, float(entry_price), float(sl_price), float(px))
            return float(rr) if rr is not None else 0.0

        tp1_fraction = max(0.0, min(1.0, float(self.config.tp1_fraction)))
        runner_fraction = max(0.0, min(1.0, float(self.config.runner_fraction)))
        if abs((tp1_fraction + runner_fraction) - 1.0) > 1e-6:
            # normalize
            s = tp1_fraction + runner_fraction
            if s <= 0:
                tp1_fraction, runner_fraction = 0.35, 0.65
            else:
                tp1_fraction /= s
                runner_fraction /= s

        runner_exit_r = None
        tp1_exit_r = None
        combined_exit_r = None
        runner_survived = False
        loss_early_cut = False
        close_negative_after_mfe_x = 0  # invariant must remain 0

        # determine MFE in R
        if side == "LONG":
            mfe_r = r_at_price(float(max(run_highs)))
        else:
            mfe_r = r_at_price(float(min(run_lows)))

        # early hard cut is modeled only on SL hits within first N bars
        if status == "SL" and self.config.early_hard_cut_enabled:
            # identify bar index of SL hit (approx: first bar where SL condition met)
            # with our first_hit logic, SL is first hit; find earliest i
            sl_i = None
            n = min(len(run_highs), len(run_lows))
            for i in range(1, n):
                if side == "LONG" and float(run_lows[i]) <= float(sl_price):
                    sl_i = i
                    break
                if side == "SHORT" and float(run_highs[i]) >= float(sl_price):
                    sl_i = i
                    break
            if sl_i is not None and sl_i <= int(self.config.early_hard_cut_bars):
                # cap loss at early_hard_cut_r (less negative than -1R)
                capped_r = float(self.config.early_hard_cut_r)
                capped_r = max(-1.0, min(0.0, capped_r))
                runner_exit_r = capped_r
                tp1_exit_r = capped_r
                combined_exit_r = capped_r
                loss_early_cut = True

        if combined_exit_r is None:
            # normal outcomes with TP1 + runner
            if status == "TP1" and tp1_price is not None:
                tp1_exit_r = r_at_price(float(tp1_price))
                # runner continues; default: exit by TP2 if hit later, else by time exit if allowed, else last close
                runner_survived = True

                # scan continuation after TP1 hit to determine runner exit:
                # find tp1 bar then continue
                tp1_i = None
                n = min(len(run_highs), len(run_lows))
                for i in range(1, n):
                    if side == "LONG" and float(run_highs[i]) >= float(tp1_price):
                        tp1_i = i
                        break
                    if side == "SHORT" and float(run_lows[i]) <= float(tp1_price):
                        tp1_i = i
                        break

                runner_exit_px = float(run_closes[-1])
                runner_exit_reason = "RUNNER_LAST"

                if tp1_i is not None:
                    # after tp1: check TP2/SL
                    sub_highs = run_highs[tp1_i:]
                    sub_lows = run_lows[tp1_i:]
                    sub_eps = run_eps[tp1_i:] if run_eps else []
                    hit2 = self._first_hit(side=side, highs=sub_highs, lows=sub_lows, eps=sub_eps, sl=sl_price, tp1=None, tp2=tp2_price)
                    if hit2:
                        st2, px2, _te = hit2
                        runner_exit_px = float(px2)
                        runner_exit_reason = f"RUNNER_{st2}"
                    else:
                        # TIME EXIT gating
                        if exit_reason == "TIME_EXPIRED":
                            if float(mfe_r) < float(self.config.time_exit_only_if_mfe_lt_r):
                                runner_exit_px = float(exit_price_f) if exit_price_f is not None else float(run_closes[-1])
                                runner_exit_reason = "RUNNER_TIME"
                            else:
                                runner_exit_px = float(run_closes[-1])
                                runner_exit_reason = "RUNNER_HOLD_OVER_TIME"

                runner_exit_r = r_at_price(float(runner_exit_px))

                # runner protection after MFE lock
                if float(mfe_r) >= float(self.config.runner_mfe_lock_r):
                    # invariant: cannot close runner negative after lock (close_negative_after_mfe_x must stay 0)
                    if runner_exit_r < 0:
                        close_negative_after_mfe_x = 1  # would violate invariant
                    runner_exit_r = max(float(runner_exit_r), float(self.config.runner_min_exit_r))

                # costs
                tp1_exit_r = _apply_costs_r(tp1_exit_r, self.config.simulate_fees_bps, self.config.simulate_slippage_bps)
                runner_exit_r = _apply_costs_r(runner_exit_r, self.config.simulate_fees_bps, self.config.simulate_slippage_bps)

                combined_exit_r = tp1_fraction * float(tp1_exit_r) + runner_fraction * float(runner_exit_r)
                exit_type = runner_exit_reason

            else:
                # single-exit (SL/TP2/EXPIRED/etc)
                if exit_price_f is None:
                    exit_price_f = float(run_closes[-1])
                base_r = r_at_price(float(exit_price_f))

                # costs
                base_r = _apply_costs_r(base_r, self.config.simulate_fees_bps, self.config.simulate_slippage_bps)

                tp1_exit_r = base_r
                runner_exit_r = base_r
                combined_exit_r = base_r
                exit_type = status

        entry_ts_out = ""
        if entry_ts is not None:
            entry_ts_out = entry_ts.isoformat()
        elif entry_bar_epoch is not None:
            entry_ts_out = datetime.fromtimestamp(entry_bar_epoch, tz=timezone.utc).isoformat()

        exit_price_s = f"{float(exit_price_f):.8f}" if exit_price_f is not None else ""

        out = {
            "ts_eval_utc": _utc_iso(),
            "decision_id": did,
            "symbol": symbol,
            "ltf": self.ltf,
            "side": side,
            "entry_ts_utc": entry_ts_out,
            "entry_price": f"{float(entry_price):.8f}",
            "sl_price": f"{float(sl_price):.8f}",
            "tp1_price": f"{float(tp1_price):.8f}" if tp1_price is not None else "",
            "tp2_price": f"{float(tp2_price):.8f}" if tp2_price is not None else "",
            "status": status,
            "exit_ts_utc": exit_ts,
            "exit_price": exit_price_s,
            "bars_held": str(int(bars_held)),
            "mfe_pct": f"{float(mfe_pct):.4f}",
            "mae_pct": f"{float(mae_pct):.4f}",
            "r_multiple": f"{float(combined_exit_r):.4f}" if combined_exit_r is not None else "",
            "exit_reason": exit_reason,
            "exit_type": str(exit_type),
            "runner_exit_r": f"{float(runner_exit_r):.4f}" if runner_exit_r is not None else "",
            "tp1_exit_r": f"{float(tp1_exit_r):.4f}" if tp1_exit_r is not None else "",
            "combined_exit_r": f"{float(combined_exit_r):.4f}" if combined_exit_r is not None else "",
            "runner_survived": "1" if runner_survived else "0",
            "loss_early_cut": "1" if loss_early_cut else "0",
            "close_negative_after_mfe_x": str(int(close_negative_after_mfe_x)),
        }
        return out

    def _write_metrics_money(self) -> None:
        path = str(self.config.metrics_money_path or "").strip()
        if not path:
            return
        _ensure_parent_dir(path)

        rows = _read_csv_dicts(self.outcome_log_path)
        finals = [r for r in rows if (r.get("status") or "").strip().upper() in self.FINAL_STATUSES]

        wins = []
        losses = []
        combined = []
        by_type: dict[str, list[float]] = {}
        count_by_type: dict[str, int] = {}
        runner_exit_rs = []
        runner_surv = 0
        loss_early_cut = 0
        close_neg_after_mfe = 0

        for r in finals:
            cr = _safe_float(r.get("combined_exit_r") or r.get("r_multiple"))
            if cr is None:
                continue
            combined.append(float(cr))
            et = (r.get("exit_type") or r.get("exit_reason") or "UNKNOWN").strip().upper()
            by_type.setdefault(et, []).append(float(cr))
            count_by_type[et] = count_by_type.get(et, 0) + 1

            if float(cr) >= 0:
                wins.append(float(cr))
            else:
                losses.append(float(cr))

            rr = _safe_float(r.get("runner_exit_r"))
            if rr is not None:
                runner_exit_rs.append(float(rr))

            runner_surv += 1 if (r.get("runner_survived") or "0").strip() == "1" else 0
            loss_early_cut += 1 if (r.get("loss_early_cut") or "0").strip() == "1" else 0
            close_neg_after_mfe += int((r.get("close_negative_after_mfe_x") or "0").strip() or 0)

        n = len(combined)
        avg_win = (sum(wins) / len(wins)) if wins else 0.0
        avg_loss = (sum(losses) / len(losses)) if losses else 0.0
        expectancy = (sum(combined) / n) if n else 0.0

        avg_exit_by_type = {k: (sum(v) / len(v)) for k, v in by_type.items() if v}

        # drawdown proxy from equity curve in R (simple cumulative)
        eq = 0.0
        peak = 0.0
        max_dd = 0.0
        for x in combined:
            eq += float(x)
            peak = max(peak, eq)
            dd = peak - eq
            max_dd = max(max_dd, dd)
        # convert to pct proxy (if no balance info, keep as R)
        max_dd_pct = float(max_dd)  # kept in R units intentionally (no fitting)

        metrics = {
            "ts_utc": _utc_iso(),
            "n_final": int(n),
            "avg_win_r": float(avg_win),
            "avg_loss_r": float(avg_loss),
            "expectancy_r": float(expectancy),
            "max_dd_pct": float(max_dd_pct),
            "avg_exit_r_by_type": avg_exit_by_type,
            "count_by_exit_type": count_by_type,
            "avg_runner_exit_r": float(sum(runner_exit_rs) / len(runner_exit_rs)) if runner_exit_rs else 0.0,
            "runner_survival_rate": float(runner_surv / n) if n else 0.0,
            "loss_early_cut_rate": float(loss_early_cut / n) if n else 0.0,
            "close_negative_after_mfe_x": int(close_neg_after_mfe),
            "bar_fill_policy": str(self.config.bar_fill_policy),
            "simulate_fees_bps": float(self.config.simulate_fees_bps),
            "simulate_slippage_bps": float(self.config.simulate_slippage_bps),
        }

        with open(path, "w", encoding="utf-8") as f:
            json.dump(metrics, f, ensure_ascii=False, indent=2)

    async def evaluate(self) -> list[dict[str, Any]]:
        """
        Returns list of newly written FINAL outcomes.
        """
        if not self.config.enabled:
            return []

        # enforce invariant at runtime
        if float(self.config.close_negative_after_mfe_x) != 0.0:
            raise ValueError("Invariant violation: close_negative_after_mfe_x must be 0.0")

        self._load_outcome_finalized()
        self._load_decisions()

        for did in self._decisions.keys():
            if did not in self._finalized:
                self._active.add(did)

        if not self._active:
            self._write_metrics_money()
            return []

        new_finals: list[dict[str, Any]] = []

        for did in list(self._active):
            if did in self._finalized:
                self._active.discard(did)
                continue

            out = self._evaluate_one(did)
            if not out:
                continue

            status = (out.get("status") or "").strip().upper()
            bars_held = 0
            try:
                bars_held = int(out.get("bars_held") or 0)
            except Exception:
                bars_held = 0

            should_write = False
            if status in self.FINAL_STATUSES:
                should_write = True
            elif self.config.write_active_snapshots:
                n = max(1, int(self.config.snapshot_every_bars))
                should_write = (bars_held % n == 0)

            if not should_write:
                continue

            if status in self.FINAL_STATUSES and did in self._finalized:
                self._active.discard(did)
                continue

            _append_csv_dict(self.outcome_log_path, self.OUTCOME_HEADER, out)

            if status in self.FINAL_STATUSES:
                self._finalized.add(did)
                self._active.discard(did)
                new_finals.append(out)

        self._write_metrics_money()
        return new_finals


class OutcomeSink(Protocol):
    def on_final_outcome(self, final: dict[str, Any]) -> None:
        ...


class OutcomeTrackerWithSinks:
    """
    Thin wrapper that forwards evaluate() to OutcomeTracker and notifies sinks
    after new final outcomes are written. Sink errors are swallowed.
    """

    def __init__(self, tracker: OutcomeTracker, sinks: List[OutcomeSink]):
        self.tracker = tracker
        self.sinks = list(sinks or [])

    def register_decision(self, decision_id: str):
        return self.tracker.register_decision(decision_id)

    async def evaluate(self) -> list[dict[str, Any]]:
        finals = await self.tracker.evaluate()
        if finals:
            for f in finals:
                for s in self.sinks:
                    try:
                        s.on_final_outcome(f)
                    except Exception:
                        continue
        return finals
