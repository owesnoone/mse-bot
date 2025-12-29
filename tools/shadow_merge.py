import argparse
import csv
import hashlib
import json
import pathlib
from datetime import datetime
import json as json_module

def load_json(path):
    if not path.exists():
        return {}
    with open(path, 'r') as f:
        return json.load(f)

def save_json(data, path):
    with open(path, 'w') as f:
        json.dump(data, f, indent=2)

def compute_merge_id(pack_id, timestamp, policy_hash):
    return hashlib.sha1(f"SHADOW_MERGE|{pack_id}|{timestamp}|{policy_hash}".encode()).hexdigest()

def merge_policies(main_policy, shadow_policy, eval_summary):
    changes = []
    for key, new_entry in shadow_policy.items():
        old_entry = main_policy.get(key, {})
        old_state = old_entry.get('state', 'ALLOW')
        new_state = new_entry.get('state')
        if old_state != new_state:
            changes.append({
                'key': key,
                'from': old_state,
                'to': new_state
            })
            main_policy[key] = new_entry
    return main_policy, changes

def check_rollback(current_metrics, baseline_metrics, trades_since_merge, cooldown_trades, rollback_delta_E, rollback_dd_guard):
    if trades_since_merge < cooldown_trades:
        return False
    current_e = current_metrics.get('expectancy', 0)
    baseline_e = baseline_metrics.get('expectancy', 0)
    current_dd = current_metrics.get('max_dd_r', 0)
    baseline_dd = baseline_metrics.get('max_dd_r', 0)
    if current_e <= baseline_e + rollback_delta_E or current_dd >= baseline_dd + rollback_dd_guard:
        return True
    return False

def rollback_policy(main_policy_path, merge_id, history_path):
    history = load_json(history_path)
    for entry in history.get('entries', []):
        if entry['merge_id'] == merge_id:
            changes = entry['changes']
            main_policy = load_json(main_policy_path)
            for change in changes:
                key = change['key']
                from_state = change['from']
                if from_state == 'ALLOW':
                    # Remove the key to revert to ALLOW
                    main_policy.pop(key, None)
                else:
                    # Restore previous state
                    main_policy[key] = {'state': from_state, 'reason': 'ROLLBACK', 'source': 'SHADOW_ROLLBACK'}
            save_json(main_policy, main_policy_path)
            return True
    return False

def main():
    parser = argparse.ArgumentParser(description='Shadow Policy Auto-Merge + Rollback')
    parser.add_argument('--shadow_policy_path', required=True, help='Path to shadow policy JSON')
    parser.add_argument('--main_policy_path', required=True, help='Path to main policy JSON')
    parser.add_argument('--eval_summary', required=True, help='Path to shadow_eval_summary.json')
    parser.add_argument('--out', required=True, help='Output directory')
    parser.add_argument('--cooldown_trades', type=int, default=50, help='Trades before rollback check')
    parser.add_argument('--rollback_delta_E', type=float, default=-0.05, help='Rollback if expectancy drops by this')
    parser.add_argument('--rollback_dd_guard', type=float, default=0.15, help='Rollback if DD increases by this')
    parser.add_argument('--dry_run', action='store_true', help='Dry run: print actions without writing')
    args = parser.parse_args()

    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    eval_summary_path = pathlib.Path(args.eval_summary)
    eval_summary = load_json(eval_summary_path)
    verdict = eval_summary.get('verdict')

    shadow_policy_path = pathlib.Path(args.shadow_policy_path)
    main_policy_path = pathlib.Path(args.main_policy_path)
    history_path = out_dir / 'policy_history.json'

    events = []

    if verdict != 'KEEP':
        reason = f"Verdict is {verdict}, not KEEP"
        print(f"Skipping merge: {reason}")
        if not args.dry_run:
            events.append({
                'ts_utc': datetime.now().isoformat(),
                'run_id': 'SHADOW_MERGE',
                'symbol': '',
                'decision_id': '',
                'action_id': '',
                'event_type': 'POLICY_SHADOW_MERGE_SKIPPED',
                'side': '',
                'price': '',
                'qty': '',
                'r_multiple': '',
                'equity': '',
                'confidence_final': '',
                'market_state': '',
                'fsm_state': '',
                'reason': reason,
                'source': 'SHADOW_MERGE',
                'payload': json_module.dumps({'verdict': verdict})
            })
    else:
        shadow_policy = load_json(shadow_policy_path)
        main_policy = load_json(main_policy_path)
        baseline_metrics = eval_summary.get('baseline_metrics', {})
        shadow_metrics = eval_summary.get('shadow_metrics', {})

        pack_id = eval_summary.get('inputs', {}).get('baseline_pack_id', 'unknown')
        timestamp = datetime.now().isoformat()
        policy_hash = hashlib.sha1(json_module.dumps(shadow_policy, sort_keys=True).encode()).hexdigest()
        merge_id = compute_merge_id(pack_id, timestamp, policy_hash)

        history = load_json(history_path)
        if not history:
            history = {'entries': []}
        existing_merge_ids = {e['merge_id'] for e in history['entries']}
        if merge_id in existing_merge_ids:
            print(f"Merge already applied: {merge_id}")
            if not args.dry_run:
                events.append({
                    'ts_utc': timestamp,
                    'run_id': 'SHADOW_MERGE',
                    'symbol': '',
                    'decision_id': '',
                    'action_id': '',
                    'event_type': 'POLICY_SHADOW_MERGE_SKIPPED',
                    'side': '',
                    'price': '',
                    'qty': '',
                    'r_multiple': '',
                    'equity': '',
                    'confidence_final': '',
                    'market_state': '',
                    'fsm_state': '',
                    'reason': 'Idempotent: merge already applied',
                    'source': 'SHADOW_MERGE',
                    'payload': json_module.dumps({'merge_id': merge_id})
                })
        else:
            updated_main, changes = merge_policies(main_policy, shadow_policy, eval_summary)
            print(f"Merging {len(changes)} changes")
            for change in changes:
                print(f"  {change['key']}: {change['from']} -> {change['to']}")

            if not args.dry_run:
                save_json(updated_main, main_policy_path)
                history['entries'].append({
                    'merge_id': merge_id,
                    'timestamp': timestamp,
                    'source': 'SHADOW_KEEP',
                    'changes': changes,
                    'baseline_metrics': baseline_metrics,
                    'shadow_metrics': shadow_metrics
                })
                save_json(history, history_path)

                events.append({
                    'ts_utc': timestamp,
                    'run_id': 'SHADOW_MERGE',
                    'symbol': '',
                    'decision_id': '',
                    'action_id': merge_id,
                    'event_type': 'POLICY_SHADOW_MERGED',
                    'side': '',
                    'price': '',
                    'qty': '',
                    'r_multiple': '',
                    'equity': '',
                    'confidence_final': '',
                    'market_state': '',
                    'fsm_state': '',
                    'reason': f"Merged {len(changes)} changes",
                    'source': 'SHADOW_MERGE',
                    'payload': json_module.dumps({
                        'merge_id': merge_id,
                        'changes_count': len(changes),
                        'baseline_expectancy': baseline_metrics.get('expectancy'),
                        'shadow_expectancy': shadow_metrics.get('expectancy')
                    })
                })

    # Write summary
    summary = {
        'timestamp': datetime.now().isoformat(),
        'verdict': verdict,
        'merge_id': merge_id if 'merge_id' in locals() else None,
        'changes_count': len(changes) if 'changes' in locals() else 0,
        'dry_run': args.dry_run
    }
    save_json(summary, out_dir / 'shadow_merge_summary.json')

    # Write events
    # if events:
    #     with open(out_dir / 'events_unified_shadow_merge.csv', 'w', newline='') as f:
    #         writer = csv.DictWriter(f, fieldnames=events[0].keys())
    #         writer.writeheader()
    #         writer.writerows(events)

    print("Shadow merge complete. Outputs in: {}".format(out_dir))

if __name__ == "__main__":
    main()</content>
<parameter name="filePath">c:\mse_tg_bot\tools\shadow_merge.py