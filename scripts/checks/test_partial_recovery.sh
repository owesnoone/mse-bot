#!/bin/bash
# Simple test for partial recovery

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." || exit 2
source .venv/bin/activate

echo "=== Phase 1: Clean stop ==="
python -m tools.msectl stop --ini launcher/launcher.ini
sleep 2

echo ""
echo "=== Phase 2: Start fresh ==="
python -m tools.msectl start --ini launcher/launcher.ini
sleep 3

echo ""
echo "=== Phase 3: Check initial state ==="
python -m tools.msectl status --ini launcher/launcher.ini
cp runtime/stack_meta.json /tmp/stack_meta_before.json
echo "Saved stack_meta to /tmp/stack_meta_before.json"
cat /tmp/stack_meta_before.json | grep -E "(run_id|started_at_utc)"

echo ""
echo "=== Phase 4: Kill TG window ==="
tmux kill-window -t mse_live:tg
sleep 1

echo ""
echo "=== Phase 5: Check PARTIAL state ==="
python -m tools.msectl status --ini launcher/launcher.ini

echo ""
echo "=== Phase 6: Recover TG (partial recovery) ==="
python -m tools.msectl start --ini launcher/launcher.ini
sleep 2

echo ""
echo "=== Phase 7: Check recovered state ==="
python -m tools.msectl status --ini launcher/launcher.ini
cp runtime/stack_meta.json /tmp/stack_meta_after.json
echo "Saved stack_meta to /tmp/stack_meta_after.json"
cat /tmp/stack_meta_after.json | grep -E "(run_id|started_at_utc)"

echo ""
echo "=== Comparison ==="
echo "BEFORE:"
cat /tmp/stack_meta_before.json | jq -r '"\(.run_id) | \(.started_at_utc)"'
echo "AFTER:"
cat /tmp/stack_meta_after.json | jq -r '"\(.run_id) | \(.started_at_utc)"'

echo ""
if diff <(cat /tmp/stack_meta_before.json | jq -r .run_id) <(cat /tmp/stack_meta_after.json | jq -r .run_id); then
    echo "✅ SUCCESS: run_id preserved!"
else
    echo "❌ FAIL: run_id changed!"
fi

if diff <(cat /tmp/stack_meta_before.json | jq -r .started_at_utc) <(cat /tmp/stack_meta_after.json | jq -r .started_at_utc); then
    echo "✅ SUCCESS: started_at_utc preserved!"
else
    echo "❌ FAIL: started_at_utc changed!"
fi

echo ""
echo "=== Cleanup ==="
python -m tools.msectl stop --ini launcher/launcher.ini
