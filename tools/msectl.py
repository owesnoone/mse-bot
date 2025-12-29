#!/usr/bin/env python3
"""
MSE Control Utility (msectl)
============================
One-click launcher for LIVE-lite trading in WSL.

Usage:
  msectl start   [--ini launcher/launcher.ini]
  msectl stop    [--ini launcher/launcher.ini]
  msectl status  [--ini launcher/launcher.ini]
  msectl doctor  [--ini launcher/launcher.ini]
  msectl tail    [--ini launcher/launcher.ini]

Features:
- Auto preflight checks (structure, env, runtime flags, lock, guard, snapshot)
- Starts service in tmux session (detached, survives shell close)
- Reads all config from launcher.ini (one-time setup)
- Logs to logs/launcher.log with detailed failure reasons
- Dedup protection: won't start second instance
- Status shows run_id, uptime, equity, paused/kill flags
"""

import sys
import os
import json
import subprocess
import time
import argparse
import configparser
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
        return self.get('mse', 'project_dir', '/mnt/c/mse_tg_bot')
    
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


def cmd_start(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """START command: preflight → tmux launch."""
    logger.info("START", "=== PREFLIGHT CHECKS ===")
    
    checks = [
        ("Project structure", check_project_structure),
        ("Environment", check_environment),
        ("Runtime flags", check_runtime_flags),
        ("Config integrity", check_config_integrity),
        ("Guard", check_guard),
        ("Snapshot freshness", check_snapshot_freshness),
    ]
    
    for name, check_func in checks:
        if not check_func(cfg, logger):
            logger.fail("START", f"preflight failed at '{name}'", "")
            return 2
    
    # Deduplicate: check if already running
    if tmux_session_alive(cfg.tmux_session):
        logger.info("START", f"ALREADY RUNNING in tmux session '{cfg.tmux_session}'")
        print(f"\n✅ MSE already running in: tmux attach -t {cfg.tmux_session}")
        return 1
    
    if not check_tmux_installed(logger):
        return 2
    
    logger.info("START", "=== LAUNCHING IN TMUX ===")
    
    pdir = cfg.project_dir
    os.chdir(pdir)
    
    # Build command for run_service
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
    
    # Launch in tmux
    try:
        # First, start tmux server if not running
        subprocess.run(['tmux', 'new-session', '-d', '-s', 'dummy'], 
                       capture_output=True, timeout=5)
        subprocess.run(['tmux', 'kill-session', '-t', 'dummy'], 
                       capture_output=True, timeout=5)
        
        # Create session and run service
        cmd_str = ' '.join(cmd)
        subprocess.run(
            ['tmux', 'new-session', '-d', '-s', cfg.tmux_session, cmd_str],
            timeout=10, check=True, cwd=pdir
        )
        
        # Give tmux time to start
        time.sleep(1)
    except subprocess.CalledProcessError as e:
        logger.fail("START", f"tmux launch failed: {e.stderr.decode() if e.stderr else str(e)}", 
                    "check tmux or disk space")
        return 2
    except Exception as e:
        logger.fail("START", f"tmux launch failed: {e}", "check tmux or disk space")
        return 2
    
    # Write launcher_status.json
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
    
    logger.info("START", "OK - service started in tmux")
    print(f"\n✅ STARTED OK: tmux attach -t {cfg.tmux_session}")
    print(f"💾 Check status with: python -m tools.msectl status")
    print(f"🛑 Stop with: python -m tools.msectl stop")
    return 0


def cmd_stop(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """STOP command: create kill flag, wait for graceful shutdown."""
    logger.info("STOP", "creating kill flag...")
    
    pdir = cfg.project_dir
    kill_flag = os.path.join(pdir, cfg.runtime_dir, 'kill')
    
    Path(kill_flag).parent.mkdir(parents=True, exist_ok=True)
    
    try:
        Path(kill_flag).touch()
        logger.info("STOP", "kill flag created")
    except Exception as e:
        logger.fail("STOP", f"failed to create kill flag: {e}", "")
        return 2
    
    logger.info("STOP", "waiting for graceful shutdown...")
    
    # Wait for process to exit
    for i in range(20):  # 10 sec timeout
        time.sleep(0.5)
        if not tmux_session_alive(cfg.tmux_session):
            logger.info("STOP", "OK - service stopped")
            print(f"\n✅ Service stopped")
            return 0
    
    logger.info("STOP", f"service still alive after 10s, in session '{cfg.tmux_session}'")
    print(f"\n⚠️  Service still running. Attach and check:")
    print(f"   tmux attach -t {cfg.tmux_session}")
    print(f"   (Ctrl-C to kill if needed)")
    return 1


def cmd_status(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """STATUS command: show human-readable status."""
    pdir = cfg.project_dir
    
    # Read launcher_status.json
    launcher_status_path = os.path.join(pdir, cfg.launcher_status)
    launcher_info = {}
    if os.path.exists(launcher_status_path):
        try:
            with open(launcher_status_path) as f:
                launcher_info = json.load(f)
        except Exception:
            pass
    
    # Read run_meta.json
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
    
    # Calculate uptime
    ts_start = launcher_info.get('ts_start_utc')
    uptime_str = "N/A"
    if ts_start:
        try:
            start_dt = datetime.fromisoformat(ts_start.replace('Z', '+00:00'))
            now_dt = datetime.now(timezone.utc)
            delta = int((now_dt - start_dt).total_seconds())
            h, m, s = delta // 3600, (delta % 3600) // 60, delta % 60
            uptime_str = f"{h:02d}:{m:02d}:{s:02d}"
        except Exception:
            pass
    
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
    
    is_running = tmux_session_alive(cfg.tmux_session)
    
    # Print status
    print(f"\n{'='*50}")
    print(f"MSE STATUS")
    print(f"{'='*50}")
    print(f"Running:           {'🟢 YES' if is_running else '❌ NO'}")
    print(f"Mode:              {launcher_info.get('mode', 'N/A')}")
    print(f"Run ID:            {run_info.get('run_id', 'N/A')}")
    print(f"Tmux session:      {launcher_info.get('tmux_session', 'N/A')}")
    print(f"Uptime:            {uptime_str}")
    print(f"Equity:            {snapshot_info.get('equity', 'N/A')}")
    print(f"Free margin:       {snapshot_info.get('free_margin', 'N/A')}")
    print(f"Paused:            {'⏸️  YES' if pause_flag else '❌ NO'}")
    print(f"Kill flag:         {'🛑 YES' if kill_flag else '❌ NO'}")
    print(f"Last snapshot age: {snap_age_str}")
    print(f"{'='*50}\n")
    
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
        ("Tmux installed", lambda cfg, log: check_tmux_installed(log)),
    ]
    
    failed = []
    for name, check_func in checks:
        if not check_func(cfg, logger):
            failed.append(name)
    
    print(f"\n{'='*50}")
    print(f"DIAGNOSTIC RESULTS")
    print(f"{'='*50}")
    if not failed:
        print(f"✅ All checks passed!")
    else:
        print(f"❌ Failed checks:")
        for name in failed:
            print(f"   - {name}")
    print(f"{'='*50}\n")
    
    return 0 if not failed else 2


def cmd_tail(cfg: LauncherConfig, logger: LauncherLogger) -> int:
    """TAIL command: show last lines of launcher.log and service log."""
    pdir = cfg.project_dir
    
    print(f"\n{'='*50}")
    print(f"LAST LAUNCHER EVENTS")
    print(f"{'='*50}")
    
    launcher_log = os.path.join(pdir, cfg.launcher_log)
    if os.path.exists(launcher_log):
        try:
            with open(launcher_log) as f:
                lines = f.readlines()[-10:]
            for line in lines:
                print(line.rstrip())
        except Exception as e:
            print(f"Error reading launcher log: {e}")
    else:
        print("No launcher log yet")
    
    print(f"\n{'='*50}")
    print(f"LAST SERVICE EVENTS (tail -n 5)")
    print(f"{'='*50}")
    
    service_log = os.path.join(pdir, cfg.service_log)
    if os.path.exists(service_log):
        try:
            result = subprocess.run(['tail', '-n', '5', service_log], 
                                  capture_output=True, text=True, timeout=5)
            print(result.stdout)
        except Exception as e:
            print(f"Error reading service log: {e}")
    else:
        print("No service log yet")
    
    print(f"{'='*50}\n")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description='MSE Control (msectl) - One-click launcher for LIVE-lite in WSL'
    )
    parser.add_argument('command', nargs='?', default='help',
                       choices=['start', 'stop', 'status', 'doctor', 'tail', 'help'])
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
    
    return 1


if __name__ == '__main__':
    sys.exit(main())
