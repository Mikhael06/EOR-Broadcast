"""
EOR Broadcast Overlay — Standalone Local Multi-Series Broadcast Server (Python 3.13 Stdlib)

Serves:
  - http://127.0.0.1:8080/               -> Series Hub Homepage (MX-5 | IMSA Invitational)
  - http://127.0.0.1:8080/mx5/director   -> Miata Open (MX-5 Cup) Director Console
  - http://127.0.0.1:8080/mx5/overlay    -> Miata Open (MX-5 Cup) OBS Browser Source (2560x1440)
  - http://127.0.0.1:8080/imsa/director  -> IMSA Invitational (4-Class) Director Console
  - http://127.0.0.1:8080/imsa/overlay   -> IMSA Invitational (4-Class) OBS Browser Source (2560x1440)
  - Back-compat aliases: /overlay -> /mx5/overlay, /director -> /mx5/director
  - APIs: /api/stream?series=mx5|imsa, /api/state?series=mx5|imsa, /api/control, /api/camera, /api/track_map/<id>.json
"""

from __future__ import annotations

import csv
import json
import math
import mimetypes
import os
import queue
import random
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Tuple

_APP_DIR = os.path.dirname(os.path.abspath(__file__))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from irsdk_reader import (
    BROADCAST_CAM_SWITCH_NUM,
    BROADCAST_CAM_SWITCH_POS,
    IRacingTelemetryBridge,
    pad_car_num,
    resolve_mfg_logo,
    send_broadcast_msg,
)

IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT = (
    os.path.abspath(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
    if IS_FROZEN
    else os.path.abspath(os.path.join(_APP_DIR, ".."))
)
APP_ROOT = (
    os.path.dirname(os.path.abspath(sys.executable))
    if IS_FROZEN
    else BUNDLE_ROOT
)

ROOT_DIR = BUNDLE_ROOT
ASSETS_DIR = os.path.join(BUNDLE_ROOT, "assets")
WEB_DIR = os.path.join(BUNDLE_ROOT, "app", "web")
SEED_DATA_DIR = os.path.join(BUNDLE_ROOT, "data")

DATA_DIR = os.path.join(APP_ROOT, "data")
TRACKS_DIR = os.path.join(DATA_DIR, "tracks")
MX5_STANDINGS_CSV = os.path.join(DATA_DIR, "standings.csv")
IMSA_STANDINGS_CSV = os.path.join(DATA_DIR, "imsa_standings.csv")

PORT = int(os.environ.get("EOR_PORT", "8080"))
VALID_SERIES = ("mx5", "imsa")


def ensure_runtime_data() -> None:
    """Create writable data/ directories next to the app/exe and seed defaults if missing."""
    os.makedirs(DATA_DIR, exist_ok=True)
    by_id_dir = os.path.join(TRACKS_DIR, "by-id")
    os.makedirs(by_id_dir, exist_ok=True)

    if os.path.abspath(SEED_DATA_DIR) == os.path.abspath(DATA_DIR):
        return

    for csv_name in ("standings.csv", "imsa_standings.csv"):
        src = os.path.join(SEED_DATA_DIR, csv_name)
        dst = os.path.join(DATA_DIR, csv_name)
        if os.path.isfile(src) and not os.path.isfile(dst):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass

    seed_by_id = os.path.join(SEED_DATA_DIR, "tracks", "by-id")
    if os.path.isdir(seed_by_id):
        for fname in os.listdir(seed_by_id):
            if not fname.endswith(".json"):
                continue
            src = os.path.join(seed_by_id, fname)
            dst = os.path.join(by_id_dir, fname)
            if os.path.isfile(src) and not os.path.isfile(dst):
                try:
                    shutil.copy2(src, dst)
                except Exception:
                    pass


# ============================================================================
# Demo Race Simulators (MX-5 Single-Class & IMSA 4-Class Multiclass)
# ============================================================================
DEMO_MX5_DRIVERS = [
    ("07", "A. GARCIA",    2, "5,410", 214, "#1e3a8a", "#facc15"),
    ("12", "S. SMITH",     1, "4,920", 198, "#0f766e", "#38bdf8"),
    ("95", "A. CLAYBAUGH", 5, "4,280", 186, "#b91c1c", "#22c55e"),
    ("24", "A. COSTA",     4, "4,150", 175, "#15803d", "#f59e0b"),
    ("14", "E. MIELKE",    3, "4,010", 162, "#7f1d1d", "#f97316"),
    ("31", "G. HYAMS",     8, "3,890", 150, "#18181b", "#eab308"),
    ("88", "M. BELL",      6, "3,740", 141, "#334155", "#e2e8f0"),
    ("42", "L. VAN DER B.",11,"3,680", 134, "#581c87", "#a855f7"),
    ("19", "R. ALVAREZ",   7, "3,590", 122, "#c2410c", "#ffffff"),
    ("55", "J. HENDERSON", 10,"3,440", 115, "#1e293b", "#ef4444"),
    ("03", "K. TANAKA",    14,"3,390", 108, "#991b1b", "#ffffff"),
    ("67", "D. MERCER",    9, "3,280", 101, "#0369a1", "#facc15"),
    ("77", "N. KOWALSKI",  15,"3,190",  94, "#4c1d95", "#22d3ee"),
    ("21", "T. ROSSI",     12,"3,120",  88, "#dc2626", "#facc15"),
    ("48", "C. VANCE",     13,"3,040",  82, "#1f2937", "#E84A10"),
    ("11", "B. SULLIVAN",  19,"2,980",  76, "#065f46", "#34d399"),
    ("63", "H. LINDQVIST", 16,"2,910",  70, "#1d4ed8", "#f8fafc"),
    ("36", "P. MOREAU",    17,"2,840",  64, "#312e81", "#fb923c"),
    ("90", "S. PATEL",     22,"2,770",  58, "#0f172a", "#38bdf8"),
    ("08", "W. DE VRIES",  18,"2,710",  52, "#ea580c", "#18181b"),
    ("71", "F. BIANCHI",   20,"2,650",  48, "#b91c1c", "#fef08a"),
    ("17", "J. MILLER",    24,"2,590",  44, "#1e3a8a", "#ef4444"),
    ("29", "O. JENSEN",    21,"2,520",  40, "#14532d", "#fde047"),
    ("84", "E. ORTEGA",    25,"2,460",  36, "#701a75", "#f472b6"),
    ("50", "G. FOSTER",    23,"2,410",  32, "#27272a", "#a1a1aa"),
    ("33", "R. BROOKS",    27,"2,350",  28, "#9a3412", "#fdba74"),
    ("61", "A. NOVAK",     26,"2,290",  24, "#1e40af", "#93c5fd"),
    ("99", "M. CARTER",    28,"2,240",  18, "#3f3f46", "#ef4444"),
]

IMSA_CLASS_STYLES = {
    "GTP":     {"key": "GTP",     "name": "GTP",     "order": 0, "bar": "#141418", "accent": "#e4e4e7", "pillText": "#0b0b0d", "logo": "/assets/png/classes/gtp.png",     "baseLap": 95.420},
    "LMP2":    {"key": "LMP2",    "name": "LMP2",    "order": 1, "bar": "#1d4ed8", "accent": "#3b82f6", "pillText": "#1d4ed8", "logo": "/assets/png/classes/lmp2.png",    "baseLap": 99.180},
    "GTD PRO": {"key": "GTD PRO", "name": "GTD PRO", "order": 2, "bar": "#dc2626", "accent": "#ef4444", "pillText": "#dc2626", "logo": "/assets/png/classes/gtd_pro.png", "baseLap": 106.340},
    "GTD":     {"key": "GTD",     "name": "GTD",     "order": 3, "bar": "#15803d", "accent": "#22c55e", "pillText": "#15803d", "logo": "/assets/png/classes/gtd.png",     "baseLap": 107.110},
}

# (class, num, name, carName, carPath, startInClass, ir)
DEMO_IMSA_DRIVERS = [
    # GTP (8 cars)
    ("GTP",     "01", "A. GARCIA",       "Cadillac V-Series.R",     "cadillacvseriesrgtp",  2, "6,120"),
    ("GTP",     "6",  "S. SMITH",        "Porsche 963",             "porsche963gtp",        1, "5,890"),
    ("GTP",     "24", "G. HYAMS",        "BMW M Hybrid V8",         "bmwlmdh",              4, "5,410"),
    ("GTP",     "10", "A. COSTA",        "Acura ARX-06",            "acuraarx06gtp",        3, "5,280"),
    ("GTP",     "50", "E. MIELKE",       "Ferrari 499P",            "ferrari499p",          6, "5,040"),
    ("GTP",     "31", "M. BELL",         "Cadillac V-Series.R",     "cadillacvseriesrgtp",  5, "4,920"),
    ("GTP",     "7",  "R. ALVAREZ",      "Porsche 963",             "porsche963gtp",        7, "4,780"),
    ("GTP",     "25", "K. TANAKA",       "BMW M Hybrid V8",         "bmwlmdh",              8, "4,610"),
    # LMP2 (8 cars)
    ("LMP2",    "52", "B. KEATING",      "Dallara P217 LMP2",       "dallarap217",          1, "4,850"),
    ("LMP2",    "11", "M. JENSEN",       "Dallara P217 LMP2",       "dallarap217",          3, "4,690"),
    ("LMP2",    "99", "P. HYETT",        "Dallara P217 LMP2",       "dallarap217",          2, "4,510"),
    ("LMP2",    "04", "G. KURTZ",        "Dallara P217 LMP2",       "dallarap217",          5, "4,320"),
    ("LMP2",    "8",  "J. FARANO",       "Dallara P217 LMP2",       "dallarap217",          4, "4,190"),
    ("LMP2",    "18", "D. MERCER",       "Dallara P217 LMP2",       "dallarap217",          6, "4,050"),
    ("LMP2",    "74", "T. ROSSI",        "Dallara P217 LMP2",       "dallarap217",          7, "3,920"),
    ("LMP2",    "2",  "C. VANCE",        "Dallara P217 LMP2",       "dallarap217",          8, "3,810"),
    # GTD PRO (8 cars)
    ("GTD PRO", "77", "L. HEINRICH",     "Porsche 911 GT3 R (992)", "porsche992rgt3",       1, "5,340"),
    ("GTD PRO", "62", "D. SERRA",        "Ferrari 296 GT3",         "ferrari296gt3",        2, "5,180"),
    ("GTD PRO", "3",  "J. HENDERSON",    "Corvette Z06 GT3.R",      "corvettez06gt3r",      4, "4,960"),
    ("GTD PRO", "64", "H. LINDQVIST",    "Ford Mustang GT3",        "fordmustanggt3",       3, "4,820"),
    ("GTD PRO", "23", "R. GUNN",         "Aston Martin Vantage GT3","astonmartin",          5, "4,710"),
    ("GTD PRO", "19", "N. KOWALSKI",     "Lamborghini Huracán GT3", "lamborghinievogt3",    6, "4,580"),
    ("GTD PRO", "9",  "P. MOREAU",       "Porsche 911 GT3 R (992)", "porsche992rgt3",       7, "4,420"),
    ("GTD PRO", "1",  "B. SULLIVAN",     "BMW M4 GT3",              "bmwm4gt3",             8, "4,290"),
    # GTD (8 cars)
    ("GTD",     "95", "A. CLAYBAUGH",    "Porsche 911 GT3 R (992)", "porsche992rgt3",       3, "4,480"),
    ("GTD",     "57", "R. WARD",         "Mercedes-AMG GT3",        "mercedesamgevogt3",    1, "4,390"),
    ("GTD",     "70", "B. IRIBE",        "McLaren 720S GT3",        "mclaren720sgt3evo",    2, "4,210"),
    ("GTD",     "96", "P. GALLAGHER",    "BMW M4 GT3",              "bmwm4gt3",             5, "4,080"),
    ("GTD",     "78", "M. GOIKHBERG",    "Lamborghini Huracán GT3", "lamborghinievogt3",    4, "3,940"),
    ("GTD",     "27", "W. DE VRIES",     "Aston Martin Vantage GT3","astonmartin",          6, "3,820"),
    ("GTD",     "44", "S. PATEL",        "Audi R8 LMS GT3",         "audir8lmsevo2gt3",     7, "3,690"),
    ("GTD",     "21", "F. BIANCHI",      "Ferrari 296 GT3",         "ferrari296gt3",        8, "3,540"),
]


class BroadcastState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.bridge = IRacingTelemetryBridge()
        self.clients: Dict[str, List[queue.Queue]] = {"mx5": [], "imsa": []}

        # Completely isolated director configs per series!
        self.directors: Dict[str, Dict[str, Any]] = {
            "mx5": {
                "series": "mx5",
                "sourceMode": "AUTO",      # AUTO | LIVE | DEMO
                "colMode": "INTERVAL",     # INTERVAL | GAP | LASTLAP | BESTLAP | PITS
                "towerIcon": "CARNUM",     # CARNUM | MAZDA
                "towerPage": 0,
                "autoPage": True,
                "autoPageSec": 8,
                "board": "NONE",           # NONE | TRACK | GRID | RESULTS | STANDINGS
                "widgets": {
                    "tower": True,
                    "driverCard": True,
                    "battleBox": False,
                    "pitPopup": True,
                    "sponsor": True,
                    "ticker": False,
                },
                "sponsorMode": "AUTO",     # AUTO | SIM | PHORM
                "sponsorIdx": 0,
                "replayOverride": "AUTO",  # AUTO | LIVE | REPLAY
                "flagOverride": "AUTO",    # AUTO | NONE | YELLOW | WHITE | CHECKERED | RED
                "camOverride": "AUTO",     # AUTO | ONBOARD | TV CAM | CHASE CAM
                "demoSession": "LAPS",     # LAPS | TIMED | QUALI
                "demoFollowedPos": 3,
                "seriesTitle": "MIATA OPEN",
                "classPill": "MX-5 CUP",
            },
            "imsa": {
                "series": "imsa",
                "sourceMode": "AUTO",      # AUTO | LIVE | DEMO
                "colMode": "INTERVAL",     # INTERVAL | GAP | LASTLAP | BESTLAP | PITS
                "towerIcon": "MFG",        # MFG | CARNUM
                "classFilter": "ALL",      # ALL (4-class stack) | GTP | LMP2 | GTD PRO | GTD
                "boardClass": "ALL",       # ALL | GTP | LMP2 | GTD PRO | GTD
                "towerPage": 0,
                "autoPage": True,
                "autoPageSec": 9,
                "board": "NONE",           # NONE | TRACK | GRID | RESULTS | STANDINGS
                "widgets": {
                    "tower": True,
                    "driverCard": True,
                    "battleBox": False,
                    "pitPopup": True,
                    "sponsor": True,
                    "ticker": False,
                },
                "sponsorMode": "AUTO",
                "sponsorIdx": 0,
                "replayOverride": "AUTO",
                "flagOverride": "AUTO",
                "camOverride": "AUTO",
                "demoSession": "TIMED",    # TIMED | LAPS | QUALI
                "demoFollowedPos": 25,     # #95 A. CLAYBAUGH (GTD P1)
                "seriesTitle": "IMSA INVITATIONAL",
                "classPill": "IMSA",
            },
        }

        self._demo_start = time.time()
        self._demo_last_cycle: Dict[str, int] = {"mx5": -1, "imsa": -1}
        self._manual_pit_exits: Dict[str, List[Dict[str, Any]]] = {"mx5": [], "imsa": []}
        self._next_manual_pit_id: int = 100000
        self._last_page_flip: Dict[str, float] = {"mx5": time.time(), "imsa": time.time()}
        self._last_sponsor_flip: Dict[str, float] = {"mx5": time.time(), "imsa": time.time()}
        self._standings_cache: Dict[str, List[Dict[str, Any]]] = {"mx5": [], "imsa": []}
        self._standings_mtime: Dict[str, float] = {"mx5": 0.0, "imsa": 0.0}
        self.latest_payloads: Dict[str, Dict[str, Any]] = {"mx5": {}, "imsa": {}}

    @staticmethod
    def norm_series(s: str) -> str:
        low = (s or "mx5").strip().lower()
        return low if low in VALID_SERIES else "mx5"

    def load_standings(self, series: str) -> List[Dict[str, Any]]:
        csv_path = IMSA_STANDINGS_CSV if series == "imsa" else MX5_STANDINGS_CSV
        if not os.path.isfile(csv_path):
            return []
        try:
            mtime = os.path.getmtime(csv_path)
            if mtime != self._standings_mtime[series]:
                rows = []
                with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
                    for row in csv.DictReader(f):
                        cls_name = str(row.get("class", "MX-5 CUP")).strip().upper()
                        st = IMSA_CLASS_STYLES.get(cls_name, {"bar": "#E84A10", "accent": "#E84A10"})
                        car_name = str(row.get("car", "")).strip()
                        rows.append({
                            "className": cls_name,
                            "classColor": st["bar"],
                            "classAccent": st["accent"],
                            "classLogo": st.get("logo", ""),
                            "pos": int(row.get("pos", len(rows) + 1) or len(rows) + 1),
                            "num": str(row.get("num", "")).strip(),
                            "name": str(row.get("name", "")).strip(),
                            "carName": car_name,
                            "mfgLogo": resolve_mfg_logo(car_name, car_name) if series == "imsa" else "/assets/png/manufacturers/mazda.png",
                            "points": str(row.get("points", "0")).strip(),
                        })
                self._standings_cache[series] = rows
                self._standings_mtime[series] = mtime
        except Exception:
            pass
        return self._standings_cache[series]

    def _build_waiting_snapshot(self) -> Dict[str, Any]:
        return {
            "connected": False,
            "mode": "WAITING",
            "pitExits": [],
            "classes": [],
            "session": {
                "label": "WAITING", "clockPrimary": "--:--", "lap": 0, "totalLaps": 0,
                "timeRemaining": 0, "isReplay": False, "flagKey": "none", "flagText": "",
                "isCaution": False, "cameraTab": "TV CAM", "cameraGroupNum": 0,
                "cameraGroups": [], "fastestLapText": "",
            },
            "track": {
                "id": 0, "name": "WAITING FOR IRACING", "config": "", "length": "--", "turns": "",
                "airTemp": "--", "trackTemp": "--", "trackState": "--",
                "wind": "--", "skiesHumidity": "--", "lengthSurface": "--",
            },
            "drivers": [],
        }

    def _build_mx5_demo_snapshot(self) -> Dict[str, Any]:
        elapsed = time.time() - self._demo_start
        d_cfg = self.directors["mx5"]
        followed_pos = int(d_cfg.get("demoFollowedPos", 3))
        sess_type = d_cfg.get("demoSession", "LAPS")

        lap_num = 1 + int(elapsed // 14) % 10
        if sess_type == "LAPS":
            sess_lbl, clock_pri = "RACE", f"LAP {lap_num} / 10"
        elif sess_type == "QUALI":
            rem = max(0, 600 - int(elapsed) % 600)
            sess_lbl, clock_pri = "QUALIFYING", f"{rem // 60:02d}:{rem % 60:02d}"
        else:
            rem = max(0, 4722 - int(elapsed) % 4722)
            sess_lbl, clock_pri = "RACE", f"{rem // 3600:02d}:{(rem % 3600) // 60:02d}:{rem % 60:02d}"

        drivers = []
        cum_gap = 0.0
        pit_cycle_sec = elapsed % 22.0
        pit_cycle_num = int(elapsed // 22.0)
        p5_in_pit = pit_cycle_sec < 15.0
        if pit_cycle_sec >= 15.0 and pit_cycle_num != self._demo_last_cycle["mx5"]:
            self._demo_last_cycle["mx5"] = pit_cycle_num
            d5 = DEMO_MX5_DRIVERS[4]
            self._manual_pit_exits["mx5"].append({
                "id": self._next_manual_pit_id,
                "carIdx": 4,
                "num": d5[0],
                "name": d5[1],
                "pos": 5,
                "className": "MX-5 CUP",
                "classColor": "#E84A10",
                "classAccent": "#E84A10",
                "pitTime": round(15.0 + (pit_cycle_num % 4) * 1.3, 1),
                "stopNum": 1 + (pit_cycle_num % 3),
                "stintLaps": max(1, lap_num),
                "wasTow": False,
                "ts": time.time(),
            })
            self._next_manual_pit_id += 1

        for idx, (num, name, start_p, ir, pts, c1, c2) in enumerate(DEMO_MX5_DRIVERS):
            pos = idx + 1
            jitter = math.sin(elapsed * 0.7 + idx * 1.3) * 0.045
            step = 0.0 if pos == 1 else max(0.112, 0.28 + (idx % 5) * 0.34 + jitter)
            cum_gap += step
            is_pit = (pos == 5 and p5_in_pit)
            is_tow = (pos == 15)
            is_out = (pos == 28)
            badge = "out" if is_out else ("tow" if is_tow else ("pit" if is_pit else ("fl" if pos == 1 else "")))
            int_str = "OUT" if is_out else ("LDR" if pos == 1 else ("-1L" if pos == 27 else f"-{step:.3f}"))
            gap_str = "OUT" if is_out else ("LDR" if pos == 1 else ("+1L" if pos == 27 else f"-{cum_gap:.3f}"))
            base_lap = 128.412 + idx * 0.145
            drivers.append({
                "carIdx": idx,
                "custId": 100000 + idx,
                "pos": pos,
                "start": start_p,
                "classPos": pos,
                "classStart": start_p,
                "classKey": "MX-5 CUP",
                "className": "MX-5 CUP",
                "classColor": "#E84A10",
                "classAccent": "#E84A10",
                "classPillText": "#E84A10",
                "carName": "Global Mazda MX-5 Cup",
                "mfgLogo": "/assets/png/manufacturers/mazda.png",
                "num": num,
                "name": name,
                "fullName": name,
                "int": int_str,
                "intSec": round(step, 3),
                "gap": gap_str,
                "classInt": int_str,
                "classIntSec": round(step, 3),
                "classGap": gap_str,
                "classFL": (pos == 1),
                "last": "--.---" if is_out else f"2:{(base_lap - 120 + jitter):06.3f}",
                "lastSec": 0.0 if is_out else round(base_lap + jitter, 3),
                "best": f"2:{(base_lap - 120.12):06.3f}",
                "pits": "1P" if is_pit or is_tow or pos >= 27 else "0P",
                "inPits": is_pit,
                "isTowing": is_tow,
                "finished": (not is_out and d_cfg.get("flagOverride") == "CHECKERED"),
                "hasMeatball": (pos == 11),
                "localCaution": (pos == 18),
                "towTime": round((elapsed % 55.0) + 12.0, 1) if is_tow else 0.0,
                "pitTime": round(pit_cycle_sec, 1) if is_pit else 0.0,
                "stintLaps": max(1, lap_num - 1),
                "badge": badge,
                "ir": ir,
                "isFollowed": (pos == followed_pos),
                "livery": {},
            })

        return {
            "connected": False,
            "mode": "DEMO",
            "pitExits": [],
            "classes": [{"key": "MX-5 CUP", "name": "MX-5 CUP", "order": 0, "bar": "#E84A10", "accent": "#E84A10", "pillText": "#E84A10", "count": len(drivers), "fastestLapText": "FASTEST LAP: #07 A. GARCIA — 2:08.412 (LAP 4)"}],
            "session": {
                "label": sess_lbl,
                "clockPrimary": clock_pri,
                "lap": lap_num,
                "totalLaps": 10 if sess_type == "LAPS" else 0,
                "timeRemaining": 0,
                "isReplay": False,
                "flagKey": "none",
                "flagText": "",
                "isCaution": False,
                "cameraTab": "ONBOARD",
                "cameraGroupNum": 1,
                "cameraGroups": [
                    {"num": 1, "name": "TV1"}, {"num": 2, "name": "TV2"},
                    {"num": 3, "name": "Cockpit"}, {"num": 4, "name": "Chase"}, {"num": 5, "name": "Chopper"},
                ],
                "fastestLapText": "FASTEST LAP: #07 A. GARCIA — 2:08.412 (LAP 4)",
            },
            "track": {
                "id": 433,
                "name": "WATKINS GLEN INTERNATIONAL",
                "config": "BOOT",
                "length": "3.40 MI",
                "turns": "11 TURNS",
                "airTemp": "24°C  /  75°F",
                "trackTemp": "37°C  /  99°F",
                "trackState": "MED-HIGH (64%)",
                "wind": "14 KM/H  NW",
                "skiesHumidity": "PARTLY CLOUDY  •  48%",
                "lengthSurface": "3.40 MI  •  DRY",
            },
            "drivers": drivers,
        }

    def _build_imsa_demo_snapshot(self) -> Dict[str, Any]:
        elapsed = time.time() - self._demo_start
        d_cfg = self.directors["imsa"]
        followed_pos = int(d_cfg.get("demoFollowedPos", 25))
        sess_type = d_cfg.get("demoSession", "TIMED")

        lap_num = 18 + int(elapsed // 25) % 40
        if sess_type == "LAPS":
            sess_lbl, clock_pri = "RACE", f"LAP {lap_num} / 60"
        elif sess_type == "QUALI":
            rem = max(0, 900 - int(elapsed) % 900)
            sess_lbl, clock_pri = "QUALIFYING", f"{rem // 60:02d}:{rem % 60:02d}"
        else:
            rem = max(0, 7942 - int(elapsed) % 7942)
            sess_lbl, clock_pri = "RACE", f"{rem // 3600:02d}:{(rem % 3600) // 60:02d}:{rem % 60:02d}"

        pit_cycle_sec = elapsed % 26.0
        pit_cycle_num = int(elapsed // 26.0)
        gtp_p5_pit = pit_cycle_sec < 18.0
        if pit_cycle_sec >= 18.0 and pit_cycle_num != self._demo_last_cycle["imsa"]:
            self._demo_last_cycle["imsa"] = pit_cycle_num
            d_pit = DEMO_IMSA_DRIVERS[4]  # #50 E. MIELKE (GTP)
            st = IMSA_CLASS_STYLES[d_pit[0]]
            self._manual_pit_exits["imsa"].append({
                "id": self._next_manual_pit_id,
                "carIdx": 4,
                "num": d_pit[1],
                "name": d_pit[2],
                "pos": 5,
                "classPos": 5,
                "className": st["name"],
                "classColor": st["bar"],
                "classAccent": st["accent"],
                "classLogo": st["logo"],
                "pitTime": round(34.2 + (pit_cycle_num % 4) * 1.7, 1),
                "stopNum": 2 + (pit_cycle_num % 2),
                "stintLaps": 24,
                "wasTow": False,
                "ts": time.time(),
            })
            self._next_manual_pit_id += 1

        drivers = []
        class_counts: Dict[str, int] = {}
        class_cum: Dict[str, float] = {}
        overall_cum = 0.0

        for idx, (cls_key, num, name, car_name, car_path, start_in_cls, ir) in enumerate(DEMO_IMSA_DRIVERS):
            pos = idx + 1
            st = IMSA_CLASS_STYLES[cls_key]
            cpos = class_counts.get(cls_key, 0) + 1
            class_counts[cls_key] = cpos

            jitter = math.sin(elapsed * 0.65 + idx * 1.1) * 0.055
            c_step = 0.0 if cpos == 1 else max(0.145, 0.36 + (cpos % 4) * 0.42 + jitter)
            class_cum[cls_key] = class_cum.get(cls_key, 0.0) + c_step
            overall_cum += (0.0 if pos == 1 else max(0.15, c_step + (1.8 if cpos == 1 else 0.0)))

            is_pit = (pos == 5 and gtp_p5_pit) or (cls_key == "GTD" and cpos == 5)
            is_tow = (cls_key == "LMP2" and cpos == 7)
            is_out = (cls_key == "GTD" and cpos == 8)
            badge = "out" if is_out else ("tow" if is_tow else ("pit" if is_pit else ("fl" if cpos == 1 else "")))

            c_int = "OUT" if is_out else ("LDR" if cpos == 1 else f"-{c_step:.3f}")
            c_gap = "OUT" if is_out else ("LDR" if cpos == 1 else f"-{class_cum[cls_key]:.3f}")
            o_int = "OUT" if is_out else ("LDR" if pos == 1 else f"-{c_step:.3f}")
            o_gap = "OUT" if is_out else ("LDR" if pos == 1 else (f"+{st['order']}L" if st["order"] > 0 else f"-{overall_cum:.3f}"))

            bl = st["baseLap"] + (cpos - 1) * 0.215
            l_mins = int((bl + jitter) // 60)
            l_rem = (bl + jitter) - l_mins * 60
            b_mins = int((bl - 0.28) // 60)
            b_rem = (bl - 0.28) - b_mins * 60

            drivers.append({
                "carIdx": idx,
                "custId": 200000 + idx,
                "pos": pos,
                "start": st["order"] * 8 + start_in_cls,
                "classPos": cpos,
                "classStart": start_in_cls,
                "classKey": st["key"],
                "className": st["name"],
                "classColor": st["bar"],
                "classAccent": st["accent"],
                "classPillText": st["pillText"],
                "classLogo": st["logo"],
                "carName": car_name,
                "mfgLogo": resolve_mfg_logo(car_path, car_name),
                "num": num,
                "name": name,
                "fullName": name,
                "int": o_int,
                "intSec": round(c_step, 3),
                "gap": o_gap,
                "classInt": c_int,
                "classIntSec": round(c_step, 3),
                "classGap": c_gap,
                "classFL": (cpos == 1),
                "last": "--.---" if is_out else f"{l_mins}:{l_rem:06.3f}",
                "lastSec": 0.0 if is_out else round(bl + jitter, 3),
                "best": f"{b_mins}:{b_rem:06.3f}",
                "pits": "2P" if is_pit or is_tow else "1P",
                "inPits": is_pit,
                "isTowing": is_tow,
                "finished": (not is_out and d_cfg.get("flagOverride") == "CHECKERED"),
                "hasMeatball": (cls_key == "GTD PRO" and cpos == 6),
                "localCaution": (cls_key == "GTP" and cpos == 7),
                "towTime": round((elapsed % 68.0) + 15.0, 1) if is_tow else 0.0,
                "pitTime": round(pit_cycle_sec if pos == 5 else (elapsed % 31.0) + 6.4, 1) if is_pit else 0.0,
                "stintLaps": 22,
                "badge": badge,
                "ir": ir,
                "isFollowed": (pos == followed_pos),
                "livery": {},
            })

        # Compute combined GT (GTD PRO + GTD) overall demo positions & intervals
        gt_demo = [x for x in drivers if x["classKey"] in ("GTD PRO", "GTD")]
        gt_cum = 0.0
        for gi, gx in enumerate(gt_demo):
            gx["gtPos"] = gi + 1
            gx["gtFL"] = (gi == 0)
            if gx["badge"] == "out":
                gx["gtInt"] = "OUT"
                gx["gtGap"] = "OUT"
                gx["gtIntSec"] = 0.0
            elif gi == 0:
                gx["gtInt"] = "LDR"
                gx["gtGap"] = "LDR"
                gx["gtIntSec"] = 0.0
            else:
                gstep = max(0.145, float(gx.get("classIntSec", 0.35) or 0.35))
                gt_cum += gstep
                gx["gtInt"] = f"-{gstep:.3f}"
                gx["gtGap"] = f"-{gt_cum:.3f}"
                gx["gtIntSec"] = round(gstep, 3)

        classes_out = []
        for ck in ("GTP", "LMP2", "GTD PRO", "GTD"):
            st = IMSA_CLASS_STYLES[ck]
            ldr = next((x for x in drivers if x["classKey"] == ck), None)
            classes_out.append({
                "key": st["key"],
                "name": st["name"],
                "order": st["order"],
                "bar": st["bar"],
                "accent": st["accent"],
                "pillText": st["pillText"],
                "logo": st["logo"],
                "count": class_counts.get(ck, 0),
                "fastestLapText": f"{st['name']} FASTEST LAP: #{ldr['num']} {ldr['name']} — {ldr['best']}" if ldr else "",
            })

        return {
            "connected": False,
            "mode": "DEMO",
            "pitExits": [],
            "classes": classes_out,
            "session": {
                "label": sess_lbl,
                "clockPrimary": clock_pri,
                "lap": lap_num,
                "totalLaps": 60 if sess_type == "LAPS" else 0,
                "timeRemaining": 0,
                "isReplay": False,
                "flagKey": "none",
                "flagText": "",
                "isCaution": False,
                "cameraTab": "ONBOARD",
                "cameraGroupNum": 1,
                "cameraGroups": [
                    {"num": 1, "name": "TV1"}, {"num": 2, "name": "TV2"},
                    {"num": 3, "name": "Cockpit"}, {"num": 4, "name": "Chase"}, {"num": 5, "name": "Chopper"},
                ],
                "fastestLapText": "OVERALL FASTEST LAP: #01 A. GARCIA (GTP) — 1:35.140 (LAP 14)",
            },
            "track": {
                "id": 192,
                "name": "DAYTONA INTERNATIONAL SPEEDWAY",
                "config": "ROAD COURSE",
                "length": "3.56 MI",
                "turns": "12 TURNS",
                "airTemp": "22°C  /  72°F",
                "trackTemp": "33°C  /  91°F",
                "trackState": "HIGH (78%)",
                "wind": "11 KM/H  SE",
                "skiesHumidity": "CLEAR  •  54%",
                "lengthSurface": "3.56 MI  •  DRY",
            },
            "drivers": drivers,
        }

    @staticmethod
    def _clone_snap(snap: Dict[str, Any]) -> Dict[str, Any]:
        return {
            **snap,
            "session": dict(snap["session"]),
            "track": dict(snap["track"]),
            "pitExits": list(snap.get("pitExits") or []),
            "classes": list(snap.get("classes") or []),
        }

    def _safe_read_live(self) -> Dict[str, Any] | None:
        try:
            return self.bridge.read_snapshot()
        except Exception as exc:
            print(f"[EOR] Live telemetry read error: {exc}")
            return None

    def tick_all(self) -> None:
        now = time.time()
        need_live = any(self.directors[s]["sourceMode"] in ("AUTO", "LIVE") for s in VALID_SERIES)
        live = self._safe_read_live() if need_live else None
        for s in VALID_SERIES:
            self._tick_series(s, now, live)

    def tick_series(self, series: str) -> Dict[str, Any]:
        s = self.norm_series(series)
        now = time.time()
        live = self._safe_read_live() if self.directors[s]["sourceMode"] in ("AUTO", "LIVE") else None
        return self._tick_series(s, now, live)

    @staticmethod
    def _imsa_max_pages(cf: str, snap: Dict[str, Any]) -> int:
        classes = snap.get("classes") or []
        drivers = snap.get("drivers") or []
        if cf == "ALL":
            cls_pages = [
                max(1, math.ceil(max(0, c["count"] - 2) / 3))
                for c in classes
                if c.get("count", 0) > 0
            ]
            return math.lcm(*cls_pages) if cls_pages else 1
        if cf in ("PROTO_SPLIT", "GT_SPLIT"):
            wanted = ("GTP", "LMP2") if cf == "PROTO_SPLIT" else ("GTD PRO", "GTD")
            cls_pages = [
                max(1, math.ceil(max(0, c["count"] - 2) / 8))
                for c in classes
                if c.get("key") in wanted and c.get("count", 0) > 0
            ]
            return math.lcm(*cls_pages) if cls_pages else 1
        if cf == "GT_COMBINED":
            cnt = sum(1 for x in drivers if x.get("classKey") in ("GTD PRO", "GTD"))
            return max(1, math.ceil(max(0, cnt - 3) / 17))
        cnt = sum(1 for x in drivers if x.get("classKey") == cf)
        return max(1, math.ceil(max(0, cnt - 3) / 17))

    def _tick_series(self, series: str, now: float, live: Dict[str, Any] | None) -> Dict[str, Any]:
        d = self.directors[series]
        if live is not None and d["sourceMode"] in ("AUTO", "LIVE"):
            snap = self._clone_snap(live)
        elif d["sourceMode"] == "LIVE":
            snap = self._build_waiting_snapshot()
        else:
            snap = self._build_imsa_demo_snapshot() if series == "imsa" else self._build_mx5_demo_snapshot()

        with self.lock:
            d = self.directors[series]
            # Auto-page logic per series
            if series == "imsa":
                max_pages = self._imsa_max_pages(d.get("classFilter", "ALL"), snap)
            else:
                total_drivers = len(snap["drivers"])
                max_pages = max(1, math.ceil(max(0, total_drivers - 3) / 17))

            if d["towerPage"] >= max_pages:
                d["towerPage"] = 0
            if d["autoPage"] and max_pages > 1 and (now - self._last_page_flip[series]) >= max(3, int(d["autoPageSec"])):
                d["towerPage"] = (d["towerPage"] + 1) % max_pages
                self._last_page_flip[series] = now

            # Auto cross-fade Sponsor Card
            if d["sponsorMode"] == "AUTO" and (now - self._last_sponsor_flip[series]) >= 7.0:
                d["sponsorIdx"] = (d["sponsorIdx"] + 1) % 2
                self._last_sponsor_flip[series] = now
            elif d["sponsorMode"] == "SIM":
                d["sponsorIdx"] = 0
            elif d["sponsorMode"] == "PHORM":
                d["sponsorIdx"] = 1

            # Apply director overrides cleanly
            if d["flagOverride"] != "AUTO":
                ov = d["flagOverride"]
                flag_cfg = {
                    "NONE":      ("none", "", False),
                    "YELLOW":    ("yellow", "FULL COURSE CAUTION", True),
                    "WHITE":     ("white", "LAST LAP", False),
                    "CHECKERED": ("checkered", "CHECKERED FLAG", False),
                    "RED":       ("red", "RED FLAG", False),
                }.get(ov, ("none", "", False))
                snap["session"]["flagKey"], snap["session"]["flagText"], snap["session"]["isCaution"] = flag_cfg

            if d["replayOverride"] != "AUTO":
                snap["session"]["isReplay"] = (d["replayOverride"] == "REPLAY")

            if d["camOverride"] != "AUTO":
                snap["session"]["cameraTab"] = d["camOverride"]

            self._manual_pit_exits[series] = [e for e in self._manual_pit_exits[series] if (now - e["ts"]) <= 5.0]
            snap["pitExits"] = list(snap.get("pitExits") or []) + list(self._manual_pit_exits[series])

            payload = {
                "series": series,
                "sim": snap,
                "director": dict(d),
                "standings": self.load_standings(series),
                "ts": round(now, 2),
            }
            self.latest_payloads[series] = payload

        self._broadcast(series, payload)
        return payload

    def _broadcast(self, series: str, payload: Dict[str, Any]) -> None:
        encoded = f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8")
        with self.lock:
            dead = []
            for q in self.clients[series]:
                try:
                    if q.full():
                        q.get_nowait()
                    q.put_nowait(encoded)
                except Exception:
                    dead.append(q)
            for q in dead:
                if q in self.clients[series]:
                    self.clients[series].remove(q)

    def apply_control(self, series: str, body: Dict[str, Any]) -> Dict[str, Any]:
        s = self.norm_series(body.get("series") or series)
        with self.lock:
            d = self.directors[s]
            for k in (
                "sourceMode", "colMode", "towerIcon", "board", "sponsorMode",
                "replayOverride", "flagOverride", "camOverride", "demoSession",
                "seriesTitle", "classPill", "classFilter", "boardClass",
            ):
                if k in body and k in d:
                    d[k] = str(body[k])
                    if k == "classFilter":
                        d["towerPage"] = 0
                        self._last_page_flip[s] = time.time()

            if "towerPage" in body:
                d["towerPage"] = max(0, int(body["towerPage"]))
                self._last_page_flip[s] = time.time()
            if "pageDelta" in body:
                cur_snap = self.latest_payloads[s].get("sim", {})
                if s == "imsa":
                    max_pages = self._imsa_max_pages(d.get("classFilter", "ALL"), cur_snap)
                else:
                    total_drivers = len(cur_snap.get("drivers", []))
                    max_pages = max(1, math.ceil(max(0, total_drivers - 3) / 17))
                d["towerPage"] = (d["towerPage"] + int(body["pageDelta"])) % max_pages
                self._last_page_flip[s] = time.time()
            if "autoPage" in body:
                d["autoPage"] = bool(body["autoPage"])
            if "autoPageSec" in body:
                d["autoPageSec"] = max(3, min(60, int(body["autoPageSec"])))
            if "demoFollowedPos" in body:
                limit = len(DEMO_IMSA_DRIVERS) if s == "imsa" else len(DEMO_MX5_DRIVERS)
                d["demoFollowedPos"] = max(1, min(limit, int(body["demoFollowedPos"])))
            if "widget" in body and "visible" in body:
                wname = str(body["widget"])
                if wname in d["widgets"]:
                    new_val = bool(body["visible"])
                    d["widgets"][wname] = new_val
                    if new_val:
                        if wname == "battleBox":
                            d["widgets"]["driverCard"] = False
                        elif wname == "driverCard":
                            d["widgets"]["battleBox"] = False
                        elif wname == "ticker":
                            d["widgets"]["tower"] = False
                        elif wname == "tower":
                            d["widgets"]["ticker"] = False
            if "toggleWidget" in body:
                wname = str(body["toggleWidget"])
                if wname in d["widgets"]:
                    new_val = not d["widgets"][wname]
                    d["widgets"][wname] = new_val
                    if new_val:
                        if wname == "battleBox":
                            d["widgets"]["driverCard"] = False
                        elif wname == "driverCard":
                            d["widgets"]["battleBox"] = False
                        elif wname == "ticker":
                            d["widgets"]["tower"] = False
                        elif wname == "tower":
                            d["widgets"]["ticker"] = False
            if body.get("cleanFeed"):
                d["board"] = "NONE"
                for k in d["widgets"]:
                    d["widgets"][k] = False
            if "testPitExit" in body:
                count = max(1, min(8, int(body["testPitExit"] or 1)))
                cur_drvs = self.latest_payloads[s].get("sim", {}).get("drivers", [])
                now_t = time.time()
                for i in range(count):
                    if cur_drvs:
                        drv = cur_drvs[(i * 7 + 2) % len(cur_drvs)]
                        num, name, pos, cidx = drv["num"], drv["name"], drv["pos"], drv["carIdx"]
                        cpos = drv.get("classPos", pos)
                        cname = drv.get("className", "MX-5 CUP")
                        ccol = drv.get("classColor", "#E84A10")
                        cacc = drv.get("classAccent", "#E84A10")
                        clogo = drv.get("classLogo", "")
                    else:
                        num, name, pos, cpos, cidx = "95", "A. CLAYBAUGH", i + 3, i + 1, i + 2
                        cname, ccol, cacc, clogo = ("GTD", "#15803d", "#22c55e", "/assets/png/classes/gtd.png") if s == "imsa" else ("MX-5 CUP", "#E84A10", "#E84A10", "")
                    self._manual_pit_exits[s].append({
                        "id": self._next_manual_pit_id,
                        "carIdx": cidx,
                        "num": num,
                        "name": name,
                        "pos": pos,
                        "classPos": cpos,
                        "className": cname,
                        "classColor": ccol,
                        "classAccent": cacc,
                        "classLogo": clogo,
                        "pitTime": round(18.4 + random.uniform(0.0, 18.5), 1),
                        "stopNum": 1 + (i % 2),
                        "stintLaps": 8 + (i * 3),
                        "wasTow": False,
                        "ts": now_t,
                    })
                    self._next_manual_pit_id += 1

        return self.tick_series(s)


STATE = BroadcastState()


class BroadcastRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, obj: Any, status: int = 200) -> None:
        self._send_bytes(json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8", status)

    def _serve_file(self, full_path: str) -> None:
        if not os.path.isfile(full_path):
            self._send_bytes(b"Not Found", "text/plain", 404)
            return
        mime, _ = mimetypes.guess_type(full_path)
        with open(full_path, "rb") as f:
            data = f.read()
        self._send_bytes(data, mime or "application/octet-stream", 200)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)
        series = STATE.norm_series((qs.get("series", ["mx5"])[0]))

        # Series Hub Homepage & Series-Specific Dashboards/Overlays
        if path == "/":
            return self._serve_file(os.path.join(WEB_DIR, "index.html"))
        if path in ("/director", "/mx5/director", "/mx5"):
            return self._serve_file(os.path.join(WEB_DIR, "director.html"))
        if path in ("/overlay", "/mx5/overlay"):
            return self._serve_file(os.path.join(WEB_DIR, "overlay.html"))
        if path in ("/imsa/director", "/imsa"):
            return self._serve_file(os.path.join(WEB_DIR, "imsa_director.html"))
        if path == "/imsa/overlay":
            return self._serve_file(os.path.join(WEB_DIR, "imsa_overlay.html"))

        if path == "/api/status":
            return self._send_json({
                "connected": STATE.bridge.is_connected,
                "series": list(VALID_SERIES),
                "dataDir": DATA_DIR,
                "frozen": IS_FROZEN,
                "port": PORT,
            })

        if path == "/api/open_data_folder":
            try:
                ensure_runtime_data()
                if hasattr(os, "startfile"):
                    os.startfile(DATA_DIR)
                return self._send_json({"ok": True, "path": DATA_DIR})
            except Exception as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/state":
            return self._send_json(STATE.latest_payloads.get(series) or STATE.tick_series(series))

        if path.startswith("/api/track_map/") and path.endswith(".json"):
            tid_str = path[len("/api/track_map/"):-5].strip()
            if tid_str.isdigit() and int(tid_str) > 0:
                by_id_dir = os.path.join(TRACKS_DIR, "by-id")
                os.makedirs(by_id_dir, exist_ok=True)
                local_file = os.path.join(by_id_dir, f"{tid_str}.json")
                if not os.path.isfile(local_file):
                    remote_url = f"https://raw.githubusercontent.com/tariknz/irdashies/main/src/frontend/domain/track/tracks/by-id/{tid_str}.json"
                    try:
                        req = urllib.request.Request(remote_url, headers={"User-Agent": "EOR-Broadcast-App"})
                        with urllib.request.urlopen(req, timeout=8) as r:
                            raw = r.read()
                        if raw and raw.lstrip().startswith(b"{"):
                            with open(local_file, "wb") as f:
                                f.write(raw)
                    except Exception:
                        pass
                if os.path.isfile(local_file):
                    with open(local_file, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.end_headers()
                    self.wfile.write(data)
                    return
            return self._send_bytes(b"{}", "application/json", 404)

        # Stream Deck GET shortcut: /api/control?series=imsa&classFilter=GTP
        if path == "/api/control":
            flat = {k: v[0] for k, v in qs.items() if v}
            for bkey in ("autoPage", "visible", "cleanFeed"):
                if bkey in flat:
                    flat[bkey] = flat[bkey].lower() in ("1", "true", "yes", "on")
            return self._send_json(STATE.apply_control(series, flat))

        if path == "/api/stream":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            q: queue.Queue = queue.Queue(maxsize=4)
            with STATE.lock:
                STATE.clients[series].append(q)
                initial = STATE.latest_payloads.get(series)
            try:
                if initial:
                    self.wfile.write(f"data: {json.dumps(initial, separators=(',', ':'))}\n\n".encode("utf-8"))
                    self.wfile.flush()
                while True:
                    try:
                        chunk = q.get(timeout=5.0)
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                with STATE.lock:
                    if q in STATE.clients[series]:
                        STATE.clients[series].remove(q)
            return

        # Static assets
        if path.startswith("/assets/"):
            rel = os.path.normpath(urllib.parse.unquote(path[len("/assets/"):])).lstrip("\\/")
            full = os.path.abspath(os.path.join(ASSETS_DIR, rel))
            if full.startswith(os.path.abspath(ASSETS_DIR)):
                return self._serve_file(full)
        if path.startswith("/tracks/"):
            rel = os.path.normpath(urllib.parse.unquote(path[len("/tracks/"):])).lstrip("\\/")
            full = os.path.abspath(os.path.join(TRACKS_DIR, rel))
            if full.startswith(os.path.abspath(TRACKS_DIR)):
                return self._serve_file(full)

        self._send_bytes(b"Not Found", "text/plain", 404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}
        series = STATE.norm_series(body.get("series") or (qs.get("series", ["mx5"])[0]))

        if parsed.path == "/api/control":
            return self._send_json(STATE.apply_control(series, body))

        if parsed.path == "/api/camera":
            car_num = str(body.get("carNum", "")).strip()
            pos = int(body.get("pos", 0) or 0)
            cam_group = int(body.get("camGroup", 0) or 0)

            if pos > 0:
                with STATE.lock:
                    STATE.directors[series]["demoFollowedPos"] = pos

            sent = False
            if STATE.bridge.is_connected:
                if car_num:
                    sent = send_broadcast_msg(BROADCAST_CAM_SWITCH_NUM, pad_car_num(car_num), cam_group, 0)
                elif pos > 0:
                    sent = send_broadcast_msg(BROADCAST_CAM_SWITCH_POS, pos, cam_group, 0)

            STATE.tick_series(series)
            return self._send_json({"ok": True, "sentToIRacing": sent})

        self._send_bytes(b"Not Found", "text/plain", 404)


def telemetry_loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            STATE.tick_all()
        except Exception as exc:
            print(f"[EOR] Telemetry tick error: {exc}")
        stop_event.wait(0.10)


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def start_background_server(
    host: str = "127.0.0.1",
    port: int = PORT,
) -> Tuple[QuietThreadingHTTPServer, threading.Event, threading.Thread, threading.Thread]:
    """Start telemetry worker and local OBS HTTP server on daemon threads."""
    global PORT
    ensure_runtime_data()
    PORT = port
    stop_event = threading.Event()
    telemetry_thread = threading.Thread(target=telemetry_loop, args=(stop_event,), daemon=True)
    telemetry_thread.start()

    server = QuietThreadingHTTPServer((host, port), BroadcastRequestHandler)
    http_thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.25},
        daemon=True,
    )
    http_thread.start()
    return server, stop_event, telemetry_thread, http_thread


def stop_background_server(
    server: QuietThreadingHTTPServer | None,
    stop_event: threading.Event | None,
) -> None:
    """Cleanly stop telemetry loop, release port, and close iRacing shared memory."""
    if stop_event is not None:
        stop_event.set()
    if server is not None:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass
    STATE.bridge.close()


def main() -> None:
    ensure_runtime_data()

    stop_event = threading.Event()
    worker = threading.Thread(target=telemetry_loop, args=(stop_event,), daemon=True)
    worker.start()

    server = QuietThreadingHTTPServer(("127.0.0.1", PORT), BroadcastRequestHandler)
    print("=========================================================================")
    print("  ELBOWS OUT RACING — MULTI-SERIES BROADCAST OVERLAY SERVER")
    print("=========================================================================")
    print(f"  Broadcast Hub Homepage         : http://127.0.0.1:{PORT}/")
    print(f"  MX-5 Director / OBS Overlay    : /mx5/director  |  /mx5/overlay")
    print(f"  IMSA Director / OBS Overlay    : /imsa/director |  /imsa/overlay")
    print("  Press Ctrl+C to stop.")
    print("=========================================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down EOR Broadcast Server...")
    finally:
        stop_event.set()
        server.server_close()
        STATE.bridge.close()


if __name__ == "__main__":
    main()
