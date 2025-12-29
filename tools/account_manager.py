import yaml
from pathlib import Path
from typing import Dict, Any
from utils.api_resolver import resolve_binance_api, ApiResolveReason

class AccountManager:
    def __init__(self, config_path: str):
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)
        self.accounts = self.config.get('accounts', {})

    def get_active_accounts(self) -> list[str]:
        """Return list of active account IDs."""
        return list(self.accounts.keys())

    def get_account_config(self, account_id: str) -> Dict[str, Any]:
        """Get account config, including resolved API creds."""
        print(f"DEBUG get_account_config called for {account_id}")  # Debug
        if account_id not in self.accounts:
            raise ValueError(f"Account {account_id} not found")
        cfg = self.accounts[account_id].copy()
        # Resolve API creds from env
        resolved = resolve_binance_api(account_id)
        print(f"DEBUG resolved for {account_id}: ok={resolved.ok}, reason={resolved.reason}")  # Debug
        cfg['api_key'] = resolved.api_key
        cfg['api_secret'] = resolved.api_secret
        cfg['api_ok'] = resolved.ok
        cfg['api_reason'] = resolved.reason.value
        cfg['api_key_env'] = resolved.key_env
        cfg['api_secret_env'] = resolved.secret_env
        print(f"DEBUG cfg after update: {list(cfg.keys())}")  # Debug
        return cfg

    def has_api_keys(self, account_id: str) -> bool:
        """Check if account has valid API keys."""
        cfg = self.get_account_config(account_id)
        return cfg['api_ok']