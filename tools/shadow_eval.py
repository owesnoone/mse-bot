import argparse
import csv
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
import yaml

def load_yaml(path):
    with open(path, 'r') as f:
        return yaml.safe_load(f)

def save_yaml(data, path):
    with open(path, 'w') as f:
        yaml.dump(data, f, default_flow_style=False)

def run_replay_pack(config_path, windows_path, out_root, pack_id, policy_path=None):
    cmd = [
        sys.executable, '-m', 'tools.replay_pack',
        '--config', str(config_path),
        '--windows', str(windows_path),
        '--out', str(out_root),
        '--pack_id', pack_id
    ]
    if policy_path:
        # Assume replay_pack supports --policy_path override
        cmd.extend(['--policy_path', str(policy_path)])
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Error running replay_pack for {pack_id}: {result.stderr}")
        sys.exit(1)
    return result.stdout

def extract_metrics(pack_dir):
    pack_table_path = pack_dir / 'pack_table.csv'
    if not pack_table_path.exists():
        return None

    metrics = {
        'close_exec_total': 0,
        'verdict_causes': {},
        'top_blocked_by': {},
        'runs': []
    }

    with open(pack_table_path, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            run_id = row.get('run_id', '')
            symbol = row.get('symbol', '')
            close_exec = int(row.get('close_executed_count', 0))
            verdict_cause = row.get('verdict_cause', '')
            top_blocked = row.get('top_blocked_by', '')

            metrics['close_exec_total'] += close_exec
            if verdict_cause:
                metrics['verdict_causes'][verdict_cause] = metrics['verdict_causes'].get(verdict_cause, 0) + 1
            if top_blocked:
                metrics['top_blocked_by'][top_blocked] = metrics['top_blocked_by'].get(top_blocked, 0) + 1

            # Try to get per-run metrics
            run_meta_path = pack_dir / run_id / 'run_meta.json'
            if run_meta_path.exists():
                with open(run_meta_path, 'r') as rf:
                    run_meta = json.load(rf)
                expectancy = run_meta.get('expectancy', None)
                avg_win_r = run_meta.get('avg_win_r', None)
                avg_loss_r = run_meta.get('avg_loss_r', None)
                max_dd_r = run_meta.get('max_drawdown_r', None)
            else:
                expectancy = avg_win_r = avg_loss_r = max_dd_r = None

            metrics['runs'].append({
                'run_id': run_id,
                'symbol': symbol,
                'close_exec': close_exec,
                'expectancy': expectancy,
                'avg_win_r': avg_win_r,
                'avg_loss_r': avg_loss_r,
                'max_dd_r': max_dd_r,
                'verdict_cause': verdict_cause,
                'top_blocked_by': top_blocked
            })

    # Aggregate expectancy if available
    expectancies = [r['expectancy'] for r in metrics['runs'] if r['expectancy'] is not None]
    if expectancies:
        metrics['expectancy'] = sum(expectancies) / len(expectancies)
    else:
        # Fallback to edge_decay_report.json
        report_path = pack_dir / 'edge_decay_report.json'
        if report_path.exists():
            with open(report_path, 'r') as f:
                report = json.load(f)
            metrics['expectancy'] = report.get('E100', None)
        else:
            # Fallback to outcomes.csv if exists
            outcomes_path = pack_dir / 'outcomes.csv'
            if outcomes_path.exists():
                rs = []
                with open(outcomes_path, 'r') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        r = float(row.get('r_multiple', 0))
                        rs.append(r)
                if rs:
                    metrics['expectancy'] = sum(rs) / len(rs)

    # Compute avg_win_r, avg_loss_r, win_loss_ratio
    all_rs = []
    for run_dir in pack_dir.glob('*/'):
        if run_dir.is_dir():
            outcomes_path = run_dir / 'outcomes.csv'
            if outcomes_path.exists():
                with open(outcomes_path, 'r') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        r = float(row.get('r_multiple', 0))
                        all_rs.append(r)

    if all_rs:
        wins = [r for r in all_rs if r > 0]
        losses = [r for r in all_rs if r < 0]
        metrics['avg_win_r'] = sum(wins) / len(wins) if wins else 0
        metrics['avg_loss_r'] = sum(losses) / len(losses) if losses else 0
        metrics['win_loss_ratio'] = abs(metrics['avg_win_r'] / metrics['avg_loss_r']) if metrics['avg_loss_r'] != 0 else float('inf')
        metrics['max_dd_r'] = min(all_rs) if all_rs else None  # Simple fallback

    return metrics

def compute_verdict(baseline_metrics, shadow_metrics, args):
    if not baseline_metrics or not shadow_metrics:
        return 'INCONCLUSIVE', 'Missing metrics'

    baseline_exec = baseline_metrics.get('close_exec_total', 0)
    shadow_exec = shadow_metrics.get('close_exec_total', 0)
    baseline_e = baseline_metrics.get('expectancy', 0)
    shadow_e = shadow_metrics.get('expectancy', 0)

    if baseline_exec < args.min_trades or shadow_exec < args.min_trades:
        return 'INCONCLUSIVE', f'Insufficient trades: baseline={baseline_exec}, shadow={shadow_exec} < {args.min_trades}'

    exec_drop_pct = (baseline_exec - shadow_exec) / baseline_exec if baseline_exec > 0 else 0
    if exec_drop_pct > args.max_exec_drop_pct:
        return 'REVERT', f'Execution drop {exec_drop_pct:.2%} > {args.max_exec_drop_pct:.2%}'

    e_delta = shadow_e - baseline_e
    if e_delta >= args.delta_E:
        return 'KEEP', f'Expectancy improved by {e_delta:.3f} >= {args.delta_E}'
    elif e_delta <= -args.delta_E:
        return 'REVERT', f'Expectancy worsened by {e_delta:.3f} <= -{args.delta_E}'

    return 'INCONCLUSIVE', f'Expectancy delta {e_delta:.3f} not significant'

def main():
    parser = argparse.ArgumentParser(description='Shadow Policy Evaluation A/B Test')
    parser.add_argument('--config', required=True, help='Config YAML path')
    parser.add_argument('--windows', required=True, help='Windows YAML path')
    parser.add_argument('--out', required=True, help='Output root directory')
    parser.add_argument('--baseline_pack_id', required=True, help='Baseline pack ID')
    parser.add_argument('--shadow_pack_id', required=True, help='Shadow pack ID')
    parser.add_argument('--shadow_policy_path', required=True, help='Shadow policy JSON path')
    parser.add_argument('--delta_E', type=float, default=0.05, help='Minimum expectancy improvement for KEEP')
    parser.add_argument('--min_trades', type=int, default=80, help='Minimum total trades for evaluation')
    parser.add_argument('--max_exec_drop_pct', type=float, default=0.30, help='Maximum execution drop percentage')
    parser.add_argument('--skip_run', action='store_true', help='Skip running replay_pack, analyze existing packs')
    args = parser.parse_args()

    out_root = pathlib.Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    eval_dir = out_root / f'shadow_eval_{timestamp}'
    eval_dir.mkdir(parents=True, exist_ok=True)

    config_path = pathlib.Path(args.config)
    windows_path = pathlib.Path(args.windows)
    shadow_policy_path = pathlib.Path(args.shadow_policy_path)

    if not args.skip_run:
        # Run baseline
        print(f"Running baseline pack: {args.baseline_pack_id}")
        run_replay_pack(config_path, windows_path, out_root, args.baseline_pack_id)

        # Run shadow: create temp config with policy override
        config_data = load_yaml(config_path)
        config_data['policy_path'] = str(shadow_policy_path)
        with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as tmp:
            save_yaml(config_data, tmp.name)
            temp_config_path = pathlib.Path(tmp.name)

        print(f"Running shadow pack: {args.shadow_pack_id}")
        run_replay_pack(temp_config_path, windows_path, out_root, args.shadow_pack_id)

        temp_config_path.unlink()

    # Analyze packs
    baseline_pack_dir = out_root / f'pack_{args.baseline_pack_id}'
    shadow_pack_dir = out_root / f'pack_{args.shadow_pack_id}'

    baseline_metrics = extract_metrics(baseline_pack_dir)
    shadow_metrics = extract_metrics(shadow_pack_dir)

    verdict, reason = compute_verdict(baseline_metrics, shadow_metrics, args)

    # Write summary
    summary = {
        'inputs': {
            'config': str(config_path),
            'windows': str(windows_path),
            'baseline_pack_id': args.baseline_pack_id,
            'shadow_pack_id': args.shadow_pack_id,
            'shadow_policy_path': str(shadow_policy_path),
            'delta_E': args.delta_E,
            'min_trades': args.min_trades,
            'max_exec_drop_pct': args.max_exec_drop_pct
        },
        'baseline_metrics': baseline_metrics,
        'shadow_metrics': shadow_metrics,
        'verdict': verdict,
        'reason': reason
    }

    with open(eval_dir / 'shadow_eval_summary.json', 'w') as f:
        json.dump(summary, f, indent=2)

    # Write table
    with open(eval_dir / 'shadow_eval_table.csv', 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['run_id', 'symbol', 'baseline_close_exec', 'shadow_close_exec', 'baseline_expectancy', 'shadow_expectancy', 'baseline_avg_win_r', 'shadow_avg_win_r', 'baseline_avg_loss_r', 'shadow_avg_loss_r', 'baseline_top_blocked_by', 'shadow_top_blocked_by'])

        baseline_runs = {r['run_id']: r for r in baseline_metrics.get('runs', [])}
        shadow_runs = {r['run_id']: r for r in shadow_metrics.get('runs', [])}

        all_run_ids = set(baseline_runs.keys()) | set(shadow_runs.keys())
        for run_id in sorted(all_run_ids):
            b = baseline_runs.get(run_id, {})
            s = shadow_runs.get(run_id, {})
            writer.writerow([
                run_id,
                b.get('symbol', s.get('symbol', '')),
                b.get('close_exec', 0),
                s.get('close_exec', 0),
                b.get('expectancy', ''),
                s.get('expectancy', ''),
                b.get('avg_win_r', ''),
                s.get('avg_win_r', ''),
                b.get('avg_loss_r', ''),
                s.get('avg_loss_r', ''),
                b.get('top_blocked_by', ''),
                s.get('top_blocked_by', '')
            ])

    events = [{
        'ts_utc': datetime.now().isoformat(),
        'run_id': 'SHADOW_EVAL',
        'symbol': '',
        'decision_id': '',
        'action_id': '',
        'event_type': 'SHADOW_EVAL_COMPLETED',
        'side': '',
        'price': '',
        'qty': '',
        'r_multiple': '',
        'equity': '',
        'confidence_final': '',
        'market_state': '',
        'fsm_state': '',
        'reason': reason,
        'source': 'SHADOW_EVAL',
        'payload': json.dumps({
            'verdict': verdict,
            'baseline_expectancy': baseline_metrics.get('expectancy'),
            'shadow_expectancy': shadow_metrics.get('expectancy'),
            'baseline_close_exec': baseline_metrics.get('close_exec_total'),
            'shadow_close_exec': shadow_metrics.get('close_exec_total')
        })
    }]

    with open(eval_dir / 'events_unified_shadow_eval.csv', 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=events[0].keys())
        writer.writeheader()
        writer.writerows(events)

    print("Shadow evaluation complete. Verdict: {} - {}".format(verdict, reason))
    print("Outputs in: {}".format(eval_dir))

if __name__ == "__main__":
    main()</content>
<parameter name="filePath">c:\mse_tg_bot\tools\shadow_eval.py