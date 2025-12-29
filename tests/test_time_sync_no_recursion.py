#!/usr/bin/env python3
"""
Test time sync no recursion.
"""

import sys
from pathlib import Path
from unittest.mock import Mock, patch

# Add project root
sys.path.insert(0, str(Path(__file__).parent.parent))

from exchange_client import ExchangeClient

def test_time_sync_no_recursion_success():
    """Test sync_time_offset succeeds on second attempt."""
    account_config = {
        'exchange': 'binance',
        'api_key': 'test',
        'api_secret': 'test',
        'markets': ['usdm_futures']
    }
    client = ExchangeClient('test', account_config)
    # Mock the client.request
    client.client = Mock()
    # First call raises exception, second succeeds
    client.client.request.side_effect = [
        Exception("test error"),
        {'serverTime': 1700000000000}
    ]
    # Mock time
    with patch('time.time', return_value=1700000000.0):
        client.sync_time_offset()
    # Should have called request twice
    assert client.client.request.call_count == 2
    # Should have set offset
    assert client.time_offset_ms == 0  # server - local = 1700000000000 - 1700000000000
    print("✓ test_time_sync_no_recursion_success OK")

def test_time_sync_no_recursion_fail():
    """Test sync_time_offset fails after max attempts."""
    account_config = {
        'exchange': 'binance',
        'api_key': 'test',
        'api_secret': 'test',
        'markets': ['usdm_futures']
    }
    client = ExchangeClient('test', account_config)
    client.client = Mock()
    client.client.request.side_effect = Exception("network error")
    with patch('time.time', return_value=1700000000.0):
        client.sync_time_offset()
    # Should have called request twice
    assert client.client.request.call_count == 2
    # Offset should remain 0 or unchanged
    assert client.time_offset_ms == 0
    print("✓ test_time_sync_no_recursion_fail OK")

def test_time_sync_1021_retry():
    """Test retry on -1021."""
    account_config = {
        'exchange': 'binance',
        'api_key': 'test',
        'api_secret': 'test',
        'markets': ['usdm_futures']
    }
    client = ExchangeClient('test', account_config)
    client.client = Mock()
    client.client.request.side_effect = [
        Exception("Timestamp for this request was 1000ms ahead of the server's time. -1021"),
        {'serverTime': 1700000000000}
    ]
    with patch('time.time', return_value=1700000000.0):
        client.sync_time_offset()
    assert client.client.request.call_count == 2
    print("✓ test_time_sync_1021_retry OK")

if __name__ == '__main__':
    test_time_sync_no_recursion_success()
    test_time_sync_no_recursion_fail()
    test_time_sync_1021_retry()
    print("All tests OK")