import argparse
import csv
import json
import pathlib
import statistics
from collections import defaultdict
from datetime import datetime
import json as json_module
import hashlib
from policy_matrix import load, save, apply_cut_l1, apply_allow

FINAL_EVENTS_DEFAULT = "CLOSE_EXECUTED,SL,TP1,TP2,EXPIRED"

def parse_ts(ts_str):
    if not ts_str:
        return None
    try:
        # Handle timezone format
        if '+' in ts_str:
            ts_str = ts_str.replace('+00:00', '+0000')
        elif ts_str.endswith('Z'):
            ts_str = ts_str[:-1] + '+0000'
        dt = datetime.datetime.strptime(ts_str, '%Y-%m-%dT%H:%M:%S%z')
        return dt.timestamp()
    except:
        try:
            return float(ts_str)
        except:
            return None

def get_trade_id(row):
    return (row.get('decision_id') or '').strip() or None

def get_r_multiple(open_row, close_row):
    for row in [close_row, open_row]:
        for key in ['r_multiple', 'R', 'pnl_r', 'net_r', 'r']:
            val = row.get(key, '').strip()
            if val:
                try:
                    return float(val.replace(',', '.'))
                except:
                    pass
    return None

def get_regime(row):
    for key in ['regime', 'market_state', 'fsm_state', 'state']:
        val = row.get(key, '').strip()
        if val:
            return val
    return 'UNKNOWN'

def load_events(file_path):
    events = []
    with open(file_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            events.append(row)
    return events

def main():
    parser = argparse.ArgumentParser(description='Shadow Edge Discovery v1.1')
    parser.add_argument('--pack_dir', required=True, help='Path to pack directory')
    parser.add_argument('--out', required=True, help='Output directory')
    parser.add_argument('--top_pct', type=float, default=0.2, help='Top tail percentage')
    parser.add_argument('--bottom_pct', type=float, default=0.2, help='Bottom tail percentage')
    parser.add_argument('--min_count', type=int, default=5, help='Minimum count for candidates')
    parser.add_argument('--min_share', type=float, default=0.25, help='Minimum share for candidates')
    parser.add_argument('--min_score', type=float, default=0.15, help='Minimum score for candidates')
    parser.add_argument('--final_events', default=FINAL_EVENTS_DEFAULT, help='Comma-separated final event types')
    parser.add_argument('--max_examples', type=int, default=5, help='Maximum examples per candidate')
    parser.add_argument('--apply', action='store_true', help='Apply shadow candidates to policy matrix')
    parser.add_argument('--policy_path', help='Path to policy matrix file (default: <out_dir>/policy_matrix_shadow.json)')
    parser.add_argument('--apply_actions', default='CUT_L1', help='Comma-separated actions to apply (default: CUT_L1)')
    parser.add_argument('--min_score_apply', type=float, help='Minimum score for apply (default: same as min_score)')
    parser.add_argument('--min_count_apply', type=int, help='Minimum count for apply (default: same as min_count)')
    parser.add_argument('--max_applies', type=int, default=10, help='Maximum applies (default: 10)')
    parser.add_argument('--dry_run', action='store_true', help='Dry run: print planned applies without writing')
    parser.add_argument('--emit_events', action='store_true', help='Emit events for applies (default: True when --apply)')
    parser.add_argument('--event_sink', default='pack_level', choices=['pack_level'], help='Event sink type (default: pack_level)')
    args = parser.parse_args()

    pack_dir = pathlib.Path(args.pack_dir)
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    FINAL_EVENTS = set(args.final_events.split(','))

    if args.min_score_apply is None:
        args.min_score_apply = args.min_score
    if args.min_count_apply is None:
        args.min_count_apply = args.min_count
    if args.policy_path is None:
        args.policy_path = str(out_dir / 'policy_matrix_shadow.json')
    if args.apply and args.emit_events is False:
        args.emit_events = True  # default True when apply

    # Find all events_unified.csv
    csv_files = list(pack_dir.rglob('events_unified.csv'))
    if not csv_files:
        print("No events_unified.csv found")
        return

    all_trades = {}
    valid_trades = []
    excluded = defaultdict(int)

    for csv_file in csv_files:
        run_id = csv_file.parent.name
        events = load_events(csv_file)
        # Add row index
        for i, row in enumerate(events):
            row['row_index'] = i
        trades = defaultdict(lambda: {'open': None, 'close': None})
        for event in events:
            event_type = event.get('event_type', '').strip()
            trade_id = get_trade_id(event)
            if not trade_id:
                excluded['missing_id'] += 1
                continue
            if event_type == 'OPEN_EXECUTED':
                trades[trade_id]['open'] = event
            elif event_type in FINAL_EVENTS and trades[trade_id]['close'] is None:
                trades[trade_id]['close'] = event

        for trade_id, evts in trades.items():
            all_trades[trade_id] = evts  # for total count
            if not evts['open']:
                excluded['missing_open_exec'] += 1
                continue
            if not evts['close']:
                excluded['missing_final_close'] += 1
                continue
            last_final = evts['close']
            r = get_r_multiple(evts['open'], last_final)
            if r is None:
                excluded['missing_r_multiple'] += 1
                continue
            symbol = evts['open'].get('symbol', '').strip()
            side = evts['open'].get('side', '').strip()
            regime = get_regime(evts['open'])
            exit_type = last_final.get('event_type')
            ts = parse_ts(last_final.get('ts_utc', ''))
            open_ts = parse_ts(evts['open'].get('ts_utc', ''))
            trade = {
                'trade_id': trade_id,
                'r': r,
                'symbol': symbol,
                'side': side,
                'regime': regime,
                'exit_type': exit_type,
                'run_id': run_id,
                'ts': ts,
                'open_ts': open_ts
            }
            valid_trades.append(trade)

    n_trades_total = len(all_trades)
    n_used = len(valid_trades)
    n_excluded = sum(excluded.values())

    if n_used == 0:
        print("No valid trades found")
        return

    # Sort by R descending
    sorted_trades = sorted(valid_trades, key=lambda x: x['r'], reverse=True)
    n = len(sorted_trades)
    top_tail_size = max(1, int(n * args.top_pct))
    bottom_tail_size = max(1, int(n * args.bottom_pct))
    top_tail = sorted_trades[:top_tail_size]
    bottom_tail = sorted_trades[-bottom_tail_size:]

    # Group
    groups = defaultdict(list)
    for trade in valid_trades:
        k = (trade['symbol'], trade['side'], trade['regime'])
        groups[k].append(trade)

    # Compute stats
    r_values = [t['r'] for t in valid_trades]
    mean_r = statistics.mean(r_values)
    median_r = statistics.median(r_values)
    quantiles = statistics.quantiles(r_values, n=10)
    p10, p50, p90 = quantiles[0], quantiles[4], quantiles[8]

    # Summary
    summary = {
        "pack_dir": str(pack_dir),
        "generated_at": datetime.now().isoformat(),
        "totals": {
            "n_trades_total": n_trades_total,
            "n_used": n_used,
            "n_excluded": n_excluded
        },
        "excluded_reasons_counts": dict(excluded),
        "distribution": {
            "mean_R": mean_r,
            "median_R": median_r,
            "p10": p10,
            "p50": p50,
            "p90": p90
        },
        "tail_sizes": {
            "top_tail_size": top_tail_size,
            "bottom_tail_size": bottom_tail_size
        }
    }

    with open(out_dir / 'shadow_summary.json', 'w') as f:
        json_module.dump(summary, f, indent=2)

    # Top groups
    top_groups_data = []
    for k, trades in groups.items():
        symbol, side, regime = k
        n_top = sum(1 for t in top_tail if (t['symbol'], t['side'], t['regime']) == k)
        if n_top == 0:
            continue
        top_share = n_top / top_tail_size
        avg_R_top = statistics.mean(t['r'] for t in top_tail if (t['symbol'], t['side'], t['regime']) == k)
        run_ids = sorted(set(t['run_id'] for t in trades))
        top_groups_data.append({
            'symbol': symbol,
            'side': side,
            'regime': regime,
            'n_top': n_top,
            'top_share': top_share,
            'avg_R_top': avg_R_top,
            'run_ids_included': ','.join(run_ids)
        })

    with open(out_dir / 'shadow_top_groups.csv', 'w', newline='') as f:
        if top_groups_data:
            writer = csv.DictWriter(f, fieldnames=top_groups_data[0].keys())
            writer.writeheader()
            writer.writerows(top_groups_data)

    # Bottom groups
    bottom_groups_data = []
    for k, trades in groups.items():
        symbol, side, regime = k
        n_bottom = sum(1 for t in bottom_tail if (t['symbol'], t['side'], t['regime']) == k)
        if n_bottom == 0:
            continue
        bottom_share = n_bottom / bottom_tail_size
        avg_R_bottom = statistics.mean(t['r'] for t in bottom_tail if (t['symbol'], t['side'], t['regime']) == k)
        run_ids = sorted(set(t['run_id'] for t in trades))
        bottom_groups_data.append({
            'symbol': symbol,
            'side': side,
            'regime': regime,
            'n_bottom': n_bottom,
            'bottom_share': bottom_share,
            'avg_R_bottom': avg_R_bottom,
            'run_ids_included': ','.join(run_ids)
        })

    with open(out_dir / 'shadow_bottom_groups.csv', 'w', newline='') as f:
        if bottom_groups_data:
            writer = csv.DictWriter(f, fieldnames=bottom_groups_data[0].keys())
            writer.writeheader()
            writer.writerows(bottom_groups_data)

    # Group table
    group_table_data = []
    for k, trades in groups.items():
        symbol, side, regime = k
        n_total = len(trades)
        n_top = sum(1 for t in top_tail if (t['symbol'], t['side'], t['regime']) == k)
        n_bottom = sum(1 for t in bottom_tail if (t['symbol'], t['side'], t['regime']) == k)
        avg_R_total = statistics.mean(t['r'] for t in trades)
        avg_R_top = statistics.mean(t['r'] for t in top_tail if (t['symbol'], t['side'], t['regime']) == k) if n_top > 0 else 0
        avg_R_bottom = statistics.mean(t['r'] for t in bottom_tail if (t['symbol'], t['side'], t['regime']) == k) if n_bottom > 0 else 0
        top_share = n_top / top_tail_size if top_tail_size > 0 else 0
        bottom_share = n_bottom / bottom_tail_size if bottom_tail_size > 0 else 0
        group_table_data.append({
            'symbol': symbol,
            'side': side,
            'regime': regime,
            'n_total': n_total,
            'n_top': n_top,
            'n_bottom': n_bottom,
            'avg_R_total': avg_R_total,
            'avg_R_top': avg_R_top,
            'avg_R_bottom': avg_R_bottom,
            'top_share': top_share,
            'bottom_share': bottom_share
        })

    with open(out_dir / 'shadow_group_table.csv', 'w', newline='') as f:
        if group_table_data:
            writer = csv.DictWriter(f, fieldnames=group_table_data[0].keys())
            writer.writeheader()
            writer.writerows(group_table_data)

    # Candidates
    candidates = []
    for k, trades in groups.items():
        symbol, side, regime = k
        n_top = sum(1 for t in top_tail if (t['symbol'], t['side'], t['regime']) == k)
        n_bottom = sum(1 for t in bottom_tail if (t['symbol'], t['side'], t['regime']) == k)
        top_share = n_top / top_tail_size if top_tail_size > 0 else 0
        bottom_share = n_bottom / bottom_tail_size if bottom_tail_size > 0 else 0
        avg_R_top = statistics.mean(t['r'] for t in top_tail if (t['symbol'], t['side'], t['regime']) == k) if n_top > 0 else 0
        avg_R_bottom = statistics.mean(t['r'] for t in bottom_tail if (t['symbol'], t['side'], t['regime']) == k) if n_bottom > 0 else 0
        run_ids_included = sorted(set(t['run_id'] for t in trades))
        n_total_group = len(trades)
        examples_bottom = [
            {
                'trade_id': t['trade_id'],
                'run_id': t['run_id'],
                'symbol': t['symbol'],
                'side': t['side'],
                'regime': t['regime'],
                'exit_type': t['exit_type'],
                'r': t['r'],
                'ts': t['ts']
            } for t in bottom_tail if (t['symbol'], t['side'], t['regime']) == k
        ][:args.max_examples]
        examples_top = [
            {
                'trade_id': t['trade_id'],
                'run_id': t['run_id'],
                'symbol': t['symbol'],
                'side': t['side'],
                'regime': t['regime'],
                'exit_type': t['exit_type'],
                'r': t['r'],
                'ts': t['ts']
            } for t in top_tail if (t['symbol'], t['side'], t['regime']) == k
        ][:args.max_examples]

        # CUT_L1
        if n_bottom >= args.min_count and bottom_share >= args.min_share and (bottom_share - top_share) >= args.min_score:
            candidates.append({
                "action": "CUT_L1",
                "symbol": symbol,
                "side": side,
                "regime": regime,
                "n_top": n_top,
                "n_bottom": n_bottom,
                "top_share": top_share,
                "bottom_share": bottom_share,
                "avg_R_top": avg_R_top,
                "avg_R_bottom": avg_R_bottom,
                "score": bottom_share - top_share,
                "reason": "Bottom tail concentration",
                "run_ids_included": run_ids_included,
                "n_total_group": n_total_group,
                "examples_bottom": examples_bottom,
                "examples_top": examples_top
            })

        # KEEP
        if n_top >= args.min_count and top_share >= args.min_share and (top_share - bottom_share) >= args.min_score:
            candidates.append({
                "action": "KEEP",
                "symbol": symbol,
                "side": side,
                "regime": regime,
                "n_top": n_top,
                "n_bottom": n_bottom,
                "top_share": top_share,
                "bottom_share": bottom_share,
                "avg_R_top": avg_R_top,
                "avg_R_bottom": avg_R_bottom,
                "score": top_share - bottom_share,
                "reason": "Top tail concentration",
                "run_ids_included": run_ids_included,
                "n_total_group": n_total_group,
                "examples_bottom": examples_bottom,
                "examples_top": examples_top
            })

    policy_candidates = {
        "pack_dir": str(pack_dir),
        "generated_at": datetime.now().isoformat(),
        "params": {
            "top_pct": args.top_pct,
            "bottom_pct": args.bottom_pct,
            "min_count": args.min_count,
            "min_share": args.min_share,
            "min_score": args.min_score,
            "final_events": args.final_events,
            "max_examples": args.max_examples
        },
        "candidates": candidates
    }

    with open(out_dir / 'policy_candidates.json', 'w') as f:
        json_module.dump(policy_candidates, f, indent=2)

    # Apply logic
    if args.apply:
        candidates_file = out_dir / 'policy_candidates.json'
        if not candidates_file.exists():
            print("Candidates file not found, skipping apply")
            return

        with open(candidates_file, 'r') as f:
            candidates_data = json_module.load(f)

        candidates = candidates_data.get('candidates', [])
        apply_actions = set(args.apply_actions.split(','))
        pack_id = pack_dir.name

        # Filter and sort
        filtered = [
            c for c in candidates
            if c['action'] in apply_actions and
            c['score'] >= args.min_score_apply and
            (c.get('n_bottom', 0) if c['action'] == 'CUT_L1' else c.get('n_top', 0)) >= args.min_count_apply
        ]
        filtered.sort(key=lambda x: x['score'], reverse=True)
        to_apply = filtered[:args.max_applies]

        if args.dry_run:
            print(f"Dry run: {len(to_apply)} candidates to apply")
            for c in to_apply:
                print(f"  {c['action']} {c['symbol']} {c['side']} {c['regime']} score={c['score']}")
            return

        # Load policy
        policy_data = load(args.policy_path)
        applied_count = 0
        events = []

        for c in to_apply:
            symbol = c['symbol']
            side = c['side']
            regime = c['regime']
            action = c['action']
            score = c['score']
            thresholds = f"{args.min_score_apply},{args.min_count_apply}"
            action_id = hashlib.sha1(f"SHADOW_APPLY|{pack_id}|{symbol}|{side}|{regime}|{action}|{round(score,4)}|{thresholds}".encode()).hexdigest()

            reason = c['reason']
            source = "SHADOW_DISCOVERY"

            if action == 'CUT_L1':
                changed, policy_data = apply_cut_l1(policy_data, symbol, side, regime, reason, source, action_id)
            elif action == 'KEEP':
                changed, policy_data = apply_allow(policy_data, symbol, side, regime, reason, source, action_id)
            else:
                continue

            if changed:
                applied_count += 1

            if args.emit_events:
                event = {
                    'ts_utc': candidates_data['generated_at'],
                    'run_id': 'SHADOW_APPLY',
                    'symbol': symbol,
                    'decision_id': action_id,
                    'action_id': action_id,
                    'event_type': 'POLICY_SHADOW_CANDIDATE_APPLIED',
                    'side': side,
                    'price': '',
                    'qty': '',
                    'r_multiple': str(score),
                    'equity': '',
                    'confidence_final': '',
                    'market_state': regime,
                    'fsm_state': '',
                    'reason': reason,
                    'source': source,
                    'payload': json_module.dumps({
                        'action_id': action_id,
                        'symbol': symbol,
                        'side': side,
                        'regime': regime,
                        'action': action,
                        'score': score,
                        'n_top': c.get('n_top', 0),
                        'n_bottom': c.get('n_bottom', 0),
                        'top_share': c.get('top_share', 0),
                        'bottom_share': c.get('bottom_share', 0),
                        'pack_id': pack_id,
                        'generated_at': candidates_data['generated_at']
                    })
                }
                events.append(event)

        # Save policy if changed
        if applied_count > 0:
            save(args.policy_path, policy_data)
            print(f"Applied {applied_count} changes to {args.policy_path}")

        # Write events
        if events:
            events_file = out_dir / 'events_unified_shadow.csv'
            with open(events_file, 'w', newline='') as f:
                if events:
                    writer = csv.DictWriter(f, fieldnames=events[0].keys())
                    writer.writeheader()
                    writer.writerows(events)
            print(f"Emitted {len(events)} events to {events_file}")

        print(f"Apply complete: {applied_count} applied, {len(to_apply) - applied_count} skipped (idempotent)")

if __name__ == "__main__":
    main()
