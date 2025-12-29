import yaml
from pathlib import Path
from typing import Dict, Any
from utils.api_resolver import resolve_binance_api, ApiResolveReason

class AccountManager:
    def __init__(self, config_path: str, profile: str = None, profiles_dir: str = 'configs/profiles', prefer_file: bool = False):
        self.config_path = config_path
        self.profile = profile
        self.profiles_dir = profiles_dir
        self.prefer_file = prefer_file
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)
        # Support both 'accounts' (multi-account) and 'account' (single) formats
        if 'accounts' in self.config:
            self.accounts = self.config.get('accounts', {})
        elif 'account' in self.config:
            # Single account format - wrap in dict with default key
            self.accounts = {'default': self.config.get('account', {})}

    def get_active_accounts(self) -> list[str]:
        """Return list of active account IDs."""
        return list(self.accounts.keys())

    def get_account_config(self, account_id: str) -> Dict[str, Any]:
        """Get account config, including resolved API creds."""
        if account_id not in self.accounts:
            raise ValueError(f"Account {account_id} not found")
        cfg = self.accounts[account_id].copy()
        # Resolve API creds from env or file
        resolved = resolve_binance_api(account_id, self.profile, self.profiles_dir, self.prefer_file)
        cfg['api_key'] = resolved.api_key
        cfg['api_secret'] = resolved.api_secret
        cfg['api_ok'] = resolved.ok
        cfg['api_reason'] = resolved.reason.value
        cfg['api_key_env'] = resolved.key_env
        cfg['api_secret_env'] = resolved.secret_env
        cfg['api_source'] = resolved.source
        cfg['api_profile_name'] = resolved.profile_name
        cfg['api_profile_path'] = resolved.profile_path
        return cfg

    def has_api_keys(self, account_id: str) -> bool:
        """Check if account has valid API keys."""
        cfg = self.get_account_config(account_id)
        return cfg['api_ok']