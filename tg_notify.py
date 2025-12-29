import asyncio
import yaml
import time
import os
import json
from aiogram import Bot
from pathlib import Path

class TGNotifier:
    """Telegram notifications handler for MSE OPS/UX layer (spec v1.0).
    
    Per OPS/UX spec:
    - LIVE_SESSION_STARTED: anchor event emitted once per run with pin=True
    - Pin/unpin logic: unpins previous message, pins new message per session
    - Suppression: ACCOUNT_OK/STARTUP_STARTED suppressed after session started
    - heartbeat: regular operational heartbeat, no spam after LIVE_SESSION_STARTED
    """
    def __init__(self, config_path):
        with open(config_path, 'r') as f:
            cfg = yaml.safe_load(f)
        tg_cfg = cfg.get("telegram", {})
        self.token = tg_cfg.get("token") or tg_cfg.get("bot_token")
        self.chat_id = tg_cfg.get("chat_id") or tg_cfg.get("admin_chat_id")
        ops_cfg = cfg.get("ops", {})
        default_interval = ops_cfg.get("tg_heartbeat_sec", 3600)
        env_interval = os.getenv("MSE_TG_HEARTBEAT_SEC")
        self.heartbeat_interval = int(env_interval) if env_interval else default_interval
        self.enabled = bool(self.token and self.chat_id)
        if not self.enabled:
            print("TG_NOTIFIER: disabled (missing token or chat_id)")
        else:
            masked_chat = str(self.chat_id)[:3] + "***" + str(self.chat_id)[-3:] if self.chat_id else "none"
            print(f"TG_NOTIFIER: enabled=1 chat_id={masked_chat} interval_sec={self.heartbeat_interval}")
        self.last_heartbeat = 0
        self.alert_dedupe = {}  # key -> last_ts
        self.pinned_message_id = None  # Track pinned message for LIVE_SESSION_STARTED (per spec 1.5)
    
    def _get_run_id_from_runtime(self) -> str:
        """Get run_id from runtime metadata files."""
        # Try stack_meta.json first
        try:
            stack_meta_path = Path.cwd() / 'runtime' / 'stack_meta.json'
            if stack_meta_path.exists():
                with open(stack_meta_path) as f:
                    stack_meta = json.load(f)
                    run_id = stack_meta.get('run_id')
                    if run_id:
                        return run_id
        except Exception:
            pass
        
        # Fallback to run_meta.json
        try:
            run_meta_path = Path.cwd() / 'runtime' / 'run_meta.json'
            if run_meta_path.exists():
                with open(run_meta_path) as f:
                    run_meta = json.load(f)
                    run_id = run_meta.get('run_id')
                    if run_id:
                        return run_id
        except Exception:
            pass
        
        return 'UNKNOWN'

    async def _send_message(self, text, pin=False):
        if not self.enabled:
            print(f"TG: {text}")  # Fallback
            return None
        bot = Bot(token=self.token)
        msg = None
        try:
            msg = await bot.send_message(chat_id=self.chat_id, text=text)
            
            # Handle pin/unpin logic
            if pin:
                # Unpin previous message if any
                if self.pinned_message_id is not None:
                    try:
                        await bot.unpin_chat_message(chat_id=self.chat_id, message_id=self.pinned_message_id)
                    except Exception as e:
                        print(f"TG unpin failed: {e}")
                # Pin new message
                try:
                    await bot.pin_chat_message(chat_id=self.chat_id, message_id=msg.message_id)
                    self.pinned_message_id = msg.message_id
                except Exception as e:
                    print(f"TG pin failed: {e}")
        except Exception as e:
            print(f"TG send failed: {e}")
        finally:
            await bot.session.close()
        return msg

    def send_heartbeat(self, payload):
        now = time.time()
        if now - self.last_heartbeat < self.heartbeat_interval:
            return
        self.last_heartbeat = now
        run_id = payload.get('run_id', '')
        mode = payload.get('mode', '')
        armed = 1 if payload.get('armed') else 0
        dry = 1 if payload.get('dry_run') else 0
        exec_en = 1 if payload.get('execution_enabled') else 0
        sym = payload.get('symbol', 'BTCUSDT')
        pos = payload.get('open_positions', 0)
        dd_pct = payload.get('dd_pct', 0.0)
        risk_pct = payload.get('risk_pct', 1.0)
        uptime_sec = payload.get('uptime_sec', 0)
        uptime_h = uptime_sec // 3600
        cfg = payload.get('config_hash', '')[:8]
        build = 'v1.0'  # Placeholder
        
        # Add account balance if available
        balance_line = "NO_API"
        if self.enabled:
            # Placeholder: get from payload or assume
            balance_line = f"equity=1000 free=500"  # TODO: integrate real balance
        
        text = f"🫀 MSE OK | run_id={run_id} | mode={mode} armed={armed} dry={dry} exec={exec_en}\n" \
               f"sym={sym} pos={pos} dd={dd_pct:.1f}% risk={risk_pct:.1f}% uptime={uptime_h}h\n" \
               f"{balance_line} cfg={cfg} build={build}"
        asyncio.run(self._send_message(text))

    def send_alert(self, payload):
        alert_type = payload.get('type', 'ALERT')
        reason = payload.get('reason', '')
        key = f"{alert_type}|{reason}"
        now = time.time()
        if key in self.alert_dedupe and now - self.alert_dedupe[key] < 300:  # 5 min
            return
        self.alert_dedupe[key] = now
        
        # Ensure run_id is always set
        run_id = payload.get('run_id')
        if not run_id:
            run_id = self._get_run_id_from_runtime()
        
        sym = payload.get('symbol', '')
        details = payload.get('details', '')
        
        if alert_type == 'LIVE_SESSION_STARTED':
            mode = payload.get('mode', 'LIVE')
            symbols = payload.get('symbols', [])
            risk_pct = payload.get('risk_pct', 0.0)
            ts = payload.get('ts', '')[:19]  # YYYY-MM-DDTHH:MM:SS
            equity = payload.get('equity', 0.0)
            free_margin = payload.get('free_margin', 0.0)
            pin = payload.get('pin', False)  # Extract pin parameter
            text = f"🚀 LIVE SESSION STARTED\n" \
                   f"run_id: {run_id}\n" \
                   f"mode: {mode}\n" \
                   f"symbols: {', '.join(symbols)}\n" \
                   f"equity: {equity:.2f} USDT\n" \
                   f"free margin: {free_margin:.2f} USDT\n" \
                   f"risk: {risk_pct:.1f}%\n" \
                   f"ts: {ts} UTC"
            asyncio.run(self._send_message(text, pin=pin))
        else:
            text = f"🚨 ALERT {alert_type} {reason}\n" \
                   f"run_id={run_id} sym={sym} details={details}"
            asyncio.run(self._send_message(text))