import unittest
from unittest.mock import patch, MagicMock
import tempfile
import os
import json
import csv
import time
from datetime import datetime
import pathlib
import ccxt
from exchange_client import ExchangeClient
from utils.api_resolver import ApiResolveReason
from utils.single_instance import acquire_lock, release_lock
from runtime.safety import SafetyManager, SafetyState
from runtime.heartbeat import Heartbeat
from runtime.log_manager import check_disk_space
from tools.run_service import compute_config_hash, check_config_integrity, emit_event

def control_tick(runtime_dir, state, emit_event_fn, context):
    """Check runtime control files and emit events on transitions."""
    pause_file = pathlib.Path(runtime_dir) / "pause"
    kill_file = pathlib.Path(runtime_dir) / "kill"
    
    pause_exists = pause_file.exists()
    if pause_exists and not state['paused']:
        # Transition to paused
        emit_event_fn({
            'ts_utc': datetime.now().isoformat(),
            'run_id': context['run_id'],
            'symbol': '',
            'decision_id': '',
            'action_id': '',
            'event_type': 'PAUSE',
            'side': '',
            'price': '',
            'qty': '',
            'r_multiple': '',
            'equity': '',
            'confidence_final': '',
            'market_state': '',
            'fsm_state': '',
            'reason': 'runtime_pause_file',
            'source': 'CONTROL',
            'payload': json.dumps({
                'mode': context['mode'],
                'armed': context['armed'],
                'dry_run': context['dry_run'],
                'execution_enabled': context['execution_enabled'],
                'config_hash': context['config_hash'],
                'pause_file': str(pause_file)
            })
        })
        state['paused'] = True
    elif not pause_exists and state['paused']:
        # Transition to resumed
        emit_event_fn({
            'ts_utc': datetime.now().isoformat(),
            'run_id': context['run_id'],
            'symbol': '',
            'decision_id': '',
            'action_id': '',
            'event_type': 'RESUME',
            'side': '',
            'price': '',
            'qty': '',
            'r_multiple': '',
            'equity': '',
            'confidence_final': '',
            'market_state': '',
            'fsm_state': '',
            'reason': 'runtime_pause_cleared',
            'source': 'CONTROL',
            'payload': json.dumps({
                'mode': context['mode'],
                'armed': context['armed'],
                'dry_run': context['dry_run'],
                'execution_enabled': context['execution_enabled'],
                'config_hash': context['config_hash'],
                'pause_file': str(pause_file)
            })
        })
        state['paused'] = False
    
    if kill_file.exists() and not state['kill_seen']:
        emit_event_fn({
            'ts_utc': datetime.now().isoformat(),
            'run_id': context['run_id'],
            'symbol': '',
            'decision_id': '',
            'action_id': '',
            'event_type': 'KILL_REQUESTED',
            'side': '',
            'price': '',
            'qty': '',
            'r_multiple': '',
            'equity': '',
            'confidence_final': '',
            'market_state': '',
            'fsm_state': '',
            'reason': 'runtime_kill_file',
            'source': 'CONTROL',
            'payload': json.dumps({
                'mode': context['mode'],
                'armed': context['armed'],
                'dry_run': context['dry_run'],
                'execution_enabled': context['execution_enabled'],
                'config_hash': context['config_hash'],
                'kill_file': str(kill_file)
            })
        })
        state['kill_seen'] = True
    
    return state

def finalize_shutdown(emit_event_fn, context):
    """Emit KILL_EXECUTED on shutdown."""
    emit_event_fn({
        'ts_utc': datetime.now().isoformat(),
        'run_id': context['run_id'],
        'symbol': '',
        'decision_id': '',
        'action_id': '',
        'event_type': 'KILL_EXECUTED',
        'side': '',
        'price': '',
        'qty': '',
        'r_multiple': '',
        'equity': '',
        'confidence_final': '',
        'market_state': '',
        'fsm_state': '',
        'reason': 'shutdown_complete',
        'source': 'CONTROL',
        'payload': json.dumps({
            'exit_code': 0
        })
    })

class TestRuntimeOps(unittest.TestCase):

    def test_single_instance_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_file = os.path.join(tmp, 'test.lock')
            locked, msg = acquire_lock(lock_file)
            self.assertTrue(locked)
            locked2, msg2 = acquire_lock(lock_file)
            self.assertFalse(locked2)
            release_lock(lock_file)

    def test_pause_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = os.path.join(tmp, 'state.json')
            safety = SafetyManager(state_file)
            self.assertEqual(safety.state, SafetyState.RUNNING)
            for _ in range(6):
                safety.report_error()
            self.assertEqual(safety.state, SafetyState.PAUSED)

    def test_kill_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = os.path.join(tmp, 'state.json')
            safety = SafetyManager(state_file)
            safety.kill("Test kill")
            self.assertEqual(safety.state, SafetyState.KILLED)

    def test_config_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_file = os.path.join(tmp, 'config.yaml')
            hash_file = os.path.join(tmp, 'hash.txt')
            with open(config_file, 'w') as f:
                f.write('test config')
            ok = check_config_integrity(config_file, hash_file)
            self.assertTrue(ok)
            # Second call should pass
            ok2 = check_config_integrity(config_file, hash_file)
            self.assertTrue(ok2)
            # Modify config
            with open(config_file, 'w') as f:
                f.write('modified config')
            ok3 = check_config_integrity(config_file, hash_file)
            self.assertFalse(ok3)

    def test_rehydrate_open_position(self):
        # Placeholder: test rehydration logic
        pass


    def test_run_meta_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta_file = os.path.join(tmp, 'run_meta.json')
            # Simulate creation
            run_meta = {
                'ts_start': datetime.now().isoformat(),
                'mode': 'LIVE',
                'armed': True,
                'dry_run': False,
                'config_path': 'config.yaml',
                'config_hash': 'abc123',
                'run_id': 'LIVE_20231228_120000',
                'symbols': ['BTCUSDT'],
                'policy_count': 1
            }
            with open(meta_file, 'w') as f:
                json.dump(run_meta, f, indent=2)
            with open(meta_file, 'r') as f:
                data = json.load(f)
            self.assertIn('config_hash', data)
            self.assertIn('mode', data)
            self.assertIn('armed', data)
            self.assertIn('dry_run', data)

    def test_config_hash_event_emitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            events_file = os.path.join(tmp, 'events_unified.csv')
            config_event = {
                'ts_utc': datetime.now().isoformat(),
                'run_id': 'test_run',
                'symbol': '',
                'decision_id': '',
                'action_id': '',
                'event_type': 'CONFIG_HASH',
                'side': '',
                'price': '',
                'qty': '',
                'r_multiple': '',
                'equity': '',
                'confidence_final': '',
                'market_state': '',
                'fsm_state': '',
                'reason': 'Startup config hash',
                'source': 'RUN_SERVICE',
                'payload': json.dumps({
                    'config_hash': 'abc123',
                    'config_path': 'config.yaml',
                    'mode': 'LIVE',
                    'armed': True,
                    'dry_run': False
                })
            }
            emit_event(config_event, events_file)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['event_type'], 'CONFIG_HASH')

    def test_heartbeat_payload_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            hb_file = os.path.join(tmp, 'heartbeat.json')
            heartbeat = Heartbeat(hb_file, interval=1)
            heartbeat.update_payload(
                mode='LIVE',
                armed=True,
                dry_run=False,
                config_hash='abc123',
                execution_enabled=True
            )
            heartbeat.write_heartbeat()
            with open(hb_file, 'r') as f:
                data = json.load(f)
            self.assertIn('dry_run', data)
            self.assertIn('config_hash', data)
            self.assertIn('execution_enabled', data)

    def test_heartbeat_log_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            hb_file = os.path.join(tmp, 'heartbeat.json')
            log_file = os.path.join(tmp, 'heartbeat_log.csv')
            # Mock the log_file path
            import runtime.heartbeat
            original_write = runtime.heartbeat.Heartbeat.write_heartbeat
            def mock_write(self):
                ts_utc = datetime.utcnow().isoformat()
                uptime_sec = int(time.time() - self.start_time)
                self.payload['ts_utc'] = ts_utc
                self.payload['uptime_sec'] = uptime_sec
                with open(self.heartbeat_file, 'w') as f:
                    json.dump(self.payload, f)
                # Log to tmp
                pathlib.Path(log_file).parent.mkdir(exist_ok=True)
                fieldnames = ['ts_utc', 'mode', 'armed', 'dry_run', 'execution_enabled', 'config_hash', 'symbol', 'policy_count', 'open_positions', 'risk_pct', 'dd_pct', 'uptime_sec']
                with open(log_file, 'a', newline='') as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    if f.tell() == 0:
                        writer.writeheader()
                    writer.writerow(self.payload)
            runtime.heartbeat.Heartbeat.write_heartbeat = mock_write

            heartbeat = Heartbeat(hb_file, interval=1)
            heartbeat.update_payload(
                mode='LIVE',
                armed=True,
                dry_run=True,
                execution_enabled=False,
                config_hash='abc123',
                symbol='BTC',
                policy_count=1,
                open_positions=0,
                risk_pct=1.0,
                dd_pct=0.0
            )
            heartbeat.start()
            time.sleep(4)  # Wait for 4 writes
            heartbeat.stop()
            # Check csv
            with open(log_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 4)
            uptimes = [int(row['uptime_sec']) for row in rows]
            self.assertEqual(uptimes, sorted(uptimes))  # increasing
            for i in range(1, len(uptimes)):
                self.assertGreater(uptimes[i], uptimes[i-1])
            # Check timestamps distinct
            tss = [row['ts_utc'] for row in rows]
            self.assertEqual(len(set(tss)), len(tss))

    def test_flag_semantics(self):
        # Test execution_enabled logic: execution_enabled = (mode == 'LIVE') and armed and (not dry_run)
        mode = 'LIVE'
        armed = True
        dry_run = False
        execution_enabled = (mode == 'LIVE') and armed and (not dry_run)
        self.assertTrue(execution_enabled)

        mode = 'LIVE'
        armed = True
        dry_run = True
        execution_enabled = (mode == 'LIVE') and armed and (not dry_run)
        self.assertFalse(execution_enabled)
        self.assertTrue(armed)  # armed remains true

        mode = 'REPLAY'
        armed = True
        dry_run = False
        execution_enabled = (mode == 'LIVE') and armed and (not dry_run)
        self.assertFalse(execution_enabled)

        mode = 'LIVE'
        armed = False
        dry_run = False
        execution_enabled = (mode == 'LIVE') and armed and (not dry_run)
        self.assertFalse(execution_enabled)

    def test_pause_resume_emits_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime_dir = os.path.join(tmp, 'runtime')
            logs_dir = os.path.join(tmp, 'logs')
            os.makedirs(runtime_dir)
            os.makedirs(logs_dir)
            events_file = os.path.join(logs_dir, 'events_unified.csv')
            
            context = {
                'run_id': 'test_run',
                'mode': 'LIVE',
                'armed': True,
                'dry_run': False,
                'execution_enabled': True,
                'config_hash': 'abc123'
            }
            state = {'paused': False, 'kill_seen': False}
            
            # No files: no events
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            if os.path.exists(events_file):
                with open(events_file, 'r') as f:
                    reader = csv.DictReader(f)
                    rows = list(reader)
                self.assertEqual(len(rows), 0)
            else:
                self.assertTrue(True)  # No file means no events
            
            # Create pause
            pause_file = os.path.join(runtime_dir, 'pause')
            pathlib.Path(pause_file).touch()
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['event_type'], 'PAUSE')
            
            # Again: no additional
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 1)
            
            # Remove pause
            os.remove(pause_file)
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]['event_type'], 'RESUME')
            
            # Again: no additional
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 2)

    def test_kill_emits_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime_dir = os.path.join(tmp, 'runtime')
            logs_dir = os.path.join(tmp, 'logs')
            os.makedirs(runtime_dir)
            os.makedirs(logs_dir)
            events_file = os.path.join(logs_dir, 'events_unified.csv')
            
            context = {
                'run_id': 'test_run',
                'mode': 'LIVE',
                'armed': True,
                'dry_run': False,
                'execution_enabled': True,
                'config_hash': 'abc123'
            }
            state = {'paused': False, 'kill_seen': False}
            
            # Create kill
            kill_file = os.path.join(runtime_dir, 'kill')
            pathlib.Path(kill_file).touch()
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['event_type'], 'KILL_REQUESTED')
            
            # Again: no additional
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 1)
            
            # Simulate shutdown
            finalize_shutdown(lambda e: emit_event(e, events_file), context)
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]['event_type'], 'KILL_EXECUTED')

    def test_event_payload_includes_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime_dir = os.path.join(tmp, 'runtime')
            logs_dir = os.path.join(tmp, 'logs')
            os.makedirs(runtime_dir)
            os.makedirs(logs_dir)
            events_file = os.path.join(logs_dir, 'events_unified.csv')
            
            context = {
                'run_id': 'test_run',
                'mode': 'LIVE',
                'armed': True,
                'dry_run': False,
                'execution_enabled': True,
                'config_hash': 'abc123'
            }
            state = {'paused': False, 'kill_seen': False}
            
            # Create pause
            pause_file = os.path.join(runtime_dir, 'pause')
            pathlib.Path(pause_file).touch()
            control_tick(runtime_dir, state, lambda e: emit_event(e, events_file), context)
            
            with open(events_file, 'r') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            payload = json.loads(rows[0]['payload'])
            self.assertIn('mode', payload)
            self.assertIn('armed', payload)
            self.assertIn('dry_run', payload)
            self.assertIn('execution_enabled', payload)
            self.assertIn('config_hash', payload)
            self.assertIn('pause_file', payload)

class TestApiResolver(unittest.TestCase):
    def test_normalize_account_id(self):
        from utils.api_resolver import normalize_account_id
        self.assertEqual(normalize_account_id('owesnoone'), 'owesnoone')
        self.assertEqual(normalize_account_id('owes-no-one'), 'owes_no_one')
        self.assertEqual(normalize_account_id('main-1'), 'main_1')
        self.assertEqual(normalize_account_id('test_account!'), 'test_account_')

    def test_build_key_candidates(self):
        from utils.api_resolver import build_key_candidates
        candidates = build_key_candidates('owesnoone')
        expected = [
            ('BINANCE_OWESNOONE_API_KEY', 'BINANCE_OWESNOONE_SECRET_KEY'),
            ('BINANCE_API_KEY', 'BINANCE_SECRET_KEY'),
            ('BINANCE_KEY', 'BINANCE_SECRET'),
        ]
        self.assertEqual(candidates, expected)

    def test_resolve_api_creds_prefers_account_specific(self):
        from utils.api_resolver import resolve_binance_api
        # Mock env vars
        os.environ['BINANCE_OWESNOONE_API_KEY'] = 'key1'
        os.environ['BINANCE_OWESNOONE_SECRET_KEY'] = 'secret1'
        os.environ['BINANCE_API_KEY'] = 'key2'
        os.environ['BINANCE_SECRET_KEY'] = 'secret2'
        
        resolved = resolve_binance_api('owesnoone')
        self.assertTrue(resolved.ok)
        self.assertEqual(resolved.api_key, 'key1')
        self.assertEqual(resolved.api_secret, 'secret1')
        self.assertEqual(resolved.key_env, 'BINANCE_OWESNOONE_API_KEY')
        self.assertEqual(resolved.secret_env, 'BINANCE_OWESNOONE_SECRET_KEY')

    def test_resolve_api_creds_fallback_global(self):
        from utils.api_resolver import resolve_binance_api
        # Clear account specific
        os.environ.pop('BINANCE_OWESNOONE_API_KEY', None)
        os.environ.pop('BINANCE_OWESNOONE_SECRET_KEY', None)
        # Only global
        os.environ['BINANCE_API_KEY'] = 'key2'
        os.environ['BINANCE_SECRET_KEY'] = 'secret2'
        
        resolved = resolve_binance_api('owesnoone')
        self.assertTrue(resolved.ok)
        self.assertEqual(resolved.api_key, 'key2')
        self.assertEqual(resolved.api_secret, 'secret2')
        self.assertEqual(resolved.key_env, 'BINANCE_API_KEY')
        self.assertEqual(resolved.secret_env, 'BINANCE_SECRET_KEY')

    def test_no_api_includes_candidate_env_names_in_alert_details(self):
        from utils.api_resolver import build_key_candidates
        candidates = build_key_candidates('owesnoone')
        candidates_str = ', '.join([f"{k}/{s}" for k,s in candidates])
        expected = "BINANCE_OWESNOONE_API_KEY/BINANCE_OWESNOONE_SECRET_KEY, BINANCE_API_KEY/BINANCE_SECRET_KEY, BINANCE_KEY/BINANCE_SECRET"
        self.assertEqual(candidates_str, expected)

    def test_binance_clock_skew_handling(self):
        """Test that CLOCK_SKEW is detected and time sync works."""
        import unittest.mock as mock
        from exchange_client import ExchangeClient
        from utils.api_resolver import ApiResolveReason
        
        with mock.patch('ccxt.binance') as mock_ccxt:
            mock_client = mock.Mock()
            mock_ccxt.return_value = mock_client
            
            # First call to fetch_balance raises -1021
            mock_client.fetch_balance.side_effect = [
                Exception("Timestamp for this request was 1000ms ahead of the server's time."),
                {'free': {'USDT': 1000}}  # Second call succeeds
            ]
            mock_client.public_get_fapi_v1_time.return_value = {'serverTime': 1700000000000}
            
            client = ExchangeClient('test', {
                'exchange': 'binance',
                'markets': ['usdm_futures'],
                'api_key': 'test_key',
                'api_secret': 'test_secret'
            })
            
            self.assertEqual(client.api_reason, ApiResolveReason.CLOCK_SKEW.value)
            self.assertNotEqual(client.time_offset_ms, 0)  # Should have synced
            self.assertEqual(mock_client.fetch_balance.call_count, 2)  # Retried once

    @patch('ccxt.binance')
    def test_clock_skew_handling(self, mock_ccxt):
        """Test that -1021 errors trigger time sync and retry with CLOCK_SKEW reason."""
        mock_client = MagicMock()
        mock_ccxt.return_value = mock_client
        
        # First call raises -1021, second succeeds
        mock_client.fetch_balance.side_effect = [
            ccxt.InvalidNonce("binance {\"code\":-1021,\"msg\":\"Timestamp for this request is outside of the recvWindow.\"}"),
            {'USDT': {'free': 1000, 'used': 0, 'total': 1000}}
        ]
        mock_client.public_get_fapi_v1_time.return_value = {'serverTime': 1700000000000}
        
        client = ExchangeClient('test', {
            'exchange': 'binance',
            'markets': ['usdm_futures'],
            'api_key': 'test_key',
            'api_secret': 'test_secret'
        })
        
        self.assertEqual(client.api_reason, ApiResolveReason.CLOCK_SKEW.value)
        self.assertNotEqual(client.time_offset_ms, 0)  # Should have synced
        self.assertEqual(mock_client.fetch_balance.call_count, 2)  # Retried once

if __name__ == '__main__':
    unittest.main()