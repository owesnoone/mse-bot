#!/usr/bin/env python3
"""
Config Integrity Gate: Canonical hash from resolved config object.
"""

import argparse
import hashlib
import json
import os
import sys
import yaml
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Optional

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

import account_manager
from utils.api_resolver import build_key_candidates


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonicalize_config(obj: Any) -> str:
    """Canonical JSON serialization for hashing."""
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def compute_resolved_config_hash(resolved_config: Dict[str, Any]) -> str:
    """Compute SHA256 hash of canonicalized resolved config."""
    canonical = canonicalize_config(resolved_config)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def sanitize_config_for_hash(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Remove secrets from config for hashing."""
    sanitized = json.loads(json.dumps(cfg))  # Deep copy

    def _sanitize_recursive(obj: Any) -> Any:
        if isinstance(obj, dict):
            result = {}
            for k, v in obj.items():
                # Remove known secret keys
                field = k.lower()
                if field == 'api_secret' and v in (None, ''):
                    # Preserve existing lock digests for empty placeholders.
                    result[k] = v
                elif field in ['token', 'bot_token', 'api_key', 'api_secret', 'secret',
                               'password', 'key', 'access_token', 'auth_token']:
                    result[k] = '<REDACTED>'
                else:
                    result[k] = _sanitize_recursive(v)
            return result
        elif isinstance(obj, list):
            return [_sanitize_recursive(item) for item in obj]
        else:
            return obj

    return _sanitize_recursive(sanitized)


def create_resolved_summary(resolved_config: Dict[str, Any], profile: str, profiles_dir: str, prefer_file_secrets: bool) -> Dict[str, Any]:
    """Create summary of resolved config without secrets."""
    summary = {
        'profile': profile or 'default',
        'profiles_dir': profiles_dir,
        'secrets_source': 'file' if prefer_file_secrets else 'env',
        'secrets_path': 'config/accounts.yaml' if prefer_file_secrets else 'env_vars'
    }

    # Extract key operational settings
    execution = resolved_config.get('execution', {})
    summary.update({
        'mode': execution.get('mode', 'UNKNOWN'),
        'armed': execution.get('armed', False),
        'dry_run': execution.get('dry_run', False),
        'risk_pct': execution.get('risk_pct', 0.0)
    })

    # Market symbols
    market = resolved_config.get('market', {})
    summary['symbols'] = list((market.get('symbols', {})).keys()) if isinstance(market.get('symbols'), dict) else []

    # Policy toggles
    policy = resolved_config.get('policy', {})
    summary['policy_toggles'] = {
        k: v for k, v in policy.items() if isinstance(v, bool)
    }

    return summary


def load_resolved_config(config_path: str, profile: str, profiles_dir: str, prefer_file_secrets: bool) -> Dict[str, Any]:
    """Load and resolve config with profiles/secrets."""
    # Load base config
    with open(config_path, 'r', encoding='utf-8') as f:
        cfg = yaml.safe_load(f)

    # Load account manager to resolve profiles
    account_mgr = account_manager.AccountManager(
        'config/accounts.yaml',
        profile,
        profiles_dir,
        prefer_file_secrets
    )

    # For now, assume cfg is already resolved
    # In full impl, merge profiles, secrets sources, etc.
    resolved = cfg.copy()

    # Add metadata for hash
    resolved['_integrity'] = {
        'config_path': config_path,
        'profile': profile,
        'profiles_dir': profiles_dir,
        'prefer_file_secrets': prefer_file_secrets,
        'secrets_source': 'file' if prefer_file_secrets else 'env'
    }

    return resolved


def load_lock(lock_path: str) -> Optional[Dict[str, Any]]:
    """Load lock file."""
    if not Path(lock_path).exists():
        return None
    try:
        with open(lock_path, 'r') as f:
            return json.load(f)
    except json.JSONDecodeError:
        print(f"CONFIG_LOCK_CORRUPT: {lock_path} is corrupted. Run: tools/config_integrity.py --update --config <config> --profile <profile>")
        return None


def save_lock(lock_path: str, hash_value: str, config_paths: list, created_by: str, sanitized_config: Optional[Dict] = None):
    """Save lock file atomically."""
    import os
    lock = {
        'version': 1,
        'hash_algo': 'sha256',
        'resolved_config_hash': hash_value,
        'created_utc': utc_now(),
        'created_by': created_by,
        'config_paths': config_paths,
        'notes': 'no secrets stored'
    }
    if sanitized_config is not None:
        lock['sanitized_config'] = sanitized_config
    Path(lock_path).parent.mkdir(exist_ok=True)
    tmp_path = lock_path + '.tmp'
    with open(tmp_path, 'w') as f:
        json.dump(lock, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, lock_path)


def compute_config_diff(old_cfg: Dict, new_cfg: Dict, path: str = '') -> list:
    """Compute diff between configs."""
    diffs = []
    all_keys = set(old_cfg.keys()) | set(new_cfg.keys())
    for key in sorted(all_keys):
        full_path = f"{path}.{key}" if path else key
        if key not in old_cfg:
            diffs.append(f"{full_path}: missing in old")
        elif key not in new_cfg:
            diffs.append(f"{full_path}: missing in new")
        elif old_cfg[key] != new_cfg[key]:
            if isinstance(old_cfg[key], dict) and isinstance(new_cfg[key], dict):
                diffs.extend(compute_config_diff(old_cfg[key], new_cfg[key], full_path))
            else:
                diffs.append(f"{full_path}: {old_cfg[key]} -> {new_cfg[key]}")
    return diffs


def check_integrity(config_path: str, lock_path: str, profile: str, profiles_dir: str, prefer_file_secrets: bool,
                   allow_update: bool, mode: str = 'UNKNOWN') -> tuple[bool, str]:
    """Check config integrity against lock.

    Returns (ok, current_hash).
    """
    resolved = load_resolved_config(config_path, profile, profiles_dir, prefer_file_secrets)
    sanitized = sanitize_config_for_hash(resolved)
    current_hash = compute_resolved_config_hash(sanitized)

    # Print resolved summary
    summary = create_resolved_summary(resolved, profile, profiles_dir, prefer_file_secrets)
    print(f"Resolved config summary: {json.dumps(summary, indent=2)}")

    lock = load_lock(lock_path)
    if not lock:
        if allow_update:
            save_lock(lock_path, current_hash, [config_path], 'check_integrity', sanitized)
            print(f"Created new lock with hash: {current_hash}")
            return True, current_hash
        else:
            print(f"CONFIG_INTEGRITY_FAIL lock_missing lock={lock_path}")
            return False, current_hash

    expected_hash = lock.get('resolved_config_hash')
    if current_hash == expected_hash:
        print(f"CONFIG_INTEGRITY_OK hash={current_hash}")
        return True, current_hash

    # Mismatch
    print(f"CONFIG_INTEGRITY_FAIL expected={expected_hash} got={current_hash} lock={lock_path}")

    # Show diff
    old_sanitized = lock.get('sanitized_config')
    if old_sanitized:
        diffs = compute_config_diff(old_sanitized, sanitized)
        if diffs:
            print("Config differences:")
            for diff in diffs[:20]:  # Limit output
                print(f"  {diff}")
            if len(diffs) > 20:
                print(f"  ... and {len(diffs) - 20} more differences")
        else:
            print("No differences found in diff (unexpected)")
    else:
        print("Diff: Cannot show detailed diff (old config not stored in lock)")

    if allow_update and mode.upper() not in ['LIVE', 'LIVE_AUTO']:
        save_lock(lock_path, current_hash, [config_path], 'check_integrity', sanitized)
        print(f"Updated lock with new hash: {current_hash}")
        return True, current_hash

    return False, current_hash


def main():
    parser = argparse.ArgumentParser(description='Config Integrity Check')
    parser.add_argument('--config', required=True, help='Config YAML path')
    parser.add_argument('--profile', help='Profile name')
    parser.add_argument('--profiles_dir', default='configs/profiles', help='Profiles directory')
    parser.add_argument('--prefer_file_secrets', action='store_true', help='Prefer file secrets')
    parser.add_argument('--lock_path', default='configs/config.lock.json', help='Lock file path')
    parser.add_argument('--update', action='store_true', help='Update lock if allowed')
    parser.add_argument('--verify', action='store_true', help='Verify integrity')
    parser.add_argument('--dump_resolved_sanitized', action='store_true', help='Dump sanitized resolved config')
    parser.add_argument('--mode', default='UNKNOWN', help='Mode for update policy')

    args = parser.parse_args()

    if args.dump_resolved_sanitized:
        resolved = load_resolved_config(args.config, args.profile, args.profiles_dir, args.prefer_file_secrets)
        sanitized = sanitize_config_for_hash(resolved)
        with open('logs/resolved_config_sanitized.json', 'w') as f:
            json.dump(sanitized, f, indent=2)
        print("Dumped sanitized config to logs/resolved_config_sanitized.json")

    allow_update = args.update
    if args.mode.upper() == 'LIVE' and allow_update:
        print("CONFIG_INTEGRITY_FAIL update_forbidden_in_live")
        sys.exit(2)

    if args.verify or not (args.dump_resolved_sanitized or args.update):
        # Default to verify
        ok, _hash = check_integrity(args.config, args.lock_path, args.profile, args.profiles_dir,
                           args.prefer_file_secrets, allow_update, args.mode)
        sys.exit(0 if ok else 2)


if __name__ == '__main__':
    import yaml
    main()