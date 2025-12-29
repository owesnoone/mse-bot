import json
import pathlib
from datetime import datetime, timezone
from enum import Enum

class SafetyState(Enum):
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    KILLED = "KILLED"

class SafetyManager:
    def __init__(self, state_file_path):
        self.state_file = pathlib.Path(state_file_path)
        self.state = SafetyState.RUNNING
        self.reason = ""
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.last_ok_ts = self.timestamp
        self.error_count = 0
        self.load_state()

    def load_state(self):
        if self.state_file.exists():
            try:
                with open(self.state_file, 'r') as f:
                    data = json.load(f)
                self.state = SafetyState(data.get('state', 'RUNNING'))
                self.reason = data.get('reason', '')
                self.timestamp = data.get('timestamp', self.timestamp)
                self.last_ok_ts = data.get('last_ok_ts', self.last_ok_ts)
                self.error_count = data.get('error_count', 0)
            except Exception:
                pass

    def save_state(self):
        data = {
            'state': self.state.value,
            'reason': self.reason,
            'timestamp': self.timestamp,
            'last_ok_ts': self.last_ok_ts,
            'error_count': self.error_count
        }
        with open(self.state_file, 'w') as f:
            json.dump(data, f)

    def pause(self, reason):
        if self.state != SafetyState.KILLED:
            self.state = SafetyState.PAUSED
            self.reason = reason
            self.timestamp = datetime.now(timezone.utc).isoformat()
            self.save_state()
            # Emit event (placeholder)

    def kill(self, reason):
        self.state = SafetyState.KILLED
        self.reason = reason
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.save_state()
        # Emit event

    def resume(self):
        if self.state == SafetyState.PAUSED:
            self.state = SafetyState.RUNNING
            self.reason = ""
            self.timestamp = datetime.now(timezone.utc).isoformat()
            self.save_state()
            # Emit event

    def report_ok(self):
        self.last_ok_ts = datetime.now(timezone.utc).isoformat()
        self.error_count = 0
        self.save_state()

    def report_error(self):
        self.error_count += 1
        if self.error_count > 5:  # Configurable
            self.pause("Too many errors")
        self.save_state()

    def should_open_trade(self):
        return self.state == SafetyState.RUNNING