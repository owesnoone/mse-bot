# HOTFIX: NameError read_run_meta

## Problem
Acceptance test failed with:
```
NameError: name 'read_run_meta' is not defined. Did you mean: 'read_stack_meta'?
```

## Solution Applied

Added missing function `read_run_meta()` in tools/msectl.py (line 570):

```python
def read_run_meta(cfg: LauncherConfig) -> Optional[Dict[str, Any]]:
    """Read run_meta.json if it exists (fallback for run_id)."""
    try:
        run_meta_path = os.path.join(cfg.project_dir, 'runtime', 'run_meta.json')
        if os.path.exists(run_meta_path):
            with open(run_meta_path) as f:
                return json.load(f)
    except Exception:
        pass
    return None
```

This function was referenced in `cmd_acceptance() -> get_stack_state()` but never defined.

## To Run Tests

Due to PowerShell terminal encoding issues, run acceptance tests using one of these methods:

### Method 1: Direct WSL (Recommended)
Open a NEW PowerShell window and run:
```powershell
wsl bash /mnt/c/mse_tg_bot/run_acceptance.sh
```

### Method 2: CMD
Open CMD (not PowerShell) and run:
```cmd
wsl bash /mnt/c/mse_tg_bot/run_acceptance.sh
```

### Method 3: Inside WSL
Open WSL directly:
```bash
cd /mnt/c/mse_tg_bot
source .venv/bin/activate
python -m tools.msectl acceptance --ini launcher/launcher.ini
```

## Expected Result

```
[TEST A] ✅ PASS
[TEST B] ✅ PASS
[TEST C] ✅ PASS  ← Should now PASS (run_id preserved)
[TEST D] ✅ PASS
[TEST D2] ✅ PASS

✅ ALL TESTS PASSED
```

## Files Changed

- tools/msectl.py: Added `read_run_meta()` function (11 lines)

## Commit Command

In a NEW terminal (not this one), run:
```bash
git add tools/msectl.py
git commit -m "HOTFIX: Add missing read_run_meta() function for acceptance tests"
```
