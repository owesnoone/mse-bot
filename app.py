from __future__ import annotations

import asyncio
import yaml
import os
import csv
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message

from data.feed import make_exchange, fetch_ohlcv_df
from core.mse import classify_state
from tg.bot import send_text
from tg.messages import format_state

# Derivatives (Binance USDT-M: funding + OI history + z-scores)
from data.derivatives import compute_deriv_features


def load_cfg(path: str = "config.yaml"):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def append_csv_row(path: str, header: list[str], row: list):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    file_exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not file_exists:
            w.writerow(header)
        w.writerow(row)


async def main():
    cfg = load_cfg()

    # --- Telegram config ---
    token = cfg["telegram"]["token"]
    chat_id = int(cfg["telegram"]["chat_id"])

    bot = Bot(token=token)
    dp = Dispatcher()

    # --- Exchange & market config (MUST be before handlers) ---
    ex_cfg = cfg["exchange"]
    ex = make_exchange(
        ex_cfg["name"],
        bool(ex_cfg.get("use_keys", False)),
        ex_cfg.get("api_key", ""),
        ex_cfg.get("api_secret", "")
    )

    market = cfg["market"]
    symbols = market["symbols"]
    htf = market["htf"]
    ltf = market["ltf"]
    limit = int(market["ohlcv_limit"])

    # --- Engine config ---
    eng = cfg["engine"]
    poll_s = int(eng["poll_seconds"])
    min_conf = int(eng["min_confidence_to_alert"])
    alert_on_change = bool(eng["alert_on_state_change"])

    # --- Derivatives config ---
    dcfg = cfg.get("derivatives", {})
    oi_tf = str(dcfg.get("oi_tf", "5m"))
    oi_limit = int(dcfg.get("oi_limit", 200))
    funding_limit = int(dcfg.get("funding_limit", 200))
    z_window = int(dcfg.get("z_window", 120))

    # --- Debug/CSV config ---
    dbg = cfg.get("debug", {})
    log_csv = bool(dbg.get("log_csv", True))
    csv_path = str(dbg.get("csv_path", "logs/mse.csv"))

    csv_header = [
        "ts_utc", "symbol", "state", "confidence",
        "htf", "htf_bias", "htf_impulse", "htf_vol", "htf_comp",
        "ltf", "ltf_bias", "ltf_impulse", "ltf_vol", "ltf_comp",
        "entry", "reason",
        "funding_now", "funding_z",
        "oi_now", "oi_change", "oi_z",
        "source"
    ]

    last_state = {s: None for s in symbols}
    last_lfeat = {s: None for s in symbols}

    # --- Entry readiness helper ---
    def entry_status(state, hfeat, lfeat, prev_lfeat) -> str:
        if prev_lfeat is None:
            return "ENTRY: WAIT (no history yet)"

        d_imp = prev_lfeat.impulse - lfeat.impulse
        d_vol = lfeat.vol_conf - prev_lfeat.vol_conf

        if state.value == "PULLBACK_DOWN":
            if (lfeat.bias <= 0) and (d_imp > 0.25) and (d_vol > 0.10) and (lfeat.vol_conf > 0.35):
                return "ENTRY: READY (pullback exhausted)"
            return "ENTRY: WAIT (pullback ongoing)"

        if state.value == "PULLBACK_UP":
            if (lfeat.bias >= 0) and (d_imp > 0.25) and (d_vol > 0.10) and (lfeat.vol_conf > 0.35):
                return "ENTRY: READY (pullback exhausted)"
            return "ENTRY: WAIT (pullback ongoing)"

        if state.value == "TREND_DOWN":
            if lfeat.bias == -1 and lfeat.vol_conf > 0.7:
                return "ENTRY: READY (trend continuation)"
            return "ENTRY: WAIT (needs LTF confirm)"

        if state.value == "TREND_UP":
            if lfeat.bias == +1 and lfeat.vol_conf > 0.7:
                return "ENTRY: READY (trend continuation)"
            return "ENTRY: WAIT (needs LTF confirm)"

        return "ENTRY: WAIT"

    def no_trade_reason(state, conf: int, entry: str, hfeat, lfeat) -> str | None:
        # Show reason if not ready OR low confidence
        if ("READY" in (entry or "")) and conf >= 40:
            return None

        reasons = []

        if "WAIT" in (entry or ""):
            reasons.append("Entry not ready")

        if lfeat.vol_conf < 0.6:
            reasons.append(f"Low LTF volume ({lfeat.vol_conf:.2f})")

        if hfeat.compression > 1.6:
            reasons.append(f"High HTF volatility (comp={hfeat.compression:.2f})")

        if conf < 20:
            reasons.append("Low confidence / no edge")

        return "; ".join(reasons) if reasons else "No edge"

    def get_derivs_for(symbol_tv: str):
        # Always safe-wrap; do not break the bot if derivatives fetch fails
        try:
            der = compute_deriv_features(
                symbol_tv,
                oi_period=oi_tf,
                oi_limit=oi_limit,
                funding_limit=funding_limit,
                z_window=z_window
            )
            return der, None
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    # --- Handlers ---
    @dp.message(F.text.in_({"/start", "/id"}))
    async def cmd_id(msg: Message):
        await msg.answer(f"chat_id = {msg.chat.id}")

    @dp.message(F.text.startswith("/state"))
    async def cmd_state(msg: Message):
        parts = (msg.text or "").split(maxsplit=1)
        symbol = parts[1].strip() if len(parts) > 1 else symbols[0]

        if symbol not in symbols:
            await msg.answer(
                f"Unknown symbol: {symbol}\n"
                f"Available: {', '.join(symbols)}"
            )
            return

        try:
            hdf = fetch_ohlcv_df(ex, symbol, htf, limit)
            ldf = fetch_ohlcv_df(ex, symbol, ltf, limit)
            state, conf, hfeat, lfeat = classify_state(hdf, ldf)

            entry = entry_status(state, hfeat, lfeat, last_lfeat.get(symbol))
            last_lfeat[symbol] = lfeat
            reason = no_trade_reason(state, conf, entry, hfeat, lfeat)

            await msg.answer(format_state(symbol, state, conf, entry, reason))
        except Exception as e:
            await msg.answer(f"State error: {type(e).__name__}: {e}")

    @dp.message(F.text.startswith("/debug"))
    async def cmd_debug(msg: Message):
        parts = (msg.text or "").split(maxsplit=1)
        symbol = parts[1].strip() if len(parts) > 1 else symbols[0]

        if symbol not in symbols:
            await msg.answer(
                f"Unknown symbol: {symbol}\n"
                f"Available: {', '.join(symbols)}"
            )
            return

        try:
            hdf = fetch_ohlcv_df(ex, symbol, htf, limit)
            ldf = fetch_ohlcv_df(ex, symbol, ltf, limit)
            state, conf, hfeat, lfeat = classify_state(hdf, ldf)

            entry = entry_status(state, hfeat, lfeat, last_lfeat.get(symbol))
            last_lfeat[symbol] = lfeat
            reason = no_trade_reason(state, conf, entry, hfeat, lfeat) or "-"

            der, der_err = get_derivs_for(symbol)
            if der is None:
                der_line = f"DERIV: error={der_err}"
                funding_now = funding_z = oi_now = oi_change = oi_z = 0.0
            else:
                der_line = (
                    f"DERIV: funding={der.funding_now:+.6f} z={der.funding_z:+.2f} | "
                    f"OI={der.oi_now:.2f} dOI={der.oi_change*100:+.2f}% z={der.oi_z:+.2f}"
                )
                funding_now = float(der.funding_now)
                funding_z = float(der.funding_z)
                oi_now = float(der.oi_now)
                oi_change = float(der.oi_change)
                oi_z = float(der.oi_z)

            text = (
                f"{symbol}\n"
                f"State: {state.value}\n"
                f"Confidence: {conf}/100\n"
                f"{entry}\n"
                f"NO_TRADE_REASON: {reason}\n\n"
                f"{der_line}\n\n"
                f"HTF({htf}): bias={hfeat.bias} impulse={hfeat.impulse:.2f} vol={hfeat.vol_conf:.2f} comp={hfeat.compression:.2f}\n"
                f"LTF({ltf}): bias={lfeat.bias} impulse={lfeat.impulse:.2f} vol={lfeat.vol_conf:.2f} comp={lfeat.compression:.2f}"
            )
            await msg.answer(text)

            if log_csv:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                append_csv_row(csv_path, csv_header, [
                    ts, symbol, state.value, conf,
                    htf, hfeat.bias, round(hfeat.impulse, 4), round(hfeat.vol_conf, 4), round(hfeat.compression, 4),
                    ltf, lfeat.bias, round(lfeat.impulse, 4), round(lfeat.vol_conf, 4), round(lfeat.compression, 4),
                    entry, reason,
                    round(funding_now, 8), round(funding_z, 4),
                    round(oi_now, 2), round(oi_change, 6), round(oi_z, 4),
                    "debug"
                ])

        except Exception as e:
            await msg.answer(f"Debug error: {type(e).__name__}: {e}")

    # --- Engine loop ---
    async def engine_loop():
        nonlocal chat_id
        while True:
            try:
                for s in symbols:
                    hdf = fetch_ohlcv_df(ex, s, htf, limit)
                    ldf = fetch_ohlcv_df(ex, s, ltf, limit)
                    state, conf, hfeat, lfeat = classify_state(hdf, ldf)

                    entry = entry_status(state, hfeat, lfeat, last_lfeat.get(s))
                    last_lfeat[s] = lfeat
                    reason = no_trade_reason(state, conf, entry, hfeat, lfeat) or "-"

                    der, _ = get_derivs_for(s)
                    if der is None:
                        funding_now = funding_z = oi_now = oi_change = oi_z = 0.0
                    else:
                        funding_now = float(der.funding_now)
                        funding_z = float(der.funding_z)
                        oi_now = float(der.oi_now)
                        oi_change = float(der.oi_change)
                        oi_z = float(der.oi_z)

                    if log_csv:
                        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                        append_csv_row(csv_path, csv_header, [
                            ts, s, state.value, conf,
                            htf, hfeat.bias, round(hfeat.impulse, 4), round(hfeat.vol_conf, 4), round(hfeat.compression, 4),
                            ltf, lfeat.bias, round(lfeat.impulse, 4), round(lfeat.vol_conf, 4), round(lfeat.compression, 4),
                            entry, reason,
                            round(funding_now, 8), round(funding_z, 4),
                            round(oi_now, 2), round(oi_change, 6), round(oi_z, 4),
                            "engine"
                        ])

                    should_alert = conf >= min_conf
                    if alert_on_change:
                        should_alert = should_alert and (last_state[s] != state)

                    if should_alert and chat_id != 0:
                        await send_text(bot, chat_id, format_state(s, state, conf, entry, reason))

                    last_state[s] = state

            except Exception as e:
                if chat_id != 0:
                    await send_text(bot, chat_id, f"Engine error: {type(e).__name__}: {e}")

            await asyncio.sleep(poll_s)

    asyncio.create_task(engine_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
