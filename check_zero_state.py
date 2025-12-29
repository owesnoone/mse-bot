#!/usr/bin/env python3
"""
Zero-state account check before LIVE-lite launch.
Verifies: positions=0, orders=0, can_trade=True, market=USD-M Futures
"""

import sys
sys.path.insert(0, '.')

import exchange_client
import account_manager

try:
    # Load account manager with file secrets preference
    acc_mgr = account_manager.AccountManager('config/accounts.yaml', 'owesnoone', 'configs/profiles', True)

    # Get account config
    acc_id = list(acc_mgr.get_active_accounts())[0]
    acc_cfg = acc_mgr.get_account_config(acc_id)

    # Create exchange client
    client = exchange_client.ExchangeClient(acc_id, acc_cfg)

    # Get snapshot
    snapshot = client.get_account_snapshot('ZERO_STATE_CHECK')

    if snapshot:
        print("\n✅ ACCOUNT SNAPSHOT")
        print(f"   account_id: {snapshot.get('account_id')}")
        print(f"   market: {snapshot.get('market')}")
        print(f"   equity: ${snapshot.get('equity', 0):.2f}")
        print(f"   free_margin: ${snapshot.get('free_margin', 0):.2f}")
        print(f"   can_trade: {snapshot.get('can_trade')}")
        print(f"   positions_count: {snapshot.get('positions_count')}")
        print(f"   open_orders_count: {snapshot.get('open_orders_count')}")
        
        print("\n🧪 ZERO-STATE CHECK")
        checks = []
        checks.append(("positions=0", snapshot.get('positions_count', 0) == 0))
        checks.append(("orders=0", snapshot.get('open_orders_count', 0) == 0))
        checks.append(("can_trade=True", snapshot.get('can_trade') == True))
        checks.append(("market=USD-M Futures", snapshot.get('market') == 'USD-M Futures'))
        
        for check_name, result in checks:
            symbol = "✅" if result else "❌"
            print(f"   {symbol} {check_name}: {result}")
        
        all_ok = all(check[1] for check in checks)
        
        print(f"\n{'='*60}")
        if all_ok:
            print("✅ READY FOR LIVE-LITE LAUNCH!")
            print("   All zero-state checks passed.")
            print("   Account is clean and ready to trade.")
            sys.exit(0)
        else:
            print("❌ NOT READY FOR LIVE-LITE")
            print("   Please fix the failed checks above:")
            for check_name, result in checks:
                if not result:
                    if "positions" in check_name:
                        print(f"      • Close all open positions")
                    elif "orders" in check_name:
                        print(f"      • Cancel all pending orders")
                    elif "can_trade" in check_name:
                        print(f"      • Check account trading permissions")
                    elif "market" in check_name:
                        print(f"      • Verify account is USD-M Futures market")
            print(f"\n   Then re-run this check:")
            print(f"      python check_zero_state.py")
            sys.exit(1)
    else:
        print("❌ Failed to get account snapshot")
        print("   Check API credentials and network connection")
        sys.exit(1)

except Exception as e:
    print(f"❌ Error: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)
