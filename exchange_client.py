import ccxt
import os
import json
import requests
from typing import Dict, List, Any, Optional
from datetime import datetime, timezone
from utils.api_resolver import ApiResolveReason
from core.account_snapshot import AccountSnapshot
from core.typing_utils import to_float, to_int, to_bool, NumericParseError

class ExchangeClient:
    def __init__(self, account_id: str, account_config: Dict[str, Any], skip_validation: bool = False):
        self.account_id = account_id
        self.exchange_name = account_config.get('exchange', 'binance')
        self.markets = account_config.get('markets', ['spot'])
        self.read_only = account_config.get('read_only', True)
        self.skip_validation = skip_validation
        
        self.api_key = account_config.get('api_key')
        self.api_secret = account_config.get('api_secret')
        self.has_api = bool(self.api_key and self.api_secret)
        self.api_reason = account_config.get('api_reason', ApiResolveReason.SUCCESS.value)
        
        # Time sync for clock skew handling
        self.time_offset_ms = 0
        self.last_sync_ts = 0.0
        self.sync_interval_sec = 60  # Sync time every minute
        
        self.client = None
        if self.has_api:
            try:
                self.client = ccxt.binance({
                    'apiKey': self.api_key,
                    'secret': self.api_secret,
                    'enableRateLimit': True,
                    'options': {'defaultType': 'future' if 'usdm_futures' in self.markets else 'spot'}
                })
                # Monkey patch timestamp method
                original_milliseconds = self.client.milliseconds
                self.client.milliseconds = lambda: self.get_timestamp()
                # Sync time before validation
                self.sync_time_offset()
                # Validate API by fetching account (skip for offline audits)
                if not skip_validation:
                    self.validate_api()
            except Exception as e:
                self.client = None
                self.api_reason = ApiResolveReason.NETWORK_ERROR.value
                print(f"ExchangeClient {account_id}: init failed {e}")
        else:
            self.api_reason = account_config.get('api_reason', ApiResolveReason.NO_ENV_KEYS.value)

    @property
    def exchange(self) -> str:
        """Alias used by guard checks; returns exchange name."""
        return self.exchange_name

    def validate_api(self):
        """Validate API keys by fetching account info."""
        if not self.client:
            self.api_reason = ApiResolveReason.INVALID_KEYS.value
            return
        try:
            # For futures, use fetch_balance instead of fetch_account
            balance = self.client.fetch_balance()
            # If successful, keep SUCCESS
            self.api_reason = ApiResolveReason.SUCCESS.value
        except ccxt.AuthenticationError:
            self.api_reason = ApiResolveReason.INVALID_KEYS.value
        except ccxt.PermissionDenied:
            self.api_reason = ApiResolveReason.NO_PERMISSION.value
        except Exception as e:
            error_msg = str(e)
            if '-1021' in error_msg or 'Timestamp for this request was' in error_msg:
                # Clock skew detected
                self.api_reason = ApiResolveReason.CLOCK_SKEW.value
                print(f"ExchangeClient {self.account_id}: clock skew detected, syncing time")
                self.sync_time_offset()
                # Try once more
                try:
                    balance = self.client.fetch_balance()
                    # Keep CLOCK_SKEW to indicate time was synced
                    print(f"ExchangeClient {self.account_id}: validation succeeded after time sync")
                except Exception as e2:
                    # Still CLOCK_SKEW if retry failed
                    print(f"ExchangeClient {self.account_id}: validation still failed after time sync {e2}")
            else:
                self.api_reason = ApiResolveReason.NETWORK_ERROR.value
                print(f"ExchangeClient {self.account_id}: validation failed {e}")

    def sync_time_offset(self) -> None:
        """Sync time offset with Binance server using raw requests."""
        url = "https://fapi.binance.com/fapi/v1/time"
        max_attempts = 2
        for attempt in range(max_attempts):
            try:
                import time
                local_ms = int(time.time() * 1000)
                r = requests.get(url, timeout=2)
                r.raise_for_status()
                data = r.json()
                server_ms = int(data["serverTime"])
                self.time_offset_ms = server_ms - local_ms
                self.last_sync_ts = time.time()
                print(f"TIME_SYNC account={self.account_id} offset_ms={self.time_offset_ms} server={server_ms} local={local_ms}")
                return
            except Exception as e:
                print(f"ExchangeClient {self.account_id}: time sync failed {str(e)}")
                if attempt == 0:
                    continue  # Retry once
                break

    def get_timestamp(self) -> int:
        """Get timestamp with offset for signed requests."""
        import time
        now_ms = int(time.time() * 1000)
        # Check if need to resync
        if time.time() - self.last_sync_ts > self.sync_interval_sec:
            self.sync_time_offset()
        return now_ms + self.time_offset_ms

    def _fapi_private_get(self, path: str, params: dict | None = None, api: str = "fapiPrivateV2") -> dict:
        """
        Raw signed request to Binance USD-M Futures private endpoints via ccxt.
        Avoids ccxt auto-method names like fapiPrivateV2_get_account.
        """
        if params is None:
            params = {}
        # Base URL already includes /fapi; version is selected by api namespace
        return self.client.request(path, api=api, method="GET", params=params)

    def get_permissions(self) -> Dict[str, Any]:
        if self.api_reason != ApiResolveReason.SUCCESS.value:
            return {'api_status': self.api_reason, 'trade_enabled': False, 'futures_enabled': False, 'withdraw_enabled': False}
        try:
            # Check permissions by fetching balance
            balance = self.client.fetch_balance()
            permissions = {
                'api_status': 'OK',
                'trade_enabled': True,  # Assume if keys work
                'futures_enabled': 'usdm_futures' in self.markets,
                'withdraw_enabled': False  # Always false for security
            }
            return permissions
        except Exception as e:
            return {'api_status': 'PERMISSION_DENIED', 'error': str(e), 'trade_enabled': False, 'futures_enabled': False, 'withdraw_enabled': False}

    def get_balances(self) -> Dict[str, Any]:
        if not self.has_api:
            return {'total': {}, 'free': {}, 'used': {}, 'equity': 0, 'available': 0}
        if not self.client:
            return {'total': {}, 'free': {}, 'used': {}, 'equity': 0, 'available': 0}
        try:
            balance = self.client.fetch_balance()
            return {
                'total': balance.get('total', {}),
                'free': balance.get('free', {}),
                'used': balance.get('used', {}),
                'equity': balance.get('totalWalletBalance', 0),
                'available': balance.get('availableBalance', 0)
            }
        except Exception as e:
            return {'error': str(e), 'equity': 0, 'available': 0}

    def get_positions(self) -> List[Dict[str, Any]]:
        if not self.has_api or 'usdm_futures' not in self.markets:
            return []
        if not self.client:
            return []
        try:
            positions = self.client.fetch_positions()
            return [{
                'symbol': p['symbol'],
                'side': p['side'],
                'size': p['contracts'],
                'entry_price': p['entryPrice'],
                'mark_price': p['markPrice'],
                'pnl': p['unrealizedPnl'],
                'leverage': p['leverage']
            } for p in positions if p['contracts'] > 0]
        except Exception as e:
            return [{'error': str(e)}]

    def get_open_orders(self) -> List[Dict[str, Any]]:
        if not self.has_api:
            return []
        if not self.client:
            return []
        try:
            orders = self.client.fetch_open_orders()
            return [{
                'id': o['id'],
                'symbol': o['symbol'],
                'side': o['side'],
                'amount': o['amount'],
                'price': o['price'],
                'status': o['status']
            } for o in orders]
        except Exception as e:
            return [{'error': str(e)}]

    def get_account_snapshot(self) -> Dict[str, Any]:
        balances = self.get_balances()
        positions = self.get_positions()
        permissions = self.get_permissions()
        return {
            'account_id': self.account_id,
            'permissions': permissions,
            'balances': balances,
            'positions': positions,
            'open_orders': self.get_open_orders(),
            'equity': balances.get('equity', 0),
            'free': balances.get('available', 0),
            'positions_count': len(positions) if isinstance(positions, list) else 0
        }

    def fetch_deposits(self, since: int = None) -> List[Dict]:
        """Fetch deposit history."""
        if not self.has_api or not self.client:
            return []
        try:
            params = {}
            if since:
                params['startTime'] = since
            deposits = self.client.sapi_get_capital_deposit_hisrec(params)
            return deposits if isinstance(deposits, list) else []
        except Exception as e:
            print(f"ExchangeClient {self.account_id}: fetch_deposits failed {e}")
            return []

    def fetch_withdrawals(self, since: int = None) -> List[Dict]:
        """Fetch withdrawal history."""
        if not self.has_api or not self.client:
            return []
        try:
            params = {}
            if since:
                params['startTime'] = since
            withdrawals = self.client.sapi_get_capital_withdraw_history(params)
            return withdrawals if isinstance(withdrawals, list) else []
        except Exception as e:
            print(f"ExchangeClient {self.account_id}: fetch_withdrawals failed {e}")
            return []

    def fetch_funding(self, since: int = None) -> List[Dict]:
        """Fetch funding fee history."""
        if not self.has_api or not self.client:
            return []
        try:
            params = {'incomeType': 'FUNDING_FEE'}
            if since:
                params['startTime'] = since
            funding = self.client.fapiPrivateV2_get_income(params)
            return funding if isinstance(funding, list) else []
        except Exception as e:
            print(f"ExchangeClient {self.account_id}: fetch_funding failed {e}")
            return []

    def fetch_account_snapshot(self, source: str, profile: str | None = None) -> AccountSnapshot | None:
        """Fetch account snapshot from Binance /fapi/v2/account."""
        if not self.has_api or not self.client:
            return None
        try:
            # Fetch account info
            account_info = self._fapi_private_get("account")
            positions = account_info.get('positions', [])
            try:
                positions_count = sum(1 for p in positions if abs(to_float(p.get('positionAmt', 0), 'positionAmt', default=0.0)) > 0)
            except NumericParseError:
                positions_count = 0
            # Try to fetch open orders count if supported
            open_orders_count = 0
            try:
                open_orders = self.client.fetch_open_orders()
                open_orders_count = len(open_orders) if isinstance(open_orders, list) else 0
            except Exception:
                open_orders_count = 0

            return AccountSnapshot(
                account_id=self.account_id,
                market="USD-M Futures",
                equity=to_float(account_info.get('totalWalletBalance', 0), 'equity', default=0.0) or 0.0,
                free_margin=to_float(account_info.get('availableBalance', 0), 'free_margin', default=0.0) or 0.0,
                positions=positions_count,
                can_trade=to_bool(account_info.get('canTrade', False), 'can_trade', default=False),
                ts_utc=datetime.now(timezone.utc),
                source=source,
                profile=profile
            )
        except Exception as e:
            error_msg = str(e)
            if ("-1021" in error_msg or "Invalid timestamp" in error_msg or "timestamp" in error_msg.lower()) and not hasattr(self, '_retry_1021_done'):
                # Clock skew, sync time and retry once
                print(f"ExchangeClient {self.account_id}: -1021 detected, syncing time and retrying")
                self.sync_time_offset()
                self._retry_1021_done = True
                try:
                    account_info = self._fapi_private_get("account")
                    positions = account_info.get('positions', [])
                    try:
                        positions_count = sum(1 for p in positions if abs(to_float(p.get('positionAmt', 0), 'positionAmt', default=0.0)) > 0)
                    except NumericParseError:
                        positions_count = 0
                    return AccountSnapshot(
                        account_id=self.account_id,
                        market="USD-M Futures",
                        equity=to_float(account_info.get('totalWalletBalance', 0), 'equity', default=0.0) or 0.0,
                        free_margin=to_float(account_info.get('availableBalance', 0), 'free_margin', default=0.0) or 0.0,
                        positions=positions_count,
                        can_trade=to_bool(account_info.get('canTrade', False), 'can_trade', default=False),
                        ts_utc=datetime.now(timezone.utc),
                        source=source,
                        profile=profile
                    )
                except Exception as e2:
                    print(f"ExchangeClient {self.account_id}: fetch_account_snapshot still failed after time sync {e2}")
            else:
                print(f"ExchangeClient {self.account_id}: fetch_account_snapshot failed {e}")
            return None

    def get_account_snapshot(self, source: str = 'RUN_SERVICE', profile: str | None = None) -> Dict[str, Any] | None:
        """Convenience wrapper returning dict fields expected by run_service."""
        snap = self.fetch_account_snapshot(source, profile)
        if not snap:
            return None
        return {
            'account_id': snap.account_id,
            'market': snap.market,
            'equity': snap.equity,
            'free_margin': snap.free_margin,
            'positions_count': snap.positions,
            'open_orders_count': 0,  # best-effort; fetch_open_orders not always available
            'can_trade': snap.can_trade,
            'ts_utc': snap.ts_utc.isoformat(),
            'source': snap.source,
            'profile': snap.profile
        }