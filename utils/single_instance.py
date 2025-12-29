import os
import pathlib
import psutil
import json
from datetime import datetime, timezone

def acquire_lock(lock_file_path):
    lock_file = pathlib.Path(lock_file_path)
    if lock_file.exists():
        try:
            with open(lock_file, 'r') as f:
                data = json.load(f)
            pid = data.get('pid')
            if pid and psutil.pid_exists(pid):
                return False, f"Another instance running with PID {pid}"
            else:
                # Stale lock, remove
                lock_file.unlink()
        except Exception:
            lock_file.unlink()

    # Acquire lock
    data = {
        'pid': os.getpid(),
        'timestamp': datetime.now(timezone.utc).isoformat()
    }
    with open(lock_file, 'w') as f:
        json.dump(data, f)
    return True, "Lock acquired"

def release_lock(lock_file_path):
    lock_file = pathlib.Path(lock_file_path)
    if lock_file.exists():
        lock_file.unlink()