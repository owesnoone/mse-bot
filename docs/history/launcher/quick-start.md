# ⚡ One-Click MSE Launcher - Quick Start

## In 30 seconds:

### 1. **Create Windows Shortcuts** (first time only)

Right-click Desktop → New → Shortcut

**Shortcut 1 - START:**
- Target: `C:\mse_tg_bot\START_MSE.cmd`
- Name: `▶️  START MSE`

**Shortcut 2 - STATUS:**
- Target: `C:\mse_tg_bot\STATUS_MSE.cmd`
- Name: `📊 MSE Status`

**Shortcut 3 - STOP:**
- Target: `C:\mse_tg_bot\STOP_MSE.cmd`
- Name: `⏹️  STOP MSE`

### 2. **Configure** (first time only)

Edit `C:\mse_tg_bot\launcher\launcher.ini` with Notepad:

```ini
[mse]
project_dir=/mnt/c/mse_tg_bot
profile=owesnoone
```

(Other defaults are fine)

### 3. **Start Trading**

Double-click `▶️  START MSE` → Wait 10 seconds → Done!

Service runs 24/7 in background. No console window stays open.

### 4. **Check Status**

Double-click `📊 MSE Status` → See: Running ✅, Equity, Uptime

### 5. **Stop**

Double-click `⏹️  STOP MSE` → Service exits cleanly

---

## That's it!

No manual WSL commands needed.  
All checks run automatically.  
Works even after Windows restart (with kill flag auto-clear).

---

## When Something Breaks

1. Double-click `C:\mse_tg_bot\DOCTOR_MSE.cmd`
2. Read the error message
3. Follow the "Fix:" recommendation
4. Try START again

---

For detailed docs: see `ONE_CLICK_LAUNCHER.md`
