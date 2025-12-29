# 🎯 START HERE: One-Click MSE Launcher Setup

> **Get MSE LIVE-lite running with 1 click in 5 minutes**

---

## ⚡ Quick Setup (Do This First!)

### Step 1️⃣: Create Your First Shortcut (2 minutes)

**Right-click Desktop** → New → Shortcut

In "Create Shortcut" dialog:

**Paste this exact path:**
```
C:\mse_tg_bot\START_MSE.cmd
```

**Click Next** → Name it:
```
▶️ START MSE
```

Click **Finish**

✅ You now have "▶️ START MSE" shortcut on Desktop!

### Step 2️⃣: Create Status Shortcut (1 minute)

**Right-click Desktop** → New → Shortcut

**Paste:**
```
C:\mse_tg_bot\STATUS_MSE.cmd
```

Click Next → Name it:
```
📊 MSE Status
```

Click Finish ✅

### Step 3️⃣: Create Stop Shortcut (1 minute)

**Right-click Desktop** → New → Shortcut

**Paste:**
```
C:\mse_tg_bot\STOP_MSE.cmd
```

Click Next → Name it:
```
⏹️ STOP MSE
```

Click Finish ✅

### Step 4️⃣: Configuration (1 minute - OPTIONAL)

**Most users: skip this step.** Defaults work fine.

If you need to customize:

1. Open: `C:\mse_tg_bot\launcher\launcher.ini`
2. Edit if needed (usually just change profile name)
3. Save

### Done! ✅

You now have 3 shortcuts on Desktop ready to use!

---

## 🚀 Your First Trade

### Morning - Start MSE:

```
1. Double-click: ▶️ START MSE (on Desktop)

2. Wait 10 seconds...

3. Console says:
   ✅ STARTED OK: tmux attach -t mse_live
   💾 Check status with: python -m tools.msectl status
   🛑 Stop with: python -m tools.msectl stop

4. Press ENTER or close window

Service is now running 24/7 in background! 🎉
```

### Anytime - Check Status:

```
1. Double-click: 📊 MSE Status (on Desktop)

2. See output like:
   Running:           🟢 YES
   Mode:              LIVE_LITE
   Uptime:            03:12:44
   Equity:            317.23
   Free margin:       317.23
   Paused:            ❌ NO
   Kill flag:         ❌ NO

3. Close window

No changes made, safe to check anytime!
```

### Evening - Stop MSE:

```
1. Double-click: ⏹️ STOP MSE (on Desktop)

2. See:
   ✅ Service stopped

3. Close window

Service exits cleanly, ready for restart tomorrow.
```

---

## ❓ What If Something Goes Wrong?

### Problem: "START MSE doesn't work"

**Quick fix:**

1. Right-click Desktop
2. New → Shortcut
3. Paste: `C:\mse_tg_bot\DOCTOR_MSE.cmd`
4. Name: `🔍 Debug MSE`
5. Click Finish
6. Double-click `🔍 Debug MSE`

**Look for "Fix:" recommendations**

Example output:
```
FAIL CONFIG_INTEGRITY: lock file not found
Fix: run in REPLAY mode with --update_lock first
```

Follow the fix, then try START again.

---

## 📚 More Information

If you want deeper knowledge:

- **LAUNCHER_README.md** - Complete user guide
- **QUICKSTART_LAUNCHER.md** - Another quick setup
- **ONE_CLICK_LAUNCHER.md** - Full technical reference

All files in: `C:\mse_tg_bot\` root directory

---

## ✨ You're All Set!

**What you have:**
- ✅ ▶️ START MSE - Launch service
- ✅ 📊 MSE Status - Check status
- ✅ ⏹️ STOP MSE - Stop service
- ✅ 🔍 Debug MSE - Troubleshoot (optional)

**What happens automatically:**
- ✅ WSL launches (no manual steps)
- ✅ Python venv activates (no manual steps)
- ✅ 6 preflight checks run (no manual steps)
- ✅ Service launches in background (no console stays open)

**No more manual WSL commands needed!** 🎉

---

## 🎯 That's It!

**Go trade!** 

Double-click `▶️ START MSE` whenever you want to start.

Use `📊 MSE Status` to monitor.

Use `⏹️ STOP MSE` to stop.

---

**Version**: 1.0  
**Date**: 2025-12-29  
**Status**: ✅ Ready to Use
