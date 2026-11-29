#!/usr/bin/env python3
"""
MSE Control Utility (msectl)
============================
One-click launcher for LIVE-lite trading + Telegram UI in WSL.

Usage:
  msectl start      [--ini launcher/launcher.ini]
  msectl stop       [--ini launcher/launcher.ini]
  msectl status     [--ini launcher/launcher.ini]
  msectl doctor     [--ini launcher/launcher.ini]
  msectl tail       [--ini launcher/launcher.ini]
  msectl acceptance [--ini launcher/launcher.ini]

Features:
- Auto preflight checks (structure, env, runtime flags, lock, guard, snapshot, TG import)
- Manages 2 processes in single tmux session: MSE service + TG UI
- Partial recovery: if TG dies but service lives, can restart only TG
- Multi-window tmux: [mse] window for service, [tg] window for telegram
- Stack metadata: runtime/stack_meta.json with run_id, pids, config_hash
- Graceful shutdown with escalation (30s service, 10s TG)
- Separate logging: runtime/logs/service.log and runtime/logs/tg.log
- Acceptance tests: automated A/B/C/D validation for stack launcher
"""

import sys
import os
import json
import subprocess
import time
import argparse
import configparser
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any, Tuple


class LauncherConfig:
    """Parse launcher.ini and expose settings."""
    
    def __init__(self, ini_path: str):
        self.config = configparser.ConfigParser()
        self.config.read(ini_path)
        self.ini_path = ini_path
    
    def get(self, section: str, key: str, default: Any = None) -> Any:
        try:
            if self.config.getboolean(section, key) in (True, False):
                return self.config.getboolean(section, key)
        except (configparser.NoOptionError, ValueError):
            pass
        try:
            return self.config.getint(section, key)
        except (configparser.NoOptionError, ValueError):
            pass
        try:
            val = self.config.get(section, key)
            return val if val else default
        except configparser.NoOptionError:
            return default
    
    @property
    def project_dir(self) -> str:
        setting = self.get('mse', 'project_dir')
        if not setting:
            return str(Path(__file__).resolve().parents[1])
        return str((Path(self.ini_path).resolve().parent / Path(setting)).resolve())
    
    @property
    def python_exe(self) -> str:
        return self.get('mse', 'python', 'python')
    
    @property
    def config_file(self) -> str:
        return self.get('mse', 'config', 'config.yaml')
    
    @property
    def profile(self) -> str:
        return self.get('mse', 'profile', 'owesnoone')
    
    @property
    def profiles_dir(self) -> str:
        return self.get('mse', 'profiles_dir', 'configs/profiles')
    
    @property
    def lock_path(self) -> str:
        return self.get('mse', 'lock_path', 'configs/config.lock.json')
    
    @property
    def prefer_file_secrets(self) -> bool:
        return self.get('mse', 'prefer_file_secrets', True)
    
    @property
    def live_lite(self) -> bool:
        return self.get('mode', 'live_lite', True)
    
    @property
    def tmux_session(self) -> str:
        return self.get('mode', 'tmux_session', 'mse_live')
    
    @property
    def force_clear_runtime(self) -> bool:
        return self.get('mode', 'force_clear_runtime', True)
    
    @property
    def require_lock(self) -> bool:
        return self.get('checks', 'require_lock', True)
    
    @property
    def run_guard(self) -> bool:
        return self.get('checks', 'run_guard', True)
    
    @property
    def require_fresh_snapshot(self) -> bool:
        return self.get('checks', 'require_fresh_snapshot', True)
    
    @property
    def runtime_dir(self) -> str:
        return self.get('paths', 'runtime_dir', 'runtime')
    
    @property
    def events_csv(self) -> str:
        return self.get('paths', 'events_csv', 'logs/events_unified.csv')
    
    @property
    def service_log(self) -> str:
        return self.get('paths', 'service_log', 'logs/service.log')
    
    @property
    def launcher_log(self) -> str:
        return self.get('paths', 'launcher_log', 'logs/launcher.log')
    
    @property
    def launcher_status(self) -> str:
        return self.get('paths', 'launcher_status', 'runtime/launcher_status.json')
    
    @property
    def max_snapshot_staleness_sec(self) -> int:
        return self.get('safety', 'max_snapshot_staleness_sec', 300)
    
    @property
    def max_heartbeat_staleness_sec(self) -> int:
        return self.get('safety', 'max_heartbeat_staleness_sec', 60)
    
    @property
    def tg_enabled(self) -> bool:
        return self.get('tg', 'tg_enabled', True)
    
    @property
    def tg_entrypoint(self) -> str:
        return self.get('tg', 'tg_entrypoint', 'python app.py')
    
    @property
    def tg_window(self) -> str:
        return self.get('tg', 'tg_window', 'tg')
    
    @property
    def service_window(self) -> str:
        return self.get('tg', 'service_window', 'mse')
    
    @property
    def service_log_path(self) -> str:
        return self.get('tg', 'service_log', 'runtime/logs/service.log')
    
    @property
    def tg_log_path(self) -> str:
        return self.get('tg', 'tg_log', 'runtime/logs/tg.log')
    
    @property
    def tg_graceful_timeout_sec(self) -> int:
        return self.get('tg', 'tg_graceful_timeout_sec', 10)
    
    @property
    def service_graceful_timeout_sec(self) -> int:
        return self.get('tg', 'service_graceful_timeout_sec', 30)
    
    @property
    def stack_meta_path(self) -> str:
        return os.path.join(self.project_dir, 'runtime', 'stack_meta.json')


class LauncherLogger:
    """Log launcher events to logs/launcher.log."""
    
    def __init__(self, log_path: str):
        self.log_path = log_path
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    
    def log(self, level: str, step: str, reason: str, recommendation: str = ""):
        ts = datetime.now(timezone.utc).isoformat(timespec='seconds') + 'Z'
        msg = f"{ts} {level} {step}: {reason}"
        if recommendation:
            msg += f" | Fix: {recommendation}"
        print(msg)
        with open(self.log_path, 'a') as f:
            f.write(msg + '\n')
    
    def info(self, step: str, reason: str):
        self.log("INFO", step, reason)
    
    def fail(self, step: str, reason: str, recommendation: str = ""):
        self.log("FAIL", step, reason, recommendation)


def check_project_structure(cfg: LauncherConfig, logger: LauncherLogger) -> bool:
    """A) Check project structure."""
    logger.info("PROJECT_STRUCT", "checking...")
    
    pdir = cfg.project_dir
    required = [
        cfg.config_file,
        'tools/run_service.py',
    ]
    if cfg.require_lock:
        required.append(cfg.lock_path)
    
    for path in required:
        full_path = os.path.join(pdir, path)
        if not os.path.exists(full_path):
            logger.fail("PROJECT_STRUCT", f"missing {path}", f"verify {pdir}/{path} exists")
            return False
    
    logger.info("PROJECT_STRUCT", "OK")
    return True


def check_environment(cfg: LauncherConfig, logger: LauncherLogger) -> bool:
    """B) Check Python environment and imports."""
    logger.info("ENVIRONMENT", "checking python imports...")
    
    required_modules = ['yaml', 'psutil', 'aiogram', 'ccxt']
    missing = []
    
    for module in required_modules:
        try:
            __import__(module)
        except ImportError:
            missing.append(module)
    
    if missing:
        logger.fail("ENVIRONMENT", f"missing modules: {', '.join(missing)}",
                    "run: pip install -r requirements.txt")
        return False
    
    logger.info("ENVIRONMENT", "OK")
    return True


def check_runtime_flags(cfg: LauncherConfig, logger: LauncherLogger) -> bool:
    """C) Check and manage runtime flags (pause, kill)."""
    logger.info("RUNTIME_FLAGS", f"checking (force_clear={cfg.force_clear_runtime})...")
    
    pdir = cfg.project_dir
    flags = [
        os.path.join(pdir, cfg.runtime_dir, 'pause'),
        os.path.join(pdir, cfg.runtime_dir, 'pause.auto'),
        os.path.join(pdir, cfg.runtime_dir, 'kill'),
        os.path.join(pdir, cfg.runtime_dir, 'kill.auto'),
    ]
    
    existing_flags = [f for f in flags if os.path.exists(f)]
    
    if existing_flags:
        if cfg.force_clear_runtime:
            for flag in existing_flags:
                try:
                    os.remove(flag)
                    logger.info("RUNTIME_FLAGS", f"cleared {os.path.basename(flag)}")
                except Exception as e:
                    logger.fail("RUNTIME_FLAGS", f"failed to clear {flag}: {e}",
                                f"manually delete {flag}")
                    return False
        else:
            logger.fail("RUNTIME_FLAGS", f"found flags: {[os.path.basename(f) for f in existing_flags]}",
                        "either clear force_clear_runtime=false and manually delete, or set force_clear_runtime=true")
            return False
    
    logger.info("RUNTIME_FLAGS", "OK")
    return True


def check_config_integrity(cfg: LauncherConfig, logger: LauncherLogger) -> bool:
    """D) Check CONFIG INTEGRITY (lock hash)."""
    if not cfg.require_lock:
        logger.info("CONFIG_INTEGRITY", "skipped (require_lock=false)")
        return True
    
    logger.info("CONFIG_INTEGRITY", "checking lock hash...")
    
    pdir = cfg.project_dir
    lock_path = os.path.join(pdir, cfg.lock_path)
    config_path = os.path.join(pdir, cfg.config_file)
    
    if not os.path.exists(lock_path):
        logger.fail("CONFIG_INTEGRITY", "lock file not found",
                    "run in REPLAY mode with --update_lock first, or rebuild configs/config.lock.json")
        return False
    
    if not os.path.exists(config_path):
        logger.fail("CONFIG_INTEGRITY", f"config {cfg.config_file} not found", "")
        return False
    
    # Simple check: lock file must exist and be parseable JSON
    try:
        with open(lock_path) as f:
            lock_data = json.load(f)
        # Check for resolved_config_hash (primary) or hash (fallback)
        if 'resolved_config_hash' not in lock_data and 'hash' not in lock_data:
            logger.fail("CONFIG_INTEGRITY", "lock missing hash field", "rebuild lock file")
            return False
    except Exception as e:
        logger.fail("CONFIG_INTEGRITY", f"lock parse error: {e}", "rebuild lock file")
        return False
    
    logger.info("CONFIG_INTEGRITY", "OK")
    return True


def check_guard(cfg: LauncherConfig, logger: LauncherLogger) -> bool:
    """E) Run LIVE-lite guard."""
    if not cfg.run_guard:
        logger.info("GUARD", "skipped (run_guard=false)")
        return True
    
    logger.info("GUARD", "running live_lite_guard...")
    
    pdir = cfg.project_dir
    os.chdir(pdir)
    
    cmd = [
        cfg.python_exe, '-m', 'tools.live_lite_guard',
        '--config', cfg.config_file,
        '--profile', cfg.profile,
    ]
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            logger.fail("GUARD", f"guard check failed", f"output: {result.stderr}")
            return False
    except subprocess.TimeoutExpired:
        logger.fail("GUARD", "guard check timeout", "check exchange API connectivity")
        return False
    except Exception as e:
        logger.fail("GUARD", f"guard error: {e}", "")
        return False
    
    logger.info("GUARD", "OK")
    return True


def check_snapshot_freshness(cfg: LauncherConfig, logger: LauncherLogger) -> bool:
    """F) Check snapshot freshness."""
    if not cfg.require_fresh_snapshot:
        logger.info("SNAPSHOT", "skipped (require_fresh_snapshot=false)")
        return True
    
    logger.info("SNAPSHOT", "checking freshness...")
    
    pdir = cfg.project_dir
    snapshot_path = os.path.join(pdir, cfg.runtime_dir, 'account_snapshot.json')
    
    if not os.path.exists(snapshot_path):
        logger.fail("SNAPSHOT", "account_snapshot.json not found",
                    "run snapshot scheduler or call API first (wait ~10 seconds after LIVE started)")
        return False
    
    try:
        with open(snapshot_path) as f:
            snap = json.load(f)
        if 'ts_utc' not in snap:
            logger.fail("SNAPSHOT", "snapshot missing 'ts_utc'", "regenerate snapshot")
            return False
        
        snap_ts = datetime.fromisoformat(snap['ts_utc'].replace('Z', '+00:00')).timestamp()
        now_ts = datetime.now(timezone.utc).timestamp()
        age_sec = int(now_ts - snap_ts)
        
        if age_sec > cfg.max_snapshot_staleness_sec:
            logger.fail("SNAPSHOT", f"snapshot stale (age={age_sec}s max={cfg.max_snapshot_staleness_sec}s)",
                        "check if LIVE is running and heartbeating")
            return False
    except Exception as e:
        logger.fail("SNAPSHOT", f"snapshot parse error: {e}", "delete and regenerate snapshot")
        return False
    
    logger.info("SNAPSHOT", f"OK (age={age_sec}s)")
    return True


def check_tg_import(cfg: LauncherConfig, logger: LauncherLogger) -> bool:
    """G) Check TG app.py can be imported."""
    if not cfg.tg_enabled:
        logger.info("TG_CHECK", "skipped (tg_enabled=false)")
        return True
    
    logger.info("TG_CHECK", "checking app.py import...")
    
    pdir = cfg.project_dir
    
    try:
        # Simple Python import test (works on any platform)
        # Change to project directory and try import
        original_cwd = os.getcwd()
        os.chdir(pdir)
        
        try:
            # Try to import app module
            import sys
            if pdir not in sys.path:
                sys.path.insert(0, pdir)
            
            # Import app to verify no syntax errors
            import app  # noqa
            
            logger.info("TG_CHECK", "OK")
            return True
        except ImportError as e:
            logger.fail("TG_CHECK", f"app import failed: {e}",
                        "fix import errors in app.py or .env")
            return False
        except Exception as e:
            logger.fail("TG_CHECK", f"app import error: {e}",
                        "check app.py for syntax errors")
            return False
        finally:
            os.chdir(original_cwd)
    
    except Exception as e:
        logger.fail("TG_CHECK", f"app.py import error: {e}", "check Python environment")
        return False


def check_tmux_installed(logger: LauncherLogger) -> bool:
    """Check if tmux is installed."""
    try:
        subprocess.run(['tmux', '-V'], capture_output=True, timeout=5, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        logger.fail("TMUX", "tmux not installed", "run: sudo apt install -y tmux")
        return False


def tmux_session_alive(session_name: str) -> bool:
    """Check if tmux session exists and has live panes."""
    try:
        # Ensure tmux server is running (creates server if needed)
        subprocess.run(
            ['tmux', 'list-sessions'],
            capture_output=True, text=True, timeout=5
        )
        
        # Check if our session exists
        result = subprocess.run(
            ['tmux', 'list-sessions', '-F', '#{session_name}:#{window_name}'],
            capture_output=True, text=True, timeout=5
        )
        sessions = result.stdout.strip().split('\n') if result.stdout.strip() else []
        # Look for session that starts with our name
        return any(s.startswith(f'{session_name}:') for s in sessions)
    except Exception:
        return False


def tmux_window_exists(session: str, window: str) -> bool:
    """Check if a specific window exists in tmux session."""
    try:
        result = subprocess.run(
            ['tmux', 'list-windows', '-t', session, '-F', '#{window_name}'],
            capture_output=True, text=True, timeout=5
        )
        windows = result.stdout.strip().split('\n') if result.stdout.strip() else []
        return window in windows
    except Exception:
        return False


def tmux_window_has_process(session: str, window: str, pattern: str) -> bool:
    """Check if a window has a process matching pattern."""
    try:
        # Use pgrep to find process by pattern
        result = subprocess.run(
            ['pgrep', '-f', pattern],
            capture_output=True, text=True, timeout=5
        )
        return result.returncode == 0
    except Exception:
        return False


def get_tmux_pane_command(session: str, window: str) -> Optional[str]:
    """Get the command running in a specific pane."""
    try:
        result = subprocess.run(
            ['tmux', 'capture-pane', '-t', f'{session}:{window}', '-p'],
            capture_output=True, text=True, timeout=5
        )
        # Extract command from pane output (simplistic)
        if result.stdout:
            # Return first line that looks like a command
            for line in result.stdout.split('\n'):
                line = line.strip()
                if line and not line.startswith('$'):
                    return line
        return None
    except Exception:
        return None


def generate_config_hash(cfg: LauncherConfig) -> str:
    """Generate hash of config for metadata."""
    import hashlib
    config_str = f"{cfg.config_file}:{cfg.profile}:{cfg.live_lite}"
    return hashlib.md5(config_str.encode()).hexdigest()[:8]


def generate_run_id(prefix: str = "LIVE") -> str:
    """Generate unique run_id with UTC timestamp.
    
    Format: PREFIX_YYYYMMDD_HHMMSS
    Example: LIVE_20251229_184305
    """
    now_utc = datetime.now(timezone.utc)
    timestamp = now_utc.strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{timestamp}"


def write_stack_meta(cfg: LauncherConfig, service_pane_pids: list, tg_pane_pids: list, run_id: str, started_at_utc: str):
    """Write stack_meta.json with current state.
    
    Args:
        cfg: LauncherConfig instance
        service_pane_pids: List of service window pane PIDs
        tg_pane_pids: List of TG window pane PIDs
        run_id: Unique run identifier (LIVE_YYYYMMDD_HHMMSS)
        started_at_utc: ISO-8601 UTC timestamp when stack started
    """
    try:
        stack_meta = {
            'run_id': run_id,
            'started_at_utc': started_at_utc,
            'tmux_session': cfg.tmux_session,
            'service_window': cfg.service_window,
            'tg_window': cfg.tg_window,
            'profile': cfg.profile,
            'config_hash': generate_config_hash(cfg),
            'service_pane_pids': service_pane_pids,
            'tg_pane_pids': tg_pane_pids,
        }
        
        stack_meta_path = cfg.stack_meta_path
        Path(stack_meta_path).parent.mkdir(parents=True, exist_ok=True)
        
        with open(stack_meta_path, 'w') as f:
            json.dump(stack_meta, f, indent=2)
    except Exception as e:
        print(f"⚠️  Warning: failed to write stack_meta.json: {e}")


def read_stack_meta(cfg: LauncherConfig) -> Optional[Dict[str, Any]]:
    """Read stack_meta.json if it exists."""
    try:
        stack_meta_path = cfg.stack_meta_path
        if os.path.exists(stack_meta_path):
            with open(stack_meta_path) as f:
                return json.load(f)
    except Exception:
        pass
    return None


def read_run_meta(cfg: LauncherConfig) -> Optional[Dict[str, Any]]:
    """Read run_meta.json if it exists (fallback for run_id)."""
    try:
        run_meta_path = os.path.join(cfg.project_dir, 'runtime', 'run_meta.json')
        if os.path.exists(run_meta_path):
            with open(run_meta_path) as f:
                return json.load(f)
    except Exception:
        pass
    return None


def get_process_pid(pattern: str) -> Optional[int]:
    """Get PID of first process matching pattern."""
    try:
        result = subprocess.run(
            ['pgrep', '-f', pattern],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            pids = result.stdout.strip().split('\n')
            if pids:
                return int(pids[0])
    except Exception:
        pass
    return None


def tmux_get_window_pane_pids(session: str, window: str) -> list:
    """Get list of pane PIDs in a tmux window.
    
    Returns list of active pane PIDs, empty list if window doesn't exist.
    Uses tmux list-panes with #{pane_pid} format (native tmux source of truth).
    """
    try:
        result = subprocess.run(
            ['tmux', 'list-panes', '-t', f'{session}:{window}', '-F', '#{pane_pid}'],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            pids = []
            for line in result.stdout.strip().split('\n'):
                line = line.strip()
                if line and line.isdigit():
                    pids.append(int(line))
            return pids
        else:
            # Window doesn't exist or session doesn't exist
            return []
    except Exception:
        return []


def is_pid_alive(pid: int) -> bool:
    """Check if a process with given PID is alive.
    
    Uses os.kill(pid, 0) which is portable and doesn't send a signal,
    just checks if process exists (works in WSL/Linux/Darwin).
    """
    try:
        # Signal 0 doesn't actually kill, just checks if process exists
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        # Process doesn't exist
        return False
    except PermissionError:
        # Process exists but we don't have permission (still alive!)
        return True
    except Exception:
        # Any other error: assume dead
        return False


def tmux_window_is_alive(session: str, window: str) -> bool:
    """Check if a tmux window is alive (has at least one live pane process).
    
    This is the SOURCE OF TRUTH for process detection (tmux-native).
    - Gets pane PIDs from tmux
    - Checks if any PID is actually alive
    - Ignores pgrep/command patterns; trust tmux pane_pid
    """
    pane_pids = tmux_get_window_pane_pids(session, window)
    
    if not pane_pids:
        # No panes in window
        return False
    
    # Check if at least one pane process is alive
    for pid in pane_pids:
        if is_pid_alive(pid):
            return True
    
    # All panes dead
    return False


def cmd_start(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """START command: preflight → tmux launch with multi-window support."""
    logger.info("START", "=== PREFLIGHT CHECKS ===")
    
    checks = [
        ("Project structure", check_project_structure),
        ("Environment", check_environment),
        ("Runtime flags", check_runtime_flags),
        ("Config integrity", check_config_integrity),
        ("Guard", check_guard),
        ("Snapshot freshness", check_snapshot_freshness),
        ("TG import", check_tg_import),
    ]
    
    for name, check_func in checks:
        if not check_func(cfg, logger):
            logger.fail("START", f"preflight failed at '{name}'", "")
            return 2
    
    if not check_tmux_installed(logger):
        return 2
    
    pdir = cfg.project_dir
    os.chdir(pdir)
    
    # Check existing session state (SOURCE OF TRUTH)
    session_exists = tmux_session_alive(cfg.tmux_session)
    
    if session_exists:
        logger.info("START", f"session '{cfg.tmux_session}' exists, checking status...")
        
        # Use tmux-native detection (pane_pid based)
        service_alive = tmux_window_is_alive(cfg.tmux_session, cfg.service_window)
        tg_alive = tmux_window_is_alive(cfg.tmux_session, cfg.tg_window)
        
        if service_alive and tg_alive:
            logger.info("START", "both service and TG already running")
            print(f"\n✅ Stack already running: tmux attach -t {cfg.tmux_session}")
            return 1
        
        # Partial recovery: preserve run_id and started_at_utc
        logger.info("START", "partial recovery mode: restoring dead processes...")
        
        # Load existing metadata (MUST preserve run_id and started_at_utc)
        existing_meta = read_stack_meta(cfg)
        
        if not existing_meta or not existing_meta.get('run_id'):
            # Should not happen, but fallback: generate run_id once
            logger.info("START", "warning: no existing run_id, generating new one")
            run_id = generate_run_id()
            started_at_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        else:
            # PRESERVE existing run_id and started_at_utc (DO NOT regenerate)
            run_id = existing_meta['run_id']
            started_at_utc = existing_meta.get('started_at_utc', datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
            logger.info("START", f"preserving run_id: {run_id}")
        
        # Recover service window if dead
        if not service_alive:
            logger.info("START", "recovering dead service process...")
            # Remove old window if it exists
            if tmux_window_exists(cfg.tmux_session, cfg.service_window):
                subprocess.run(['tmux', 'kill-window', '-t', f'{cfg.tmux_session}:{cfg.service_window}'],
                             capture_output=True, timeout=5)
            
            # Create new service window and start service
            cmd = [
                cfg.python_exe, '-m', 'tools.run_service',
                '--config', cfg.config_file,
                '--profile', cfg.profile,
                '--profiles_dir', cfg.profiles_dir,
                '--lock_path', cfg.lock_path,
            ]
            if cfg.live_lite:
                cmd.append('--live_lite')
            if cfg.prefer_file_secrets:
                cmd.append('--prefer_file_secrets')
            
            cmd_str = ' '.join(cmd)
            try:
                subprocess.run(
                    ['tmux', 'new-window', '-t', cfg.tmux_session, '-n', cfg.service_window, cmd_str],
                    timeout=10, check=True, cwd=pdir
                )
                logger.info("START", "service window created and started")
                time.sleep(0.5)
            except Exception as e:
                logger.fail("START", f"failed to restart service: {e}", "")
                return 2
        
        # Recover TG window if dead
        if not tg_alive:
            logger.info("START", "recovering dead TG process...")
            # Remove old window if it exists
            if tmux_window_exists(cfg.tmux_session, cfg.tg_window):
                subprocess.run(['tmux', 'kill-window', '-t', f'{cfg.tmux_session}:{cfg.tg_window}'],
                             capture_output=True, timeout=5)
            
            # Create new TG window and start TG
            tg_cmd = f"cd {pdir} && source .venv/bin/activate && {cfg.tg_entrypoint}"
            try:
                subprocess.run(
                    ['tmux', 'new-window', '-t', cfg.tmux_session, '-n', cfg.tg_window, tg_cmd],
                    timeout=10, check=True, cwd=pdir
                )
                logger.info("START", "TG window created and started")
                time.sleep(0.5)
            except Exception as e:
                logger.fail("START", f"failed to restart TG: {e}", "")
                return 2
        
        # Update stack_meta.json: preserve run_id and started_at_utc, update pane PIDs only
        service_pane_pids = tmux_get_window_pane_pids(cfg.tmux_session, cfg.service_window)
        tg_pane_pids = tmux_get_window_pane_pids(cfg.tmux_session, cfg.tg_window)
        
        write_stack_meta(cfg, service_pane_pids, tg_pane_pids, run_id, started_at_utc)
        
        logger.info("START", "partial recovery completed")
        print(f"\n✅ Stack recovered: tmux attach -t {cfg.tmux_session}")
        print(f"   Run ID: {run_id}")
        return 0
    
    # Create new session with both windows
    logger.info("START", "=== LAUNCHING NEW STACK IN TMUX ===")
    
    try:
        # Start tmux server
        subprocess.run(['tmux', 'new-session', '-d', '-s', 'dummy'],
                      capture_output=True, timeout=5)
        subprocess.run(['tmux', 'kill-session', '-t', 'dummy'],
                      capture_output=True, timeout=5)
        time.sleep(0.2)
        
        # Create service command
        service_cmd = [
            cfg.python_exe, '-m', 'tools.run_service',
            '--config', cfg.config_file,
            '--profile', cfg.profile,
            '--profiles_dir', cfg.profiles_dir,
            '--lock_path', cfg.lock_path,
        ]
        if cfg.live_lite:
            service_cmd.append('--live_lite')
        if cfg.prefer_file_secrets:
            service_cmd.append('--prefer_file_secrets')
        
        service_cmd_str = ' '.join(service_cmd)
        
        # Create initial session with service window
        subprocess.run(
            ['tmux', 'new-session', '-d', '-s', cfg.tmux_session, '-n', cfg.service_window, service_cmd_str],
            timeout=10, check=True, cwd=pdir
        )
        
        logger.info("START", f"service window created in session '{cfg.tmux_session}'")
        time.sleep(0.5)
        
        # Create TG window
        tg_cmd = f"cd {pdir} && source .venv/bin/activate && {cfg.tg_entrypoint}"
        subprocess.run(
            ['tmux', 'new-window', '-t', cfg.tmux_session, '-n', cfg.tg_window, tg_cmd],
            timeout=10, check=True, cwd=pdir
        )
        
        logger.info("START", f"TG window created in session '{cfg.tmux_session}'")
        time.sleep(1)
        
    except subprocess.CalledProcessError as e:
        logger.fail("START", f"tmux launch failed: {e.stderr.decode() if e.stderr else str(e)}",
                    "check tmux or disk space")
        return 2
    except Exception as e:
        logger.fail("START", f"tmux launch failed: {e}", "check tmux or disk space")
        return 2
    
    # Generate new run_id and timestamp for new session
    run_id = generate_run_id()
    started_at_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    
    # Get pane PIDs from tmux
    service_pane_pids = tmux_get_window_pane_pids(cfg.tmux_session, cfg.service_window)
    tg_pane_pids = tmux_get_window_pane_pids(cfg.tmux_session, cfg.tg_window)
    
    # Write stack_meta.json with run_id and pane PIDs
    write_stack_meta(cfg, service_pane_pids, tg_pane_pids, run_id, started_at_utc)
    
    # Write launcher_status.json (for backward compatibility)
    try:
        status_data = {
            'ts_start_utc': datetime.now(timezone.utc).isoformat(timespec='seconds') + 'Z',
            'mode': 'LIVE_LITE' if cfg.live_lite else 'LIVE',
            'tmux_session': cfg.tmux_session,
            'config': cfg.config_file,
            'profile': cfg.profile,
        }
        status_path = os.path.join(pdir, cfg.launcher_status)
        Path(status_path).parent.mkdir(parents=True, exist_ok=True)
        with open(status_path, 'w') as f:
            json.dump(status_data, f, indent=2)
    except Exception as e:
        logger.info("START", f"warning: failed to write launcher_status: {e}")
    
    logger.info("START", "OK - stack started in tmux")
    print(f"\n✅ STACK STARTED OK")
    print(f"   Run ID:  {run_id}")
    print(f"   Service: {cfg.service_window} window")
    print(f"   TG:      {cfg.tg_window} window")
    print(f"   Attach:  tmux attach -t {cfg.tmux_session}")
    print(f"💾 Check status with: python -m tools.msectl status")
    print(f"🛑 Stop with: python -m tools.msectl stop")
    return 0


def cmd_stop(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """STOP command: graceful shutdown for both service and TG with escalation."""
    logger.info("STOP", "=== GRACEFUL SHUTDOWN ===")
    
    pdir = cfg.project_dir
    
    # Check if session exists
    if not tmux_session_alive(cfg.tmux_session):
        logger.info("STOP", f"session '{cfg.tmux_session}' not running")
        print(f"\n✅ Stack not running")
        
        # Clean up stack_meta.json
        try:
            stack_meta_path = cfg.stack_meta_path
            if os.path.exists(stack_meta_path):
                os.remove(stack_meta_path)
        except Exception:
            pass
        
        return 0
    
    logger.info("STOP", "creating kill flag for service...")
    
    # Create kill flag for service
    kill_flag = os.path.join(pdir, cfg.runtime_dir, 'kill')
    Path(kill_flag).parent.mkdir(parents=True, exist_ok=True)
    
    try:
        Path(kill_flag).touch()
        logger.info("STOP", "kill flag created")
    except Exception as e:
        logger.fail("STOP", f"failed to create kill flag: {e}", "")
        return 2
    
    # Give service graceful time (30s)
    logger.info("STOP", f"waiting service graceful shutdown ({cfg.service_graceful_timeout_sec}s)...")
    start_time = time.time()
    service_stopped = False
    
    while time.time() - start_time < cfg.service_graceful_timeout_sec:
        time.sleep(0.5)
        if not tmux_window_exists(cfg.tmux_session, cfg.service_window):
            service_stopped = True
            logger.info("STOP", "service stopped gracefully")
            break
    
    if not service_stopped:
        logger.info("STOP", "service did not stop gracefully, escalating to SIGTERM...")
        try:
            service_pids = subprocess.run(
                ['pgrep', '-f', 'run_service'],
                capture_output=True, text=True, timeout=5
            ).stdout.strip().split('\n')
            for pid_str in service_pids:
                if pid_str:
                    os.kill(int(pid_str), 15)  # SIGTERM
            time.sleep(3)
        except Exception as e:
            logger.info("STOP", f"SIGTERM escalation: {e}")
        
        # Final check if still alive
        if not tmux_window_has_process(cfg.tmux_session, cfg.service_window, 'run_service'):
            service_stopped = True
            logger.info("STOP", "service stopped after SIGTERM")
    
    # Now handle TG (10s graceful)
    logger.info("STOP", f"waiting TG graceful shutdown ({cfg.tg_graceful_timeout_sec}s)...")
    start_time = time.time()
    tg_stopped = False
    
    while time.time() - start_time < cfg.tg_graceful_timeout_sec:
        time.sleep(0.5)
        if not tmux_window_exists(cfg.tmux_session, cfg.tg_window):
            tg_stopped = True
            logger.info("STOP", "TG stopped gracefully")
            break
    
    if not tg_stopped:
        logger.info("STOP", "TG did not stop gracefully, escalating to SIGTERM...")
        try:
            tg_pids = subprocess.run(
                ['pgrep', '-f', 'app.py'],
                capture_output=True, text=True, timeout=5
            ).stdout.strip().split('\n')
            for pid_str in tg_pids:
                if pid_str:
                    os.kill(int(pid_str), 15)  # SIGTERM
            time.sleep(2)
        except Exception as e:
            logger.info("STOP", f"SIGTERM escalation: {e}")
        
        # Final check
        if not tmux_window_has_process(cfg.tmux_session, cfg.tg_window, 'app.py'):
            tg_stopped = True
            logger.info("STOP", "TG stopped after SIGTERM")
    
    # Final: kill tmux session
    try:
        subprocess.run(['tmux', 'kill-session', '-t', cfg.tmux_session],
                      capture_output=True, timeout=5)
        logger.info("STOP", "tmux session killed")
    except Exception:
        pass
    
    # Clean up kill flag
    try:
        os.remove(kill_flag)
    except Exception:
        pass
    
    # Clean up stack_meta.json
    try:
        stack_meta_path = cfg.stack_meta_path
        if os.path.exists(stack_meta_path):
            os.remove(stack_meta_path)
    except Exception:
        pass
    
    logger.info("STOP", "OK - stack stopped")
    print(f"\n✅ Stack stopped")
    return 0


def cmd_status(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """STATUS command: show human-readable stack status (tmux-native detection).
    
    SOURCE OF TRUTH: tmux pane_pid detection, NOT pgrep patterns.
    """
    pdir = cfg.project_dir
    
    # Read stack_meta.json
    stack_meta = read_stack_meta(cfg)
    
    # Read run_meta.json for run_id fallback
    run_meta_path = os.path.join(pdir, 'runtime', 'run_meta.json')
    run_info = {}
    if os.path.exists(run_meta_path):
        try:
            with open(run_meta_path) as f:
                run_info = json.load(f)
        except Exception:
            pass
    
    # Read account_snapshot.json
    snapshot_path = os.path.join(pdir, cfg.runtime_dir, 'account_snapshot.json')
    snapshot_info = {}
    if os.path.exists(snapshot_path):
        try:
            with open(snapshot_path) as f:
                snapshot_info = json.load(f)
        except Exception:
            pass
    
    # Check pause/kill flags
    pause_flag = os.path.exists(os.path.join(pdir, cfg.runtime_dir, 'pause'))
    kill_flag = os.path.exists(os.path.join(pdir, cfg.runtime_dir, 'kill'))
    
    # CHECK SESSION FIRST (must exist for any processes)
    session_exists = tmux_session_alive(cfg.tmux_session)
    
    # TMUX-NATIVE PROCESS DETECTION (source of truth)
    service_alive = False
    tg_alive = False
    service_pane_pids = []
    tg_pane_pids = []
    
    if session_exists:
        # Use tmux-native detection: pane_pid is the ground truth
        service_alive = tmux_window_is_alive(cfg.tmux_session, cfg.service_window)
        tg_alive = tmux_window_is_alive(cfg.tmux_session, cfg.tg_window)
        
        # Get pane PIDs for diagnostic info
        service_pane_pids = tmux_get_window_pane_pids(cfg.tmux_session, cfg.service_window)
        tg_pane_pids = tmux_get_window_pane_pids(cfg.tmux_session, cfg.tg_window)
    
    # Determine stack state
    if service_alive and tg_alive:
        stack_state = "🟢 RUNNING"
    elif service_alive or tg_alive:
        stack_state = "🟡 PARTIAL"
    elif session_exists:
        # Session exists but both windows dead
        stack_state = "❌ STOPPED (windows dead)"
    else:
        stack_state = "❌ STOPPED"
    
    # Get run_id (try stack_meta first, fallback to run_meta, then UNKNOWN)
    run_id = "UNKNOWN"
    run_id_reason = ""
    
    if stack_meta and stack_meta.get('run_id'):
        run_id = stack_meta['run_id']
    elif run_info.get('run_id'):
        run_id = run_info['run_id']
        run_id_reason = " (from run_meta fallback)"
    else:
        if session_exists and (service_alive or tg_alive):
            # Running but no metadata
            run_id_reason = " (stack_meta missing)"
        else:
            # Not running, no metadata expected
            run_id = "N/A"
    
    # Calculate uptime from started_at_utc
    uptime_str = "UNKNOWN"
    started_at = None
    
    if stack_meta and stack_meta.get('started_at_utc'):
        started_at = stack_meta.get('started_at_utc')
    elif run_info.get('started_at'):
        started_at = run_info.get('started_at')
    
    if started_at:
        try:
            start_dt = datetime.fromisoformat(started_at.replace('Z', '+00:00'))
            now_dt = datetime.now(timezone.utc)
            delta = int((now_dt - start_dt).total_seconds())
            h, m, s = delta // 3600, (delta % 3600) // 60, delta % 60
            uptime_str = f"{h:02d}:{m:02d}:{s:02d}"
        except Exception:
            uptime_str = "UNKNOWN (parse error)"
    else:
        if session_exists and (service_alive or tg_alive):
            # Running but no timestamp
            uptime_str = "UNKNOWN (started_at missing)"
        else:
            # Not running
            uptime_str = "N/A"
    
    # Calculate snapshot age
    snap_ts = snapshot_info.get('ts_utc')
    snap_age_str = "N/A"
    if snap_ts:
        try:
            snap_dt = datetime.fromisoformat(snap_ts.replace('Z', '+00:00'))
            now_dt = datetime.now(timezone.utc)
            age = int((now_dt - snap_dt).total_seconds())
            snap_age_str = f"{age}s"
        except Exception:
            pass
    
    # Print status
    print(f"\n{'='*60}")
    print(f"MSE STACK STATUS")
    print(f"{'='*60}")
    print(f"Stack State:       {stack_state}")
    print(f"Session ({cfg.tmux_session}):   {'🟢 EXISTS' if session_exists else '❌ NONE'}")
    print(f"Service ({cfg.service_window}):       {'🟢 ALIVE' if service_alive else '❌ DEAD'}")
    if service_pane_pids:
        print(f"  └─ Pane PIDs:   {service_pane_pids}")
    print(f"TG ({cfg.tg_window}):            {'🟢 ALIVE' if tg_alive else '❌ DEAD'}")
    if tg_pane_pids:
        print(f"  └─ Pane PIDs:   {tg_pane_pids}")
    print(f"Run ID:            {run_id}{run_id_reason}")
    print(f"Profile:           {stack_meta.get('profile', 'N/A') if stack_meta else 'N/A'}")
    print(f"Uptime:            {uptime_str}")
    print(f"Equity:            {snapshot_info.get('equity', 'N/A')}")
    print(f"Free margin:       {snapshot_info.get('free_margin', 'N/A')}")
    print(f"Paused:            {'⏸️  YES' if pause_flag else '❌ NO'}")
    print(f"Kill flag:         {'🛑 YES' if kill_flag else '❌ NO'}")
    print(f"Snapshot age:      {snap_age_str}")
    print(f"{'='*60}\n")
    
    return 0


def cmd_doctor(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """DOCTOR command: run all checks, no launch."""
    logger.info("DOCTOR", "=== DIAGNOSTIC CHECKS ===")
    
    checks = [
        ("Project structure", check_project_structure),
        ("Environment", check_environment),
        ("Runtime flags", check_runtime_flags),
        ("Config integrity", check_config_integrity),
        ("Guard", check_guard),
        ("Snapshot freshness", check_snapshot_freshness),
        ("TG import", check_tg_import),
        ("Tmux installed", lambda cfg, log: check_tmux_installed(log)),
    ]
    
    failed = []
    for name, check_func in checks:
        if not check_func(cfg, logger):
            failed.append(name)
    
    print(f"\n{'='*60}")
    print(f"DIAGNOSTIC RESULTS")
    print(f"{'='*60}")
    if not failed:
        print(f"✅ All {len(checks)} checks passed!")
    else:
        print(f"❌ Failed {len(failed)}/{len(checks)} checks:")
        for name in failed:
            print(f"   - {name}")
    print(f"{'='*60}\n")
    # Soft WARN: Autonomy stats inputs presence
    try:
        import configparser, os
        cp = configparser.ConfigParser()
        ini_path = os.path.join(cfg.project_dir, 'launcher', 'launcher.ini')
        cp.read(ini_path)
        autonomy_enabled = cp.has_section('autonomy') and str(cp.get('autonomy', 'enabled', fallback='true')).lower() in ['1','true','yes']
        if autonomy_enabled and cp.has_section('stats'):
            ledger_path = cp.get('stats', 'ledger_path', fallback='').strip()
            events_path = cp.get('stats', 'events_path', fallback='').strip()
            equity_path = cp.get('stats', 'equity_path', fallback='').strip()
            missing = []
            for p in [ledger_path, events_path, equity_path]:
                if p and not os.path.exists(os.path.join(cfg.project_dir, p)):
                    missing.append(p)
            if missing:
                print("WARN: Stats inputs missing → Phase1 will run NO_DATA")
                for p in missing:
                    print(f"  - {p}")
    except Exception:
        pass
    
    return 0 if not failed else 2


def cmd_acceptance(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """ACCEPTANCE command: automated stack testing (A/B/C/D scenarios)."""
    
    # Create artifacts directory
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    artifact_dir = os.path.join(cfg.project_dir, 'artifacts', f'stack_acceptance_{timestamp}')
    os.makedirs(artifact_dir, exist_ok=True)
    
    print(f"\n{'='*70}")
    print(f"MSE STACK ACCEPTANCE - Automated Tests")
    print(f"{'='*70}")
    print(f"Artifact Dir: {artifact_dir}")
    print(f"Session: {cfg.tmux_session}")
    print(f"Profile: {cfg.profile}")
    print(f"{'='*70}\n")
    
    results = {}
    diagnostics = []
    
    # Helper: save artifact
    def save_artifact(name: str, content: str):
        path = os.path.join(artifact_dir, name)
        with open(path, 'w') as f:
            f.write(content)
        return path
    
    # Helper: get current stack state
    def get_stack_state():
        session_exists = tmux_session_alive(cfg.tmux_session)
        service_alive = tmux_window_is_alive(cfg.tmux_session, cfg.service_window)
        tg_alive = tmux_window_is_alive(cfg.tmux_session, cfg.tg_window)
        
        stack_meta = read_stack_meta(cfg)
        run_meta = read_run_meta(cfg)
        
        return {
            'session_exists': session_exists,
            'service_alive': service_alive,
            'tg_alive': tg_alive,
            'stack_meta': stack_meta,
            'run_meta': run_meta
        }
    
    # Helper: verify run_id format
    def is_valid_run_id(run_id: str) -> bool:
        if not run_id or run_id in ['N/A', 'UNKNOWN', '']:
            return False
        # Expected format: LIVE_YYYYMMDD_HHMMSS
        import re
        return bool(re.match(r'^LIVE_\d{8}_\d{6}$', run_id))
    
    # Helper: calculate uptime
    def get_uptime_seconds(started_at_utc: str) -> int:
        try:
            start_dt = datetime.fromisoformat(started_at_utc.replace('Z', '+00:00'))
            now_dt = datetime.now(timezone.utc)
            return int((now_dt - start_dt).total_seconds())
        except Exception:
            return -1
    
    # =========================================================================
    # TEST A: START → STATUS (RUNNING)
    # =========================================================================
    print(f"[TEST A] START → STATUS (RUNNING)")
    print(f"{'-'*70}")
    
    # Clean start: stop first if running
    initial_state = get_stack_state()
    if initial_state['session_exists']:
        print("  Cleaning up existing session...")
        cmd_stop(cfg, logger)
        time.sleep(2)
    
    # Start fresh
    print("  Executing: msectl start")
    start_result = cmd_start(cfg, logger)
    time.sleep(2)  # Allow processes to initialize
    
    state_a = get_stack_state()
    save_artifact('test_a_stack_meta.json', json.dumps(state_a['stack_meta'], indent=2) if state_a['stack_meta'] else 'null')
    
    # Capture tmux state
    try:
        tmux_state = subprocess.run(['tmux', 'list-windows', '-t', cfg.tmux_session], 
                                   capture_output=True, text=True, timeout=5)
        save_artifact('test_a_tmux_windows.txt', tmux_state.stdout)
    except Exception as e:
        save_artifact('test_a_tmux_windows.txt', f'ERROR: {e}')
    
    # Verify A
    test_a_pass = True
    test_a_issues = []
    
    if not state_a['session_exists']:
        test_a_pass = False
        test_a_issues.append("Session does not exist")
    
    if not state_a['service_alive']:
        test_a_pass = False
        test_a_issues.append("Service window is not alive")
    
    if not state_a['tg_alive']:
        test_a_pass = False
        test_a_issues.append("TG window is not alive")
    
    if not state_a['stack_meta']:
        test_a_pass = False
        test_a_issues.append("stack_meta.json does not exist or is invalid")
    else:
        run_id_a = state_a['stack_meta'].get('run_id')
        if not is_valid_run_id(run_id_a):
            test_a_pass = False
            test_a_issues.append(f"Invalid run_id: {run_id_a} (expected LIVE_YYYYMMDD_HHMMSS)")
        
        started_at = state_a['stack_meta'].get('started_at_utc')
        if not started_at:
            test_a_pass = False
            test_a_issues.append("started_at_utc missing in stack_meta")
        else:
            uptime = get_uptime_seconds(started_at)
            if uptime < 0:
                test_a_pass = False
                test_a_issues.append(f"Cannot parse started_at_utc: {started_at}")
            elif uptime > 10:
                test_a_pass = False
                test_a_issues.append(f"Uptime too large for fresh start: {uptime}s")
    
    results['A'] = {
        'pass': test_a_pass,
        'issues': test_a_issues,
        'run_id': state_a['stack_meta'].get('run_id') if state_a['stack_meta'] else None
    }
    
    print(f"  Result: {'✅ PASS' if test_a_pass else '❌ FAIL'}")
    if test_a_issues:
        for issue in test_a_issues:
            print(f"    - {issue}")
    print()
    
    if not test_a_pass:
        diagnostics.append({
            'test': 'A',
            'diagnosis': 'START command did not establish RUNNING state',
            'artifacts': ['test_a_stack_meta.json', 'test_a_tmux_windows.txt'],
            'fixes': [
                'Check write_stack_meta() is called after tmux session creation',
                'Verify run_id is generated with generate_run_id()',
                'Ensure started_at_utc uses proper ISO format',
                'Check tmux session/window names match launcher.ini'
            ]
        })
    
    # =========================================================================
    # TEST B: PARTIAL (kill TG) → STATUS
    # =========================================================================
    print(f"[TEST B] PARTIAL (kill TG window)")
    print(f"{'-'*70}")
    
    if not test_a_pass:
        print("  ⚠️  SKIPPED (Test A failed)\n")
        results['B'] = {'pass': False, 'issues': ['Test A prerequisite failed'], 'run_id': None}
    else:
        run_id_before_b = results['A']['run_id']
        
        # Kill TG window
        print(f"  Killing TG window: {cfg.tg_window}")
        try:
            subprocess.run(['tmux', 'kill-window', '-t', f"{cfg.tmux_session}:{cfg.tg_window}"],
                          check=True, timeout=5)
            time.sleep(1)
        except Exception as e:
            print(f"  ERROR killing TG window: {e}")
        
        state_b = get_stack_state()
        save_artifact('test_b_stack_meta.json', json.dumps(state_b['stack_meta'], indent=2) if state_b['stack_meta'] else 'null')
        
        # Verify B
        test_b_pass = True
        test_b_issues = []
        
        if not state_b['service_alive']:
            test_b_pass = False
            test_b_issues.append("Service window died (should be alive)")
        
        if state_b['tg_alive']:
            test_b_pass = False
            test_b_issues.append("TG window is still alive (should be dead)")
        
        run_id_b = state_b['stack_meta'].get('run_id') if state_b['stack_meta'] else None
        if run_id_b != run_id_before_b:
            test_b_pass = False
            test_b_issues.append(f"Run ID changed: {run_id_before_b} → {run_id_b}")
        
        results['B'] = {
            'pass': test_b_pass,
            'issues': test_b_issues,
            'run_id': run_id_b
        }
        
        print(f"  Result: {'✅ PASS' if test_b_pass else '❌ FAIL'}")
        if test_b_issues:
            for issue in test_b_issues:
                print(f"    - {issue}")
        print()
        
        if not test_b_pass:
            diagnostics.append({
                'test': 'B',
                'diagnosis': 'PARTIAL state detection failed',
                'artifacts': ['test_b_stack_meta.json'],
                'fixes': [
                    'Verify tmux_window_is_alive() correctly detects dead windows',
                    'Ensure stack_meta.json is not rewritten when only checking status',
                    'Check run_id persistence in stack_meta.json'
                ]
            })
    
    # =========================================================================
    # TEST C: PARTIAL → START (recovery)
    # =========================================================================
    print(f"[TEST C] PARTIAL → START (recovery)")
    print(f"{'-'*70}")
    
    if not results.get('B', {}).get('pass'):
        print("  ⚠️  SKIPPED (Test B failed)\n")
        results['C'] = {'pass': False, 'issues': ['Test B prerequisite failed'], 'run_id': None}
    else:
        run_id_before_c = results['B']['run_id']
        started_at_before_c = state_b['stack_meta'].get('started_at_utc') if state_b['stack_meta'] else None
        
        # Recovery start
        print("  Executing: msectl start (recovery)")
        cmd_start(cfg, logger)
        time.sleep(2)
        
        state_c = get_stack_state()
        save_artifact('test_c_stack_meta.json', json.dumps(state_c['stack_meta'], indent=2) if state_c['stack_meta'] else 'null')
        
        # Verify C
        test_c_pass = True
        test_c_issues = []
        
        if not state_c['service_alive']:
            test_c_pass = False
            test_c_issues.append("Service window died during recovery")
        
        if not state_c['tg_alive']:
            test_c_pass = False
            test_c_issues.append("TG window not restored")
        
        run_id_c = state_c['stack_meta'].get('run_id') if state_c['stack_meta'] else None
        if run_id_c != run_id_before_c:
            test_c_pass = False
            test_c_issues.append(f"Run ID changed during recovery: {run_id_before_c} → {run_id_c}")
        
        started_at_c = state_c['stack_meta'].get('started_at_utc') if state_c['stack_meta'] else None
        if started_at_c != started_at_before_c:
            test_c_pass = False
            test_c_issues.append(f"started_at_utc changed (service may have restarted)")
        
        results['C'] = {
            'pass': test_c_pass,
            'issues': test_c_issues,
            'run_id': run_id_c
        }
        
        print(f"  Result: {'✅ PASS' if test_c_pass else '❌ FAIL'}")
        if test_c_issues:
            for issue in test_c_issues:
                print(f"    - {issue}")
        print()
        
        if not test_c_pass:
            diagnostics.append({
                'test': 'C',
                'diagnosis': 'Partial recovery logic incorrect',
                'artifacts': ['test_c_stack_meta.json'],
                'fixes': [
                    'Check cmd_start() partial recovery path reuses existing run_id',
                    'Ensure started_at_utc is preserved from existing stack_meta',
                    'Verify only TG window is recreated, not service window',
                    'Review tmux send-keys commands for TG-only restart'
                ]
            })
    
    # =========================================================================
    # TEST D: STOP → START (new run_id)
    # =========================================================================
    print(f"[TEST D] STOP → START (new run_id)")
    print(f"{'-'*70}")
    
    run_id_before_d = results.get('C', {}).get('run_id') or results.get('B', {}).get('run_id') or results.get('A', {}).get('run_id')
    
    # Stop cleanly
    print("  Executing: msectl stop")
    cmd_stop(cfg, logger)
    time.sleep(2)
    
    state_d_stopped = get_stack_state()
    
    if state_d_stopped['session_exists']:
        print("  ⚠️  WARNING: Session still exists after stop")
    
    # Start fresh
    print("  Executing: msectl start (new session)")
    cmd_start(cfg, logger)
    time.sleep(2)
    
    state_d = get_stack_state()
    save_artifact('test_d_stack_meta.json', json.dumps(state_d['stack_meta'], indent=2) if state_d['stack_meta'] else 'null')
    
    # Verify D
    test_d_pass = True
    test_d_issues = []
    
    if not state_d['session_exists']:
        test_d_pass = False
        test_d_issues.append("Session does not exist after start")
    
    if not state_d['service_alive']:
        test_d_pass = False
        test_d_issues.append("Service window not alive")
    
    if not state_d['tg_alive']:
        test_d_pass = False
        test_d_issues.append("TG window not alive")
    
    run_id_d = state_d['stack_meta'].get('run_id') if state_d['stack_meta'] else None
    if not is_valid_run_id(run_id_d):
        test_d_pass = False
        test_d_issues.append(f"Invalid run_id: {run_id_d}")
    elif run_id_d == run_id_before_d:
        test_d_pass = False
        test_d_issues.append(f"Run ID not regenerated (still {run_id_d})")
    
    results['D'] = {
        'pass': test_d_pass,
        'issues': test_d_issues,
        'run_id': run_id_d
    }
    
    print(f"  Result: {'✅ PASS' if test_d_pass else '❌ FAIL'}")
    if test_d_issues:
        for issue in test_d_issues:
            print(f"    - {issue}")
    print()
    
    if not test_d_pass:
        diagnostics.append({
            'test': 'D',
            'diagnosis': 'New session did not generate new run_id',
            'artifacts': ['test_d_stack_meta.json'],
            'fixes': [
                'Check cmd_start() new session path calls generate_run_id()',
                'Ensure existing_meta check correctly identifies new vs recovery',
                'Verify tmux session detection in cmd_start()'
            ]
        })
    
    # =========================================================================
    # TEST D2: TG alerts contain run_id
    # =========================================================================
    print(f"[TEST D2] TG alert run_id resolution")
    print(f"{'-'*70}")
    
    # Test tg_notify.py runtime resolution
    test_d2_pass = True
    test_d2_issues = []
    
    # Check if tg_notify.py can resolve run_id
    tg_notify_path = os.path.join(cfg.project_dir, 'tg', 'tg_notify.py')
    if not os.path.exists(tg_notify_path):
        test_d2_pass = False
        test_d2_issues.append("tg/tg_notify.py not found")
    else:
        # Verify stack_meta has run_id
        if state_d['stack_meta'] and state_d['stack_meta'].get('run_id'):
            # Run ID is available in stack_meta - tg_notify should find it
            print(f"  ✓ stack_meta.json contains run_id: {state_d['stack_meta'].get('run_id')}")
        else:
            test_d2_pass = False
            test_d2_issues.append("stack_meta.json missing run_id (tg_notify will return UNKNOWN)")
    
    results['D2'] = {
        'pass': test_d2_pass,
        'issues': test_d2_issues,
        'run_id': state_d['stack_meta'].get('run_id') if state_d['stack_meta'] else None
    }
    
    print(f"  Result: {'✅ PASS' if test_d2_pass else '❌ FAIL'}")
    if test_d2_issues:
        for issue in test_d2_issues:
            print(f"    - {issue}")
    print()
    
    if not test_d2_pass:
        diagnostics.append({
            'test': 'D2',
            'diagnosis': 'TG alert run_id resolution will fail',
            'artifacts': ['test_d_stack_meta.json'],
            'fixes': [
                'Ensure stack_meta.json is written with run_id in cmd_start()',
                'Verify tg_notify.py _get_run_id_from_runtime() reads stack_meta first',
                'Check fallback chain: stack_meta → run_meta → UNKNOWN'
            ]
        })
    
    # =========================================================================
    # SUMMARY
    # =========================================================================
    print(f"\n{'='*70}")
    print(f"ACCEPTANCE TEST SUMMARY")
    print(f"{'='*70}")
    
    all_pass = all(r.get('pass', False) for r in results.values())
    
    for test_id in ['A', 'B', 'C', 'D', 'D2']:
        result = results.get(test_id, {})
        status = '✅ PASS' if result.get('pass') else '❌ FAIL'
        print(f"  [{test_id}] {status}")
        if result.get('issues'):
            for issue in result['issues']:
                print(f"      - {issue}")
    
    print(f"\n{'='*70}")
    if all_pass:
        print(f"✅ ALL TESTS PASSED")
    else:
        print(f"❌ SOME TESTS FAILED")
    
    print(f"\nArtifacts saved to: {artifact_dir}")
    print(f"{'='*70}\n")
    
    # Save summary
    summary = {
        'timestamp': timestamp,
        'profile': cfg.profile,
        'session': cfg.tmux_session,
        'results': results,
        'all_pass': all_pass
    }
    save_artifact('summary.json', json.dumps(summary, indent=2))
    
    # Print diagnostics if failures
    if diagnostics:
        print(f"\n{'='*70}")
        print(f"DIAGNOSTICS & FIX SUGGESTIONS")
        print(f"{'='*70}\n")
        
        for diag in diagnostics:
            print(f"[Test {diag['test']}] {diag['diagnosis']}")
            print(f"  Artifacts: {', '.join(diag['artifacts'])}")
            print(f"  Suggested Fixes:")
            for fix in diag['fixes']:
                print(f"    - {fix}")
            print()
    
    # Cleanup: ensure stopped
    print("Cleaning up: stopping stack...")
    cmd_stop(cfg, logger)
    
    return 0 if all_pass else 2


def cmd_tail(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """TAIL command: show last lines from both service and TG logs."""
    pdir = cfg.project_dir
    
    print(f"\n{'='*60}")
    print(f"SERVICE LOG (tail -n 10)")
    print(f"{'='*60}")
    
    service_log = os.path.join(pdir, cfg.service_log_path)
    if os.path.exists(service_log):
        try:
            result = subprocess.run(['tail', '-n', '10', service_log],
                                  capture_output=True, text=True, timeout=5)
            if result.stdout:
                print(result.stdout.rstrip())
            else:
                print("(empty)")
        except Exception as e:
            print(f"Error reading service log: {e}")
    else:
        print("No service log yet")
    
    print(f"\n{'='*60}")
    print(f"TG LOG (tail -n 10)")
    print(f"{'='*60}")
    
    tg_log = os.path.join(pdir, cfg.tg_log_path)
    if os.path.exists(tg_log):
        try:
            result = subprocess.run(['tail', '-n', '10', tg_log],
                                  capture_output=True, text=True, timeout=5)
            if result.stdout:
                print(result.stdout.rstrip())
            else:
                print("(empty)")
        except Exception as e:
            print(f"Error reading TG log: {e}")
    else:
        print("No TG log yet")
    
    print(f"\n{'='*60}")
    print(f"LAUNCHER LOG (tail -n 5)")
    print(f"{'='*60}")
    
    launcher_log = os.path.join(pdir, cfg.launcher_log)
    if os.path.exists(launcher_log):
        try:
            with open(launcher_log) as f:
                lines = f.readlines()[-5:]
            for line in lines:
                print(line.rstrip())
        except Exception as e:
            print(f"Error reading launcher log: {e}")
    else:
        print("No launcher log yet")
    
    print(f"{'='*60}\n")
    return 0


def cmd_stats(cfg: LauncherConfig, logger: LauncherLogger, args=None) -> int:
    """STATS command: generate Executed-Stats v1 reports from executed ledger.

    Auto-detects data files and writes reports to reports/executed_stats_v1.*
    Behavior:
    - If no data found: prints NO_DATA with suggestions, returns 2
    - If N_closed=0: prints NO_EXECUTED_TRADES_YET, returns 0
    - Else: prints summary and locations, returns 0
    """
    import os
    import configparser
    try:
        from tools.executed_stats import generate_reports
    except Exception as e:
        print(f"❌ Cannot import executed_stats module: {e}")
        return 2

    project_dir = cfg.project_dir

    # Resolve paths by priority: CLI > INI [stats] > autodetect
    ledger_path = None
    events_path = None
    equity_path = None
    outdir = None

    # 1) CLI flags
    if args is not None:
        ledger_path = getattr(args, 'ledger', None) or None
        events_path = getattr(args, 'events', None) or None
        equity_path = getattr(args, 'equity', None) or None
        outdir = getattr(args, 'outdir', None) or None

    # Normalize empty strings to None
    def _norm(p):
        return p if (p and str(p).strip()) else None
    ledger_path = _norm(ledger_path)
    events_path = _norm(events_path)
    equity_path = _norm(equity_path)
    outdir = _norm(outdir)

    # 2) INI [stats]
    if not (ledger_path and events_path and equity_path and outdir):
        try:
            cp = configparser.ConfigParser()
            cp.read(args.ini if args else os.path.join(project_dir, 'launcher', 'launcher.ini'))
            if cp.has_section('stats'):
                ini_ledger = _norm(cp.get('stats', 'ledger_path', fallback=None))
                ini_events = _norm(cp.get('stats', 'events_path', fallback=None))
                ini_equity = _norm(cp.get('stats', 'equity_path', fallback=None))
                ini_outdir = _norm(cp.get('stats', 'output_dir', fallback=None))
                ledger_path = ledger_path or ini_ledger
                events_path = events_path or ini_events
                equity_path = equity_path or ini_equity
                outdir = outdir or ini_outdir
        except Exception:
            # Ignore INI parsing issues; fallback to autodetect
            pass

    # 3) Autodetect handled in executed_stats when paths are None

    result = generate_reports(
        project_dir,
        ledger_path=ledger_path,
        events_path=events_path,
        equity_path=equity_path,
        output_dir=outdir,
    )

    status = result.get('status')
    msg = result.get('message', '')
    json_path = result.get('json_path')
    txt_path = result.get('txt_path')

    print(f"\n{'='*60}")
    print("EXECUTED-STATS v1")
    print(f"{'='*60}")
    print(f"Status: {status}")
    if msg:
        print(f"Note:   {msg}")
    if json_path:
        print(f"JSON:   {json_path}")
    if txt_path:
        print(f"TXT:    {txt_path}")
    print(f"{'='*60}\n")

    # Normalize exit codes
    if status == 'NO_DATA':
        return 2
    return 0

def main():
    parser = argparse.ArgumentParser(
        description='MSE Control (msectl) - One-click launcher for LIVE-lite in WSL'
    )
    parser.add_argument('command', nargs='?', default='help',
                       choices=['start', 'stop', 'status', 'doctor', 'tail', 'acceptance', 'stats', 'help'])
    # Stats overrides
    parser.add_argument('--ledger', default=None, help='Path to executed ledger CSV')
    parser.add_argument('--events', default=None, help='Path to events_unified CSV')
    parser.add_argument('--equity', default=None, help='Path to equity_curve CSV')
    parser.add_argument('--outdir', default=None, help='Output directory for stats reports')
    parser.add_argument('--ini', default='launcher/launcher.ini',
                       help='Path to launcher.ini config')
    
    args = parser.parse_args()
    
    if args.command == 'help':
        parser.print_help()
        return 0
    
    # Load config
    if not os.path.exists(args.ini):
        print(f"❌ Config not found: {args.ini}")
        return 2
    
    cfg = LauncherConfig(args.ini)
    logger = LauncherLogger(os.path.join(cfg.project_dir, cfg.launcher_log))
    
    if args.command == 'start':
        return cmd_start(cfg, logger)
    elif args.command == 'stop':
        return cmd_stop(cfg, logger)
    elif args.command == 'status':
        return cmd_status(cfg, logger)
    elif args.command == 'doctor':
        return cmd_doctor(cfg, logger)
    elif args.command == 'tail':
        return cmd_tail(cfg, logger)
    elif args.command == 'acceptance':
        return cmd_acceptance(cfg, logger)
    elif args.command == 'stats':
        return cmd_stats(cfg, logger, args)
    
    return 1


if __name__ == '__main__':
    sys.exit(main())
