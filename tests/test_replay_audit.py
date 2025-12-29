import json
import tempfile
import pathlib
import pytest
from core.replay_audit import ReplayAudit


def create_mock_run_dir():
    """Create a mock run directory with test data."""
    run_dir = pathlib.Path(tempfile.mkdtemp())

    # Mock run_meta.json
    meta = {
        "run_id": "test_run_001",
        "symbol": "BTCUSDT",
        "close_executed_count": 25
    }
    (run_dir / 'run_meta.json').write_text(json.dumps(meta))

    # Mock equity_curve.csv
    equity_data = "ts_utc,equity\n2023-01-01T00:00:00Z,1000.0\n2023-02-01T00:00:00Z,1200.0\n"
    (run_dir / 'equity_curve.csv').write_text(equity_data)

    # Mock outcome_log.csv with executed trades
    outcome_data = """ts_close_utc,pnl_usd,fees_usd,funding_usd,r_multiple,executed
2023-01-15T00:00:00Z,50.0,1.0,0.0,0.5,true
2023-01-20T00:00:00Z,-20.0,0.5,0.0,-0.2,true
2023-02-01T00:00:00Z,80.0,2.0,0.0,0.8,true
"""
    (run_dir / 'outcome_log.csv').write_text(outcome_data)

    return run_dir


def test_audit_go():
    """Test GO verdict with good metrics."""
    run_dir = create_mock_run_dir()
    auditor = ReplayAudit(str(run_dir))
    report = auditor.run_audit()

    assert report['verdict'] == 'GO'
    assert report['closed_trades'] == 3
    assert report['expectancy_R'] > 0.4
    assert report['avg_win_loss_ratio'] >= 3.0
    assert report['trades_per_month'] >= 10


def test_insufficient_sample():
    """Test INSUFFICIENT_SAMPLE when closed_trades < min_closed."""
    run_dir = create_mock_run_dir()
    # Modify meta to have fewer trades
    meta = json.loads((run_dir / 'run_meta.json').read_text())
    meta['close_executed_count'] = 15
    (run_dir / 'run_meta.json').write_text(json.dumps(meta))

    auditor = ReplayAudit(str(run_dir), min_closed=20)
    report = auditor.run_audit()

    assert report['verdict'] == 'NO_GO'
    assert 'INSUFFICIENT_SAMPLE' in report['fail_reasons']


def test_no_data_executed():
    """Test NO_DATA_EXECUTED when close_executed_count == 0."""
    run_dir = create_mock_run_dir()
    meta = json.loads((run_dir / 'run_meta.json').read_text())
    meta['close_executed_count'] = 0
    (run_dir / 'run_meta.json').write_text(json.dumps(meta))

    auditor = ReplayAudit(str(run_dir))
    report = auditor.run_audit()

    assert report['verdict'] == 'NO_DATA_EXECUTED'


def test_missing_r_multiple():
    """Test MISSING_R_MULTIPLE when r_multiple not available."""
    run_dir = create_mock_run_dir()
    # Remove r_multiple from outcomes
    outcome_data = """ts_close_utc,pnl_usd,fees_usd,funding_usd,executed
2023-01-15T00:00:00Z,50.0,1.0,0.0,true
2023-01-20T00:00:00Z,-20.0,0.5,0.0,true
2023-02-01T00:00:00Z,80.0,2.0,0.0,true
"""
    (run_dir / 'outcome_log.csv').write_text(outcome_data)

    auditor = ReplayAudit(str(run_dir))
    report = auditor.run_audit()

    assert 'MISSING_R_MULTIPLE' in report['fail_reasons']


def test_expectancy_below_threshold():
    """Test NO_GO due to low expectancy."""
    run_dir = create_mock_run_dir()
    # Modify outcomes to have low expectancy
    outcome_data = """ts_close_utc,pnl_usd,fees_usd,funding_usd,r_multiple,executed
2023-01-15T00:00:00Z,-10.0,1.0,0.0,-0.1,true
2023-01-20T00:00:00Z,-15.0,0.5,0.0,-0.15,true
2023-02-01T00:00:00Z,-5.0,2.0,0.0,-0.05,true
"""
    (run_dir / 'outcome_log.csv').write_text(outcome_data)

    auditor = ReplayAudit(str(run_dir))
    report = auditor.run_audit()

    assert report['verdict'] == 'NO_GO'
    assert 'EXPECTANCY_BELOW_0_4' in report['fail_reasons']


def test_drawdown_calculation():
    """Test max drawdown calculation."""
    run_dir = create_mock_run_dir()
    # Create equity with drawdown
    equity_data = "ts_utc,equity\n2023-01-01T00:00:00Z,1000.0\n2023-01-15T00:00:00Z,800.0\n2023-02-01T00:00:00Z,900.0\n"
    (run_dir / 'equity_curve.csv').write_text(equity_data)

    auditor = ReplayAudit(str(run_dir))
    report = auditor.run_audit()

    assert report['max_dd_pct'] == -20.0  # (800-1000)/1000 * 100


def test_monthly_geo_calculation():
    """Test monthly geometric return calculation."""
    run_dir = create_mock_run_dir()
    # 2 months, from 1000 to 1200 = +20% total, monthly geo should be ~9.5%
    equity_data = "ts_utc,equity\n2023-01-01T00:00:00Z,1000.0\n2023-03-01T00:00:00Z,1200.0\n"
    (run_dir / 'equity_curve.csv').write_text(equity_data)

    auditor = ReplayAudit(str(run_dir))
    report = auditor.run_audit()

    expected_geo = (1.2 ** (1/2)) - 1
    assert abs(report['monthly_geo_pct'] - (expected_geo * 100)) < 0.1