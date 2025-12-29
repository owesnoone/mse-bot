import os
import yaml
from pathlib import Path
from typing import Optional, Dict, Any
from dataclasses import dataclass

@dataclass
class ProfileSecrets:
    account_id: str
    api_key: str
    secret_key: str
    source: str  # "ENV" or "FILE"
    profile_name: Optional[str]
    path: Optional[str]

def normalize_profile_name(name: str) -> str:
    """Normalize profile name: lowercase, strip, replace - and spaces with _."""
    normalized = name.lower().strip()
    normalized = normalized.replace('-', '_').replace(' ', '_')
    # Keep only alphanumeric and underscore
    import re
    normalized = re.sub(r'[^a-z0-9_]', '_', normalized)
    return normalized

def load_env_profile(profile_name: str, profiles_dir: str) -> Optional[Dict[str, str]]:
    """Load profile from .env file."""
    env_path = Path(profiles_dir) / f"{profile_name}.env"
    if not env_path.exists():
        return None
    secrets = {}
    with open(env_path, 'r') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' in line:
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                secrets[key] = value
    return secrets

def load_yaml_profile(profile_name: str, profiles_dir: str) -> Optional[Dict[str, Any]]:
    """Load profile from .yaml file."""
    yaml_path = Path(profiles_dir) / f"{profile_name}.yaml"
    if not yaml_path.exists():
        return None
    with open(yaml_path, 'r') as f:
        data = yaml.safe_load(f)
    return data

def extract_keys_from_profile(profile_data: Dict[str, Any]) -> tuple[str, str]:
    """Extract api_key and secret_key from profile data."""
    if 'binance' in profile_data:
        # YAML format with binance section
        binance = profile_data['binance']
        api_key = binance.get('api_key', '')
        secret_key = binance.get('secret_key', '')
    elif 'api_key' in profile_data:
        # YAML format with direct keys
        api_key = profile_data.get('api_key', '')
        secret_key = profile_data.get('api_secret', '')
    else:
        # ENV format - look for normalized keys
        api_key = profile_data.get('BINANCE_API_KEY', '')
        secret_key = profile_data.get('BINANCE_SECRET_KEY', '')
        # Also check for account-specific keys like OWESNOONE_API_KEY
        for key in profile_data:
            if key.endswith('_API_KEY'):
                api_key = profile_data[key]
                secret_key = profile_data.get(key.replace('_API_KEY', '_API_SECRET'), '')
                break
    return api_key, secret_key

def load_profile_secrets(profile_name: str, profiles_dir: str = 'configs/profiles') -> Optional[ProfileSecrets]:
    """Load secrets from profile file."""
    # Check security once per load
    check_gitignore(profiles_dir)
    
    # Try .env first
    profile_data = load_env_profile(profile_name, profiles_dir)
    if profile_data:
        api_key, secret_key = extract_keys_from_profile(profile_data)
        account_id = profile_data.get('BINANCE_ACCOUNT_ID', profile_name)
        profile_path = str(Path(profiles_dir) / f"{profile_name}.env")
        check_profile_security(profile_path)
        return ProfileSecrets(
            account_id=account_id,
            api_key=api_key,
            secret_key=secret_key,
            source='FILE',
            profile_name=profile_name,
            path=profile_path
        )
    
    # Try .yaml
    profile_data = load_yaml_profile(profile_name, profiles_dir)
    if profile_data:
        api_key, secret_key = extract_keys_from_profile(profile_data)
        account_id = profile_data.get('account_id', profile_name)
        profile_path = str(Path(profiles_dir) / f"{profile_name}.yaml")
        check_profile_security(profile_path)
        return ProfileSecrets(
            account_id=account_id,
            api_key=api_key,
            secret_key=secret_key,
            source='FILE',
            profile_name=profile_name,
            path=profile_path
        )
    
    return None

def check_profile_security(profile_path: str) -> bool:
    """Check if profile file has secure permissions (600 or stricter)."""
    path = Path(profile_path)
    if not path.exists():
        return True  # Not our concern
    try:
        import stat
        stat_info = path.stat()
        mode = stat_info.st_mode
        # Check if readable/writable by group or others
        if mode & (stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH):
            print(f"WARNING: Profile file {profile_path} has loose permissions. Consider chmod 600.")
            return False
        return True
    except ImportError:
        # On Windows, stat module may not have these constants
        print(f"WARNING: Cannot check permissions on Windows for {profile_path}. Ensure file is not accessible to other users.")
        return True  # Assume ok on Windows
    except Exception as e:
        print(f"WARNING: Error checking permissions for {profile_path}: {e}")
        return False

def check_gitignore(profiles_dir: str) -> bool:
    """Check if profiles dir is in .gitignore."""
    gitignore_path = Path('.gitignore')
    if not gitignore_path.exists():
        print(f"WARNING: No .gitignore file found. Add '{profiles_dir}/*' to prevent committing secrets.")
        return False
    with open(gitignore_path, 'r') as f:
        content = f.read()
    ignored = f"{profiles_dir}/*" in content or f"{profiles_dir}/" in content or profiles_dir in content
    if not ignored:
        print(f"WARNING: Profiles directory '{profiles_dir}' not in .gitignore. Add '{profiles_dir}/*' to prevent committing secrets.")
    return ignored