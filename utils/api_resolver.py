import os
import re
from typing import Dict, List, Tuple, Optional
from enum import Enum
from accounts.profile_loader import load_profile_secrets

class ApiResolveReason(Enum):
    NO_ENV_KEYS = "NO_ENV_KEYS"
    PARTIAL_KEYS = "PARTIAL_KEYS"
    INVALID_KEYS = "INVALID_KEYS"
    NO_PERMISSION = "NO_PERMISSION"
    NETWORK_ERROR = "NETWORK_ERROR"
    CLOCK_SKEW = "CLOCK_SKEW"
    NO_PROFILE_FILE = "NO_PROFILE_FILE"
    SUCCESS = "SUCCESS"

class ResolvedAccount:
    def __init__(self, account_id: str, api_key: str, api_secret: str, reason: ApiResolveReason, key_env: str, secret_env: str, source: str = "ENV", profile_name: Optional[str] = None, profile_path: Optional[str] = None):
        self.account_id = account_id
        self.api_key = api_key
        self.api_secret = api_secret
        self.reason = reason
        self.key_env = key_env
        self.secret_env = secret_env
        self.source = source
        self.profile_name = profile_name
        self.profile_path = profile_path
        self.ok = reason == ApiResolveReason.SUCCESS

def normalize_account_id(account_id: str) -> str:
    """Normalize account_id: lowercase, strip, replace - and spaces with _."""
    normalized = account_id.lower().strip()
    normalized = re.sub(r'[^a-z0-9]+', '_', normalized)
    return normalized

def build_key_candidates(account_id: str) -> List[Tuple[str, str]]:
    """Build list of (key_env, secret_env) candidates in priority order."""
    norm = normalize_account_id(account_id)
    candidates = [
        # Primary: scoped
        (f"BINANCE_{norm.upper()}_API_KEY", f"BINANCE_{norm.upper()}_SECRET_KEY"),
        # Secondary: generic
        ("BINANCE_API_KEY", "BINANCE_SECRET_KEY"),
        # Tertiary: legacy
        ("BINANCE_KEY", "BINANCE_SECRET"),
    ]
    return candidates

def resolve_binance_api(account_id: str, profile: Optional[str] = None, profiles_dir: str = 'configs/profiles', prefer_file: bool = False) -> ResolvedAccount:
    """Resolve Binance API credentials from environment variables or profile files."""
    profile_name = profile or normalize_account_id(account_id)
    
    # Try ENV first (unless prefer_file)
    if not prefer_file:
        candidates = build_key_candidates(account_id)
        for key_env, secret_env in candidates:
            key = os.getenv(key_env, '').strip()
            secret = os.getenv(secret_env, '').strip()
            if key and secret:
                return ResolvedAccount(account_id, key, secret, ApiResolveReason.SUCCESS, key_env, secret_env, source="ENV")
            elif key or secret:
                return ResolvedAccount(account_id, '', '', ApiResolveReason.PARTIAL_KEYS, key_env if key else '', secret_env if secret else '', source="ENV")
    
    # Try FILE
    profile_secrets = load_profile_secrets(profile_name, profiles_dir)
    if profile_secrets:
        if profile_secrets.api_key and profile_secrets.secret_key:
            return ResolvedAccount(
                account_id, 
                profile_secrets.api_key, 
                profile_secrets.secret_key, 
                ApiResolveReason.SUCCESS, 
                '', '', 
                source="FILE", 
                profile_name=profile_secrets.profile_name, 
                profile_path=profile_secrets.path
            )
        else:
            return ResolvedAccount(
                account_id, 
                '', '', 
                ApiResolveReason.PARTIAL_KEYS, 
                '', '', 
                source="FILE", 
                profile_name=profile_secrets.profile_name, 
                profile_path=profile_secrets.path
            )
    
    # If prefer_file, try ENV as fallback
    if prefer_file:
        candidates = build_key_candidates(account_id)
        for key_env, secret_env in candidates:
            key = os.getenv(key_env, '').strip()
            secret = os.getenv(secret_env, '').strip()
            if key and secret:
                return ResolvedAccount(account_id, key, secret, ApiResolveReason.SUCCESS, key_env, secret_env, source="ENV")
            elif key or secret:
                return ResolvedAccount(account_id, '', '', ApiResolveReason.PARTIAL_KEYS, key_env if key else '', secret_env if secret else '', source="ENV")
    
    # No keys found
    if prefer_file:
        return ResolvedAccount(account_id, '', '', ApiResolveReason.NO_PROFILE_FILE, '', '', source="FILE", profile_name=profile_name)
    else:
        return ResolvedAccount(account_id, '', '', ApiResolveReason.NO_ENV_KEYS, '', '')