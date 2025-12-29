import json
import pathlib
import threading
import time
import csv
from datetime import datetime, timezone

class Heartbeat:
    def __init__(self, heartbeat_file, interval=30):
        self.heartbeat_file = pathlib.Path(heartbeat_file)
        self.interval = interval
        self.running = False
        self.thread = None
        self.payload = {}
        self.start_time = time.time()

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run)
        self.thread.daemon = True
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join()

    def update_payload(self, **kwargs):
        self.payload.update(kwargs)

    def _run(self):
        while self.running:
            self.write_heartbeat()
            # Emit unified event (placeholder)
            time.sleep(self.interval)

    def write_heartbeat(self):
        ts_utc = datetime.now(timezone.utc).isoformat()
        uptime_sec = int(time.time() - self.start_time)
        self.payload['ts_utc'] = ts_utc
        self.payload['uptime_sec'] = uptime_sec
        with open(self.heartbeat_file, 'w') as f:
            json.dump(self.payload, f)
        # Also log to csv
        log_file = pathlib.Path('logs/heartbeat_log.csv')
        log_file.parent.mkdir(exist_ok=True)
        fieldnames = ['ts_utc', 'mode', 'armed', 'dry_run', 'execution_enabled', 'config_hash', 'symbol', 'policy_count', 'open_positions', 'risk_pct', 'dd_pct', 'uptime_sec']
        with open(log_file, 'a', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            if f.tell() == 0:
                writer.writeheader()
            writer.writerow(self.payload)
        print(f"HEARTBEAT_OK ts_utc={ts_utc} uptime_sec={uptime_sec}")