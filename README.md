# Elbows Out Racing — Broadcast Suite (2560×1440)

A standalone Windows desktop broadcast application and **2560×1440 (QHD)** OBS Browser Source engine for **iRacing**, built for **Elbows Out Racing (EOR)**.

Reads live 60 Hz telemetry directly from iRacing shared memory (`Local\IRSDKMemMapFileName`) with zero third-party telemetry servers required, includes 1-click camera switching, and supports **two isolated broadcast series** inside one executable:

1. **MX-5 • Miata Open** — Single-class Global Mazda MX-5 Cup spec series
2. **IMSA Invitational** — 4-class multiclass endurance (**GTP**, **LMP2**, **GTD PRO**, **GTD**)

---

## Download & Quick Start

1. Download **`EOR_Broadcast.exe`** from the **[Latest Release](https://github.com/Mikhael06/EOR-Broadcast/releases/latest)** and place it in any folder.
2. Double-click **`EOR_Broadcast.exe`** to open the Broadcast Hub desktop window.
3. In **OBS Studio**, add a **Browser Source** set to **`2560 × 1440`**:
   - **MX-5 • Miata Open:** `http://127.0.0.1:8080/mx5/overlay`
   - **IMSA Invitational:** `http://127.0.0.1:8080/imsa/overlay`
4. Pick your series in the desktop app to open the Director Console, switch cameras with 1 click, toggle live graphics, and run full-screen boards.

> **Championship Standings:** On first launch, `EOR_Broadcast.exe` creates a `data/` folder right beside the `.exe`. Click **OPEN DATA FOLDER** in the top-right corner of the Hub to edit `standings.csv` (MX-5) or `imsa_standings.csv` (IMSA).

---

## Features

- **Timing Tower & Bottom Scrolling Ticker:**
  - **MX-5:** P1–P3 pinned with auto-paging field, switchable columns (Interval / Gap / Last Lap / Best Lap / Pit Stops), live pit timer, amber `TOW` status, and automatic White / Checkered / Caution / Red flags.
  - **IMSA Invitational:** 4-class stacked view (5 rows per class, P1–P2 pinned, independent per-class paging) or single-class focus mode, official class badges, and official manufacturer crests.
  - **Bottom Scrolling Ticker:** Toggleable 60 fps full-width bottom timing ticker (mutually exclusive with the Timing Tower).
- **Live Track Graphics & Director Tools:**
  - Compact **Driver Card** (Interval, Fastest Lap with purple FL highlight, manufacturer crest, camera tab) and **2-Car Battle Box** (mutually exclusive).
  - **Cascading Pit Exit Popups** on pit exit.
  - **Timed Race Clock** showing Time Remaining until White Flag → **`LAST LAP`** → **`CHECKERED`** with post-checkered result lock.
  - **Director Incident Highlights:** Driver names highlight **orange** for a meatball flag and **yellow** for local cautions.
- **Full-Screen Boards:**
  - **Track & Conditions** (real iRacing circuit SVG auto-cached to `data/tracks/by-id/`, air/track temps, track state, wind, skies).
  - **Starting Grid**, **Race Results**, and **Championship Standings (CSV)** — with 1-click per-class buttons for IMSA (`GTP`, `LMP2`, `GTD PRO`, `GTD`).

### IMSA 4-Class Driver Tags
To split GT3 entries cleanly between **GTD PRO** and **GTD** (or override any class), prefix driver display names with `(GTP)`, `(LMP2)`, `(PRO)` / `(GTD PRO)`, or `(GTD)`. The overlay automatically classifies each driver and strips the `(CLASS)` prefix before broadcast display.

---

## CLI Options (`EOR_Broadcast.exe`)

| Flag | Description |
| :--- | :--- |
| `--port 8080` | Override the local OBS Browser Source port (also supports `EOR_PORT` env var). |
| `--headless` | Run only the local OBS HTTP server without opening the desktop window. |

---

## Building From Source

**Requirements:** Windows 10/11 (Edge WebView2 is pre-installed) and Python 3.11+.

```powershell
# Install dependencies
py -3 -m pip install -r requirements.txt

# Run desktop app from source
py -3 app\desktop_app.py

# Build standalone dist\EOR_Broadcast.exe
.\build_exe.bat
```

Pushing a version tag (e.g., `v1.0.0`) automatically builds `EOR_Broadcast.exe` via GitHub Actions and publishes it to GitHub Releases.
