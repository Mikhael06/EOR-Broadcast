"""
Pure-Python 3.13 iRacing Local Telemetry SDK (iRSDK) Shared-Memory Reader
& Camera Broadcast Controller — zero third-party packages required.

Reads live 60 Hz telemetry directly from Windows Shared Memory
(Local\\IRSDKMemMapFileName), parses iRacing's YAML SessionInfo, samples
custom iRSidekick Livery .tga paint colors from Documents\\iRacing\\paint,
and sends official IRSDK_BROADCASTMSG camera/replay commands to iRacing.
"""

from __future__ import annotations

import ctypes
import math
import mmap
import os
import re
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

MEMMAP_NAME = "Local\\IRSDKMemMapFileName"
MEMMAP_SIZE = 1164 * 1024  # Safe upper bound; iRacing shared map is ~1MB

# irsdk_VarType enum
VAR_TYPE_FMT = {
    0: ("c", 1),  # char
    1: ("?", 1),  # bool
    2: ("i", 4),  # int
    3: ("I", 4),  # bitfield (uint32)
    4: ("f", 4),  # float
    5: ("d", 8),  # double
}

# irsdk_Flags bitmask constants
FLAG_CHECKERED      = 0x00000001
FLAG_WHITE          = 0x00000002
FLAG_GREEN          = 0x00000004
FLAG_YELLOW         = 0x00000008
FLAG_RED            = 0x00000010
FLAG_BLUE           = 0x00000020
FLAG_DEBRIS         = 0x00000040
FLAG_CROSSED        = 0x00000080
FLAG_YELLOW_WAVING  = 0x00000100
FLAG_ONE_LAP_GREEN  = 0x00000200
FLAG_GREEN_HELD     = 0x00000400
FLAG_CAUTION        = 0x00004000
FLAG_CAUTION_WAVING = 0x00008000
FLAG_BLACK          = 0x00010000
FLAG_DISQUALIFY     = 0x00020000
FLAG_REPAIR         = 0x00100000  # Meatball flag (mandatory repairs)

# irsdk_BroadcastMsg constants
BROADCAST_CAM_SWITCH_POS   = 0
BROADCAST_CAM_SWITCH_NUM   = 1
BROADCAST_CAM_SET_STATE    = 2
BROADCAST_REPLAY_PLAY_SPD  = 3
BROADCAST_REPLAY_SEARCH    = 6

# Windows API helpers for IRSDK_BROADCASTMSG & OpenFileMapping check
_IS_WINDOWS = os.name == "nt"
if _IS_WINDOWS:
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _FILE_MAP_READ = 0x0004
    _HWND_BROADCAST = 0xFFFF
    _IRSDK_BROADCAST_ID = _user32.RegisterWindowMessageW("IRSDK_BROADCASTMSG")
else:
    _IRSDK_BROADCAST_ID = 0


def _memmap_exists() -> bool:
    """Check if iRacing's shared memory exists without creating an empty map."""
    if not _IS_WINDOWS:
        return False
    handle = _kernel32.OpenFileMappingW(_FILE_MAP_READ, False, MEMMAP_NAME)
    if handle:
        _kernel32.CloseHandle(handle)
        return True
    return False


def pad_car_num(car_num_str: str) -> int:
    """Encode iRacing car number string (including leading zeros) for CamSwitchNum."""
    s = (car_num_str or "").strip()
    if not s:
        return 0
    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return 0
    num = int(digits)
    leading_zeros = len(digits) - len(str(num))
    if digits == "0" * len(digits):
        leading_zeros = len(digits) - 1
    if leading_zeros > 0:
        return num + (leading_zeros * 1000)
    return num


def send_broadcast_msg(msg: int, var1: int = 0, var2: int = 0, var3: int = 0) -> bool:
    """Send an official IRSDK_BROADCASTMSG to iRacing."""
    if not _IS_WINDOWS or not _IRSDK_BROADCAST_ID:
        return False
    wparam = (msg & 0xFFFF) | ((var1 & 0xFFFF) << 16)
    lparam = (var2 & 0xFFFF) | ((var3 & 0xFFFF) << 16)
    return bool(_user32.SendNotifyMessageW(_HWND_BROADCAST, _IRSDK_BROADCAST_ID, wparam, lparam))


def parse_simple_yaml(text: str) -> Dict[str, Any]:
    """
    Lightweight stdlib parser tailored for iRacing's SessionInfo YAML structure
    (WeekendInfo, SessionInfo.Sessions, CameraInfo.Groups, DriverInfo.Drivers).
    Handles iRacing's exact zero-extra-indent list syntax where '- CarIdx:' aligns
    at the same indentation level as 'Drivers:'.
    """
    root: Dict[str, Any] = {}
    # Stack entries: (indent, container, is_list_item_dict)
    stack: List[Tuple[int, Any, bool]] = [(-1, root, False)]

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        is_dash = stripped.startswith("- ")

        if is_dash:
            while len(stack) > 1 and (
                indent < stack[-1][0]
                or (indent == stack[-1][0] and stack[-1][2])
            ):
                stack.pop()
        else:
            while len(stack) > 1 and indent <= stack[-1][0]:
                stack.pop()

        parent = stack[-1][1]

        if is_dash:
            rest = stripped[2:].strip()
            if not isinstance(parent, list):
                if len(stack) >= 2 and isinstance(stack[-2][1], dict):
                    gp = stack[-2][1]
                    for k in list(gp.keys())[::-1]:
                        if gp[k] is parent:
                            new_list: List[Any] = []
                            gp[k] = new_list
                            stack[-1] = (stack[-1][0], new_list, False)
                            parent = new_list
                            break
            if isinstance(parent, list):
                if ":" in rest:
                    k, v = rest.split(":", 1)
                    item: Dict[str, Any] = {k.strip(): _clean_yaml_val(v)}
                    parent.append(item)
                    stack.append((indent, item, True))
                else:
                    parent.append(_clean_yaml_val(rest))
            continue

        if ":" in stripped:
            k, v = stripped.split(":", 1)
            key = k.strip()
            val_str = v.strip()
            if isinstance(parent, dict):
                if val_str == "":
                    child: Dict[str, Any] = {}
                    parent[key] = child
                    stack.append((indent, child, False))
                else:
                    parent[key] = _clean_yaml_val(val_str)

    return root


def _clean_yaml_val(v: str) -> Any:
    s = v.strip()
    if (len(s) >= 2) and ((s[0] == "'" and s[-1] == "'") or (s[0] == '"' and s[-1] == '"')):
        return s[1:-1]
    if re.fullmatch(r"-?\d+", s):
        try:
            return int(s)
        except ValueError:
            return s
    if re.fullmatch(r"-?\d+\.\d+", s):
        try:
            return float(s)
        except ValueError:
            return s
    return s


def sample_tga_livery_colors(tga_path: str) -> Optional[Tuple[str, str]]:
    """
    Samples primary & accent colors from an iRSidekick Livery .tga car paint file
    (supports uncompressed 24/32-bit TGA and RLE-compressed type 10 TGA).
    Returns (primary_hex, accent_hex) or None if unreadable.
    """
    if not tga_path or not os.path.isfile(tga_path):
        return None
    try:
        with open(tga_path, "rb") as f:
            hdr = f.read(18)
            if len(hdr) < 18:
                return None
            id_len, color_map_type, img_type = hdr[0], hdr[1], hdr[2]
            width, height = struct.unpack_from("<HH", hdr, 12)
            bpp = hdr[16]
            if width <= 0 or height <= 0 or bpp not in (24, 32):
                return None
            if color_map_type != 0 or img_type not in (2, 10):
                return None
            f.seek(18 + id_len)
            bps = bpp // 8
            total_pixels = width * height
            step = max(1, total_pixels // 2500)

            buckets: Dict[Tuple[int, int, int], int] = {}
            sat_buckets: Dict[Tuple[int, int, int], int] = {}

            if img_type == 2:
                # Uncompressed: sample sparsely using seek for instant speed
                data = f.read(total_pixels * bps)
                for p in range(0, min(total_pixels, len(data) // bps), step):
                    off = p * bps
                    b, g, r = data[off], data[off + 1], data[off + 2]
                    _tally_pixel(r, g, b, buckets, sat_buckets)
            else:
                # Type 10 RLE: decode packets sparsely
                raw = f.read()
                pos = 0
                px = 0
                raw_len = len(raw)
                while px < total_pixels and pos < raw_len:
                    pkt = raw[pos]
                    pos += 1
                    cnt = (pkt & 0x7F) + 1
                    if pkt & 0x80:
                        if pos + bps > raw_len:
                            break
                        b, g, r = raw[pos], raw[pos + 1], raw[pos + 2]
                        pos += bps
                        weight = max(1, cnt // step)
                        _tally_pixel(r, g, b, buckets, sat_buckets, weight)
                        px += cnt
                    else:
                        for i in range(cnt):
                            if pos + bps > raw_len:
                                break
                            if (px + i) % step == 0:
                                b, g, r = raw[pos], raw[pos + 1], raw[pos + 2]
                                _tally_pixel(r, g, b, buckets, sat_buckets)
                            pos += bps
                        px += cnt

            if not buckets:
                return None

            primary_q = max(buckets.items(), key=lambda kv: kv[1])[0]
            primary_hex = f"#{primary_q[0]:02x}{primary_q[1]:02x}{primary_q[2]:02x}"

            accent_hex = "#E84A10"
            if sat_buckets:
                # Pick most frequent saturated color distinct from primary
                for col, _ in sorted(sat_buckets.items(), key=lambda kv: kv[1], reverse=True):
                    dist = abs(col[0] - primary_q[0]) + abs(col[1] - primary_q[1]) + abs(col[2] - primary_q[2])
                    if dist > 90:
                        accent_hex = f"#{col[0]:02x}{col[1]:02x}{col[2]:02x}"
                        break
            return (primary_hex, accent_hex)
    except Exception:
        return None


def _tally_pixel(r: int, g: int, b: int, buckets: dict, sat_buckets: dict, weight: int = 1) -> None:
    # Quantize to 24-step color bins to cluster solid paint areas
    qr = min(255, (r // 24) * 24 + 12)
    qg = min(255, (g // 24) * 24 + 12)
    qb = min(255, (b // 24) * 24 + 12)
    key = (qr, qg, qb)
    buckets[key] = buckets.get(key, 0) + weight
    spread = max(r, g, b) - min(r, g, b)
    if spread > 55 and max(r, g, b) > 70:
        sat_buckets[key] = sat_buckets.get(key, 0) + weight


def parse_design_colors(design_str: str) -> Tuple[str, str]:
    """Parse iRacing CarDesignStr ('1,ff5a1f,111111,ffffff;000000') -> (primary, accent)."""
    if not design_str or not isinstance(design_str, str):
        return ("#1f242c", "#E84A10")
    main_part = design_str.split(";", 1)[0]
    parts = [p.strip() for p in main_part.split(",")]
    colors = []
    for p in parts[1:]:
        h = p.lstrip("#")
        if len(h) == 6 and all(c in "0123456789abcdefABCDEF" for c in h):
            colors.append("#" + h)
    if len(colors) >= 2:
        return (colors[0], colors[1])
    if len(colors) == 1:
        return (colors[0], "#E84A10")
    return ("#1f242c", "#E84A10")


_NAME_CLASS_TAG_RE = re.compile(r"^\s*\(([^)]+)\)\s*")


def extract_name_class_tag(raw_name: str) -> Tuple[str, str]:
    """
    Extract leading '(CLASS)' tag from driver name (e.g. '(PRO) M. Bowman' -> ('PRO', 'M. Bowman')).
    Returns (tag_upper, cleaned_name).
    """
    s = str(raw_name or "").strip()
    m = _NAME_CLASS_TAG_RE.match(s)
    if not m:
        return ("", s)
    tag = m.group(1).strip().upper()
    cleaned = s[m.end():].strip()
    return (tag, cleaned)


def format_driver_name(raw_name: str) -> str:
    """Strip any '(CLASS)' tag and format 'Andrew Claybaugh' / 'M. Bowman' -> 'A. CLAYBAUGH' / 'M. BOWMAN'."""
    if not raw_name:
        return ""
    _, stripped = extract_name_class_tag(raw_name)
    s = re.sub(r"\d+$", "", stripped).strip()
    parts = [p for p in s.split() if p]
    if not parts:
        return ""
    suffixes = {"JR", "JR.", "SR", "SR.", "II", "III", "IV"}
    last = parts[-1]
    if len(parts) >= 3 and last.upper() in suffixes:
        last = parts[-2]
    if len(parts) == 1:
        out = parts[0].upper()
    else:
        first_ch = re.sub(r"[^A-Za-z0-9]", "", parts[0])
        if first_ch:
            out = f"{first_ch[0].upper()}. {last.upper()}"
        else:
            out = last.upper()
    return out if len(out) <= 18 else out[:17] + "."


def format_lap_time(seconds: float) -> str:
    if not seconds or seconds <= 0 or math.isnan(seconds) or math.isinf(seconds):
        return "--.---"
    mins = int(seconds // 60)
    rem = seconds - mins * 60
    if mins > 0:
        return f"{mins}:{rem:06.3f}"
    return f"{rem:.3f}"


def format_clock(seconds: float) -> str:
    if not seconds or seconds <= 0 or math.isnan(seconds) or math.isinf(seconds):
        return "00:00"
    total = int(seconds)
    hrs = total // 3600
    mins = (total % 3600) // 60
    secs = total % 60
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def rad_to_compass(rad: float) -> str:
    compass = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    deg = (math.degrees(rad) % 360.0 + 360.0) % 360.0
    return compass[int(round(deg / 45.0)) % 8]


_MFG_KEYWORDS = [
    ("porsche", "porsche.png"),
    ("ferrari", "ferrari.png"),
    ("cadillac", "cadillac.png"),
    ("acura", "acura.png"),
    ("bmw", "bmw.png"),
    ("lamborghini", "lamborghini.png"),
    ("lambo", "lamborghini.png"),
    ("temerario", "lamborghini.png"),
    ("huracan", "lamborghini.png"),
    ("sc63", "lamborghini.png"),
    ("aston", "astonmartin.png"),
    ("valkyrie", "astonmartin.png"),
    ("vantage", "astonmartin.png"),
    ("amvalkyrie", "astonmartin.png"),
    ("amvantage", "astonmartin.png"),
    ("dallara", "dallara.png"),
    ("p217", "dallara.png"),
    ("corvette", "corvette.png"),
    ("c8r", "corvette.png"),
    ("chevy", "chevrolet.png"),
    ("chevrolet", "chevrolet.png"),
    ("ford", "ford.png"),
    ("mustang", "ford.png"),
    ("mercedes", "mercedes.png"),
    ("amg", "mercedes.png"),
    ("mclaren", "mclaren.png"),
    ("audi", "audi.png"),
    ("mazda", "mazda.png"),
    ("mx5", "mazda.png"),
    ("toyota", "toyota.png"),
    ("honda", "honda.png"),
    ("hyundai", "hyundai.png"),
    ("nissan", "nissan.png"),
    ("subaru", "subaru.png"),
    ("lotus", "lotus.png"),
    ("renault", "renault.png"),
    ("volkswagen", "volkswagen.png"),
    ("vw", "volkswagen.png"),
]


def resolve_mfg_logo(car_path: str, car_name: str = "") -> str:
    hay = f"{car_path or ''} {car_name or ''}".lower()
    for kw, fn in _MFG_KEYWORDS:
        if kw in hay:
            return f"/assets/png/manufacturers/{fn}"
    return ""


def _parse_iracing_color(raw_color: Any, fallback: str = "#E84A10") -> str:
    s = str(raw_color or "").strip().lower()
    if s.startswith("0x"):
        h = s[2:].zfill(6)[-6:]
        if all(c in "0123456789abcdef" for c in h) and h not in ("000000", "ffffff"):
            return f"#{h}"
    if s.startswith("#") and len(s) == 7:
        return s
    return fallback


def resolve_class_meta(
    class_id: int,
    class_short: str,
    class_color_raw: Any,
    car_path: str,
    car_name: str,
    rel_speed: int,
    name_tag: str = "",
) -> Dict[str, Any]:
    """
    Resolve canonical 4-class IMSA metadata (GTP, LMP2, GTD PRO, GTD) or custom league class
    from driver '(CLASS)' name tag first, then iRSDK DriverInfo fields.
    """
    tag = str(name_tag or "").strip().upper()
    raw_lbl = str(class_short or "").strip().upper()
    hay = f"{raw_lbl} {car_path or ''} {car_name or ''}".upper()

    # 1. Explicit driver '(CLASS)' prefix tag takes highest priority (splits GTD vs GTD PRO cleanly!)
    if tag:
        if tag in ("GTP", "LMDH", "LMH", "HYP", "HYPERCAR"):
            return {"key": "GTP", "name": "GTP", "order": 0, "bar": "#141418", "accent": "#e4e4e7", "pillText": "#0b0b0d", "logo": "/assets/png/classes/gtp.png"}
        if tag in ("LMP2", "P2"):
            return {"key": "LMP2", "name": "LMP2", "order": 1, "bar": "#1d4ed8", "accent": "#3b82f6", "pillText": "#1d4ed8", "logo": "/assets/png/classes/lmp2.png"}
        if tag in ("PRO", "GTD PRO", "GTDPRO", "GTD-PRO", "GT3 PRO", "GT3PRO"):
            return {"key": "GTD PRO", "name": "GTD PRO", "order": 2, "bar": "#dc2626", "accent": "#ef4444", "pillText": "#dc2626", "logo": "/assets/png/classes/gtd_pro.png"}
        if tag in ("GTD", "GTD AM", "GTDAM", "AM", "GT3"):
            return {"key": "GTD", "name": "GTD", "order": 3, "bar": "#15803d", "accent": "#22c55e", "pillText": "#15803d", "logo": "/assets/png/classes/gtd.png"}

    # 2. Fallback to iRSDK CarClassID / CarClassShortName / CarPath
    if (
        class_id == 4029
        or "GTP" in hay
        or "LMDH" in hay
        or "LMH" in hay
        or "HYPERCAR" in hay
        or any(k in hay for k in ("CADILLACV", "PORSCHE963", "BMWMHYBRID", "ACURAARX", "FERRARI499", "VALKYRIE", "SC63"))
    ):
        return {"key": "GTP", "name": "GTP", "order": 0, "bar": "#141418", "accent": "#e4e4e7", "pillText": "#0b0b0d", "logo": "/assets/png/classes/gtp.png"}
    if class_id == 2523 or "LMP2" in hay or "P217" in hay:
        return {"key": "LMP2", "name": "LMP2", "order": 1, "bar": "#1d4ed8", "accent": "#3b82f6", "pillText": "#1d4ed8", "logo": "/assets/png/classes/lmp2.png"}
    if "GTD PRO" in raw_lbl or "GTDPRO" in raw_lbl or "GTD-PRO" in raw_lbl or "GT3 PRO" in raw_lbl or raw_lbl == "PRO":
        return {"key": "GTD PRO", "name": "GTD PRO", "order": 2, "bar": "#dc2626", "accent": "#ef4444", "pillText": "#dc2626", "logo": "/assets/png/classes/gtd_pro.png"}
    if "GTD" in raw_lbl or "GT3" in hay or "GTE" in hay:
        return {"key": "GTD", "name": "GTD", "order": 3, "bar": "#15803d", "accent": "#22c55e", "pillText": "#15803d", "logo": "/assets/png/classes/gtd.png"}

    # Fallback for custom league class names
    col = _parse_iracing_color(class_color_raw, "#E84A10")
    lbl = raw_lbl or ("MX-5 CUP" if "MX5" in hay else f"CLASS {class_id}")
    return {"key": lbl, "name": lbl, "order": 10 - min(9, max(0, rel_speed // 15)), "bar": col, "accent": col, "pillText": col, "logo": ""}


class IRacingTelemetryBridge:
    """
    Maintains a resilient live connection to iRacing's local shared memory and
    produces clean JSON-ready broadcast snapshots at up to 20 Hz.
    """

    def __init__(self, car_renders_dir: str = "", paints_dir: str = "", pictures_dir: str = ""):
        self._mm: Optional[mmap.mmap] = None
        self._connected: bool = False
        self._last_yaml_update: int = -1
        self._session_yaml: Dict[str, Any] = {}
        self._var_headers: Dict[str, Tuple[int, int, int]] = {}  # name -> (type, offset, count)
        self._car_renders_dir = car_renders_dir
        self._paints_dir = paints_dir or os.path.join(os.path.expanduser("~"), "Documents", "iRacing", "paint")
        self._pictures_dir = pictures_dir or os.path.join(os.path.expanduser("~"), "Pictures", "iRacing")
        self._pictures_scan_ts: float = 0.0
        self._pictures_index: Dict[Tuple[int, str], Tuple[str, int]] = {}
        self._livery_cache: Dict[Tuple[int, int], Tuple[str, str]] = {}
        self._pit_enter_time: Dict[int, float] = {}
        self._pit_stop_count: Dict[int, int] = {}
        self._pit_stint_start_lap: Dict[int, int] = {}
        self._was_in_pits: Dict[int, bool] = {}
        self._was_on_track: Dict[int, bool] = {}
        self._last_surface: Dict[int, int] = {}
        self._last_dist: Dict[int, float] = {}
        self._vel_ref: Dict[int, Tuple[float, float]] = {}  # cidx -> (sess_time, progress)
        self._caution_hold_until: Dict[int, float] = {}
        self._is_towing: Dict[int, bool] = {}
        self._tow_start_time: Dict[int, float] = {}
        self._finished_cars: set = set()
        self._seen_positive_time_rem: bool = False
        self._time_expired_leader_comp: Optional[int] = None
        self._pit_exit_events: List[Dict[str, Any]] = []
        self._next_pit_event_id: int = 1
        self._start_pos_map: Dict[int, int] = {}
        self._qual_time_map: Dict[int, float] = {}
        self._last_session_num: int = -1
        self._lock = threading.Lock()

    @property
    def is_connected(self) -> bool:
        return self._connected

    def close(self) -> None:
        if self._mm is not None:
            try:
                self._mm.close()
            except Exception:
                pass
            self._mm = None
        self._connected = False
        self._last_yaml_update = -1
        self._var_headers.clear()

    def _try_connect(self) -> bool:
        if not _memmap_exists():
            self.close()
            return False
        if self._mm is None:
            try:
                self._mm = mmap.mmap(-1, MEMMAP_SIZE, tagname=MEMMAP_NAME, access=mmap.ACCESS_READ)
            except Exception:
                self.close()
                return False

        ver, status, tick_rate, si_upd, si_len, si_off, num_vars, vh_off, num_buf, buf_len = (
            struct.unpack_from("<10i", self._mm, 0)
        )
        if ver != 2 or not (status & 1) or num_vars <= 0 or num_buf <= 0:
            self._connected = False
            return False

        self._connected = True
        if not self._var_headers or len(self._var_headers) != num_vars:
            self._parse_var_headers(num_vars, vh_off)

        if si_upd != self._last_yaml_update and si_len > 0:
            raw_yaml = self._mm[si_off : si_off + si_len].split(b"\x00", 1)[0].decode("latin-1", errors="ignore")
            self._session_yaml = parse_simple_yaml(raw_yaml)
            self._last_yaml_update = si_upd
            self._refresh_grid_map()

        return True

    def _parse_var_headers(self, num_vars: int, vh_off: int) -> None:
        headers: Dict[str, Tuple[int, int, int]] = {}
        for i in range(num_vars):
            base = vh_off + i * 144
            vtype, voff, vcnt = struct.unpack_from("<3i", self._mm, base)
            raw_name = self._mm[base + 16 : base + 48].split(b"\x00", 1)[0].decode("latin-1", errors="ignore")
            if raw_name:
                headers[raw_name] = (vtype, voff, vcnt)
        self._var_headers = headers

    def _latest_buf_offset(self) -> Optional[int]:
        if self._mm is None:
            return None
        num_buf = struct.unpack_from("<i", self._mm, 32)[0]
        best_tick = -1
        best_off = None
        for i in range(min(num_buf, 4)):
            tick, boff = struct.unpack_from("<2i", self._mm, 48 + i * 16)
            if tick > best_tick and boff > 0:
                best_tick = tick
                best_off = boff
        return best_off

    def _read_var(self, name: str, buf_off: int, default: Any = None) -> Any:
        info = self._var_headers.get(name)
        if not info or self._mm is None:
            return default
        vtype, voff, vcnt = info
        fmt_info = VAR_TYPE_FMT.get(vtype)
        if not fmt_info:
            return default
        ch, _ = fmt_info
        try:
            if vcnt == 1:
                return struct.unpack_from("<" + ch, self._mm, buf_off + voff)[0]
            return list(struct.unpack_from(f"<{vcnt}{ch}", self._mm, buf_off + voff))
        except Exception:
            return default

    def _refresh_grid_map(self) -> None:
        """
        Populate true race starting grid positions and qualifying times.
        Priority:
          1. QualifyResultsInfo.Results (iRacing's authoritative Race Starting Grid, 0-based Position)
          2. Any Qualifying session's ResultsPositions in SessionInfo.Sessions (1-based Position)
        Never overwrites with mid-race or final Race ResultsPositions!
        """
        new_grid: Dict[int, int] = {}
        new_qtime: Dict[int, float] = {}

        # 1. Authoritative Race Starting Grid (QualifyResultsInfo.Results)
        qri = self._session_yaml.get("QualifyResultsInfo", {})
        q_results = qri.get("Results", []) if isinstance(qri, dict) else []
        if isinstance(q_results, list) and q_results:
            valid_entries = [e for e in q_results if isinstance(e, dict) and "CarIdx" in e]
            if valid_entries:
                raw_positions = [int(e.get("Position", i)) for i, e in enumerate(valid_entries)]
                base_offset = 1 if min(raw_positions) == 0 else 0
                for idx, entry in enumerate(valid_entries):
                    cidx = int(entry["CarIdx"])
                    gpos = int(entry.get("Position", idx)) + base_offset
                    if cidx >= 0 and gpos > 0:
                        new_grid[cidx] = gpos
                    ft = float(entry.get("FastestTime", -1.0) or -1.0)
                    if cidx >= 0 and ft > 0:
                        new_qtime[cidx] = ft

        # 2. Fallback / supplement from Qualifying session ResultsPositions
        sessions = self._session_yaml.get("SessionInfo", {}).get("Sessions", [])
        if isinstance(sessions, list):
            for sess in sessions:
                if not isinstance(sess, dict):
                    continue
                stype = f"{sess.get('SessionType', '')} {sess.get('SessionName', '')}".lower()
                if "qual" in stype:
                    pos_list = sess.get("ResultsPositions", [])
                    if isinstance(pos_list, list) and pos_list:
                        for idx, entry in enumerate(pos_list):
                            if isinstance(entry, dict) and "CarIdx" in entry:
                                cidx = int(entry["CarIdx"])
                                if cidx < 0:
                                    continue
                                if cidx not in new_grid:
                                    qpos = int(entry.get("Position", idx + 1) or (idx + 1))
                                    if qpos > 0:
                                        new_grid[cidx] = qpos
                                if cidx not in new_qtime:
                                    ft = float(entry.get("FastestTime", -1.0) or -1.0)
                                    if ft > 0:
                                        new_qtime[cidx] = ft

        if new_grid:
            self._start_pos_map = new_grid
        if new_qtime:
            self._qual_time_map = new_qtime

    def _refresh_pictures_index(self) -> None:
        now = time.time()
        if (now - self._pictures_scan_ts) < 3.0:
            return
        self._pictures_scan_ts = now
        idx: Dict[Tuple[int, str], Tuple[str, int]] = {}
        if not self._pictures_dir or not os.path.isdir(self._pictures_dir):
            self._pictures_index = idx
            return
        for root, _dirs, files in os.walk(self._pictures_dir):
            for fn in files:
                low = fn.lower()
                if not low.endswith(".png"):
                    continue
                stem = fn[:-4]
                if stem.lower().endswith(("_helmet", "_suit", ".helmet", ".suit")):
                    continue
                m = re.search(r"(?:^|[._\-\s])(\d{3,9})[._\-\s]+(.+)$", stem)
                if not m:
                    continue
                cid = int(m.group(1))
                car_norm = re.sub(r"[^a-z0-9]+", "", m.group(2).lower())
                full = os.path.join(root, fn)
                try:
                    mt = int(os.path.getmtime(full))
                except OSError:
                    mt = 0
                prev = idx.get((cid, car_norm))
                if prev is None or mt > prev[1]:
                    idx[(cid, car_norm)] = (full, mt)
        self._pictures_index = idx

    def _get_livery_info(self, cust_id: int, car_path: str, car_num: str, design_str: str) -> Dict[str, Any]:
        import urllib.parse

        # 1. Check live iRSidekick Livery 3D PNG in Pictures\iRacing (auto-refreshes every 3s!)
        pic_mtime = 0
        has_sidekick_png = False
        if cust_id > 0:
            self._refresh_pictures_index()
            car_norm = re.sub(r"[^a-z0-9]+", "", (car_path or "mx5 mx52016").lower())
            hit = self._pictures_index.get((cust_id, car_norm))
            if hit:
                has_sidekick_png = True
                pic_mtime = hit[1]

        # 2. Check custom manual PNG in data/car_renders/
        manual_mtime = 0
        if not has_sidekick_png and self._car_renders_dir and os.path.isdir(self._car_renders_dir):
            for fname in (f"{cust_id}.png", f"car_{cust_id}.png", f"num_{car_num}.png"):
                if fname in ("0.png", "car_0.png", "num_.png"):
                    continue
                full = os.path.join(self._car_renders_dir, fname)
                if os.path.isfile(full):
                    try:
                        manual_mtime = int(os.path.getmtime(full))
                    except OSError:
                        manual_mtime = 1
                    break

        # 3. Check live iRSidekick Livery .tga file mtime
        tga_mtime = 0
        tga_file = ""
        if cust_id > 0 and os.path.isdir(self._paints_dir):
            cdir = os.path.join(self._paints_dir, car_path or "mx5 mx52016")
            for fname in (f"car_num_{cust_id}.tga", f"car_{cust_id}.tga"):
                cand = os.path.join(cdir, fname)
                if os.path.isfile(cand):
                    tga_file = cand
                    try:
                        tga_mtime = int(os.path.getmtime(cand))
                    except OSError:
                        tga_mtime = 0
                    break

        cache_key = (cust_id, tga_mtime)
        if cust_id > 0 and cache_key not in self._livery_cache:
            sampled = sample_tga_livery_colors(tga_file) if tga_file else None
            self._livery_cache[cache_key] = sampled or parse_design_colors(design_str)

        primary, accent = self._livery_cache.get(cache_key, parse_design_colors(design_str))
        version_sig = f"p{pic_mtime}_m{manual_mtime}_t{tga_mtime}"
        qs = urllib.parse.urlencode({
            "custId": cust_id,
            "carPath": car_path or "mx5 mx52016",
            "num": car_num,
            "design": design_str or "",
            "primary": primary,
            "accent": accent,
            "v": version_sig,
        })
        return {
            "renderUrl": f"/api/car_render.png?{qs}",
            "designStr": design_str or "",
            "primary": primary,
            "accent": accent,
            "hasSidekickPng": has_sidekick_png,
            "hasTga": bool(tga_file),
        }

    def read_snapshot(self) -> Optional[Dict[str, Any]]:
        """Read a complete live broadcast snapshot from iRacing, or None if disconnected."""
        with self._lock:
            if not self._try_connect():
                return None
            boff = self._latest_buf_offset()
            if boff is None:
                return None

            sess_num = int(self._read_var("SessionNum", boff, 0) or 0)
            if sess_num != self._last_session_num:
                self._last_session_num = sess_num
                self._pit_stop_count.clear()
                self._pit_enter_time.clear()
                self._pit_stint_start_lap.clear()
                self._was_in_pits.clear()
                self._was_on_track.clear()
                self._last_surface.clear()
                self._last_dist.clear()
                self._vel_ref.clear()
                self._caution_hold_until.clear()
                self._is_towing.clear()
                self._tow_start_time.clear()
                self._finished_cars.clear()
                self._seen_positive_time_rem = False
                self._time_expired_leader_comp = None
                self._pit_exit_events.clear()
                self._start_pos_map.clear()
                self._qual_time_map.clear()
                self._refresh_grid_map()

            sess_time = float(self._read_var("SessionTime", boff, 0.0) or 0.0)
            sess_state = int(self._read_var("SessionState", boff, 4) or 4)
            time_rem = float(self._read_var("SessionTimeRemain", boff, 0.0) or 0.0)
            laps_rem = int(self._read_var("SessionLapsRemainEx", boff, self._read_var("SessionLapsRemain", boff, 0)) or 0)
            flags = int(self._read_var("SessionFlags", boff, 0) or 0)

            # Accurate iRacing LIVE vs REPLAY detection:
            # Note: iRSDK's IsReplayPlaying is True even while spectating LIVE at the head of the tape!
            # Real replay is indicated by SimMode=='replay', being >1s behind live (ReplayFrameNumEnd > 60),
            # slow-motion, non-1x playback speed (pause/rewind/FF), or viewing a prior session.
            sim_mode = str(self._session_yaml.get("WeekendInfo", {}).get("SimMode") or "").lower()
            replay_frames_behind = int(self._read_var("ReplayFrameNumEnd", boff, 0) or 0)
            replay_speed = int(self._read_var("ReplayPlaySpeed", boff, 1) or 0)
            replay_slowmo = bool(self._read_var("ReplayPlaySlowMotion", boff, False))
            replay_sess_num = int(self._read_var("ReplaySessionNum", boff, sess_num) or 0)
            is_replay = (
                sim_mode == "replay"
                or replay_frames_behind > 60
                or replay_slowmo
                or replay_speed != 1
                or (replay_sess_num >= 0 and replay_sess_num != sess_num)
            )

            cam_car_idx = int(self._read_var("CamCarIdx", boff, 0) or 0)
            cam_group_num = int(self._read_var("CamGroupNumber", boff, 0) or 0)

            # Session YAML details
            weekend = self._session_yaml.get("WeekendInfo", {})
            sessions = self._session_yaml.get("SessionInfo", {}).get("Sessions", [])
            cur_sess = sessions[sess_num] if isinstance(sessions, list) and 0 <= sess_num < len(sessions) else {}

            raw_sess_name = str(cur_sess.get("SessionName") or cur_sess.get("SessionType") or "RACE")
            if "qual" in raw_sess_name.lower():
                sess_label = "QUALIFYING"
            elif "pract" in raw_sess_name.lower():
                sess_label = "PRACTICE"
            elif "warm" in raw_sess_name.lower():
                sess_label = "WARMUP"
            else:
                sess_label = "RACE"

            raw_laps_total = cur_sess.get("SessionLaps", "unlimited")
            total_laps = int(raw_laps_total) if isinstance(raw_laps_total, int) and 0 < raw_laps_total < 30000 else 0
            raw_time_total = str(cur_sess.get("SessionTime", "unlimited"))
            m_time = re.search(r"(\d+(?:\.\d+)?)", raw_time_total)
            yaml_total_time = float(m_time.group(1)) if m_time and "unlimited" not in raw_time_total.lower() else 0.0
            var_total_time = float(self._read_var("SessionTimeTotal", boff, 0.0) or 0.0)
            total_time = yaml_total_time if yaml_total_time > 0 else (var_total_time if 0 < var_total_time < 600000 else 0.0)

            # Telemetry arrays (64 cars)
            pos_arr = self._read_var("CarIdxPosition", boff, []) or []
            lap_arr = self._read_var("CarIdxLap", boff, []) or []
            lap_comp_arr = self._read_var("CarIdxLapCompleted", boff, []) or []
            lap_dist_arr = self._read_var("CarIdxLapDistPct", boff, []) or []
            est_time_arr = self._read_var("CarIdxEstTime", boff, []) or []
            f2_time_arr = self._read_var("CarIdxF2Time", boff, []) or []
            last_lap_arr = self._read_var("CarIdxLastLapTime", boff, []) or []
            best_lap_arr = self._read_var("CarIdxBestLapTime", boff, []) or []
            on_pit_arr = self._read_var("CarIdxOnPitRoad", boff, []) or []
            trk_loc_arr = self._read_var("CarIdxTrackSurface", boff, []) or []
            rpm_arr = self._read_var("CarIdxRPM", boff, []) or []
            car_flags_arr = self._read_var("CarIdxSessionFlags", boff, []) or []
            player_cidx = int(self._read_var("PlayerCarIdx", boff, -1) or -1)
            player_tow_time = float(self._read_var("PlayerCarTowTime", boff, 0.0) or 0.0)

            # Official ResultsPositions & ResultsLapsComplete from SessionInfo YAML
            results_official = int(cur_sess.get("ResultsOfficial", 0) or 0)
            results_laps_complete = int(cur_sess.get("ResultsLapsComplete", 0) or 0)
            max_comp_lap = max((int(c) for c in lap_comp_arr if int(c) > 0), default=0)

            # Aggregate per-car flags from CarIdxSessionFlags (essential when spectating,
            # because SessionFlags often stays 0 for a spectator while CarIdxSessionFlags carries flags!)
            any_car_red = False
            any_car_checkered = False
            any_car_white = False
            any_car_caution = False
            for cf_raw in car_flags_arr:
                cf_int = int(cf_raw or 0)
                if cf_int == 0:
                    continue
                if cf_int & FLAG_RED:
                    any_car_red = True
                if cf_int & FLAG_CHECKERED:
                    any_car_checkered = True
                if cf_int & FLAG_WHITE:
                    any_car_white = True
                if cf_int & (FLAG_CAUTION | FLAG_CAUTION_WAVING):
                    any_car_caution = True

            # Live timed-race expiration backup (tracks leader lap when clock hits 00:00)
            timed_white = False
            timed_checkered = False
            if sess_label == "RACE" and sim_mode != "replay" and total_time > 0 and total_laps <= 0:
                if sess_state == 4 and time_rem > 1.0:
                    self._seen_positive_time_rem = True
                    self._time_expired_leader_comp = None
                elif self._seen_positive_time_rem and sess_state == 4 and time_rem <= 0.0 and max_comp_lap > 0:
                    if self._time_expired_leader_comp is None:
                        self._time_expired_leader_comp = max_comp_lap
                    if max_comp_lap == self._time_expired_leader_comp + 1:
                        timed_white = True
                    elif max_comp_lap >= self._time_expired_leader_comp + 2:
                        timed_checkered = True

            # Saved replay (.rpy) backup: iRacing does not record SessionFlags/CarIdxSessionFlags in replays,
            # but SessionInfo already contains official ResultsLapsComplete for the race!
            replay_white = False
            replay_checkered = False
            if sess_label == "RACE" and sim_mode == "replay" and results_official == 1 and results_laps_complete > 0:
                if max_comp_lap >= results_laps_complete:
                    replay_checkered = True
                elif max_comp_lap == results_laps_complete - 1:
                    replay_white = True

            # Lap-limited race backup
            lap_limit_white = (sess_label == "RACE" and total_laps > 0 and (laps_rem == 1 or max_comp_lap == total_laps - 1))
            lap_limit_checkered = (sess_label == "RACE" and total_laps > 0 and max_comp_lap >= total_laps)

            # Official ResultsPositions (locks finishing order & gaps after checkered!)
            race_checkered = (sess_label == "RACE") and (
                sess_state in (5, 6)
                or bool(flags & FLAG_CHECKERED)
                or any_car_checkered
                or replay_checkered
                or lap_limit_checkered
                or timed_checkered
            )
            race_cooldown = (sess_label == "RACE") and (sess_state == 6)
            if not race_checkered:
                # Clear locked finishers if user rewinds a replay back before checkered
                self._finished_cars.clear()
            official_res: Dict[int, Dict[str, Any]] = {}
            raw_res_list = cur_sess.get("ResultsPositions")
            if isinstance(raw_res_list, list):
                for entry in raw_res_list:
                    if isinstance(entry, dict) and "CarIdx" in entry:
                        rcidx = int(entry.get("CarIdx", -1))
                        if rcidx >= 0:
                            official_res[rcidx] = {
                                "pos": int(entry.get("Position", 0) or 0),
                                "time": float(entry.get("Time", -1.0) if entry.get("Time") is not None else -1.0),
                                "laps": int(entry.get("LapsComplete", 0) or 0),
                                "reasonOut": str(entry.get("ReasonOutStr") or "").strip(),
                            }
            max_official_laps = max((r["laps"] for r in official_res.values()), default=0)

            drivers_yaml = self._session_yaml.get("DriverInfo", {}).get("Drivers", [])
            if not isinstance(drivers_yaml, list):
                drivers_yaml = []

            # Camera groups list for Director Panel
            cam_groups_yaml = self._session_yaml.get("CameraInfo", {}).get("Groups", [])
            cam_groups = []
            cam_group_name = "TV CAM"
            if isinstance(cam_groups_yaml, list):
                for cg in cam_groups_yaml:
                    if isinstance(cg, dict):
                        gnum = int(cg.get("GroupNum", 0))
                        gname = str(cg.get("GroupName", f"Cam {gnum}"))
                        cam_groups.append({"num": gnum, "name": gname})
                        if gnum == cam_group_num:
                            cam_group_name = gname

            cam_tab = self._map_camera_tab(cam_group_name)

            # If a race has NO QualifyResultsInfo (e.g. practice-only or random grid),
            # snapshot the starting grid ONCE while gridding / before anyone completes Lap 1.
            if sess_label == "RACE" and not self._start_pos_map and (sess_state < 4 or max_comp_lap == 0):
                for cidx_i, p_val in enumerate(pos_arr):
                    pv = int(p_val or 0)
                    if pv > 0:
                        self._start_pos_map[cidx_i] = pv

            # Build driver list (exclude pace car & spectators)
            raw_drivers: List[Dict[str, Any]] = []
            best_overall_lap = 999999.0
            best_overall_idx = -1
            best_overall_lap_num = 0

            for drv in drivers_yaml:
                if not isinstance(drv, dict):
                    continue
                cidx = int(drv.get("CarIdx", -1))
                if cidx < 0:
                    continue
                if int(drv.get("CarIsPaceCar", 0)) == 1 or int(drv.get("IsSpectator", 0)) == 1:
                    continue

                cust_id = int(drv.get("UserID", 0))
                car_num = str(drv.get("CarNumber", "")).strip()
                raw_user_name = str(drv.get("UserName", "")).strip()
                name_tag, clean_user_name = extract_name_class_tag(raw_user_name)
                irating = int(drv.get("IRating", 0))
                car_path = str(drv.get("CarPath", "")).strip()
                car_screen_full = str(drv.get("CarScreenName") or "").strip()
                car_screen_name = str(drv.get("CarScreenNameShort") or car_screen_full).strip()
                design_str = str(drv.get("CarDesignStr", "")).strip()
                class_id = int(drv.get("CarClassID", 0) or 0)
                class_short = str(drv.get("CarClassShortName") or "").strip()
                class_color_raw = drv.get("CarClassColor", "")
                class_rel_speed = int(drv.get("CarClassRelSpeed", 0) or 0)
                cls_meta = resolve_class_meta(class_id, class_short, class_color_raw, car_path, f"{car_screen_full} {car_screen_name}", class_rel_speed, name_tag=name_tag)
                mfg_logo = resolve_mfg_logo(car_path, f"{car_screen_full} {car_screen_name}")

                pos = int(pos_arr[cidx]) if cidx < len(pos_arr) else 0
                cur_lap = int(lap_arr[cidx]) if cidx < len(lap_arr) else 0
                comp_lap = int(lap_comp_arr[cidx]) if cidx < len(lap_comp_arr) else 0
                dist_pct = float(lap_dist_arr[cidx]) if cidx < len(lap_dist_arr) else -1.0
                est_time = float(est_time_arr[cidx]) if cidx < len(est_time_arr) else 0.0
                f2_time = float(f2_time_arr[cidx]) if cidx < len(f2_time_arr) else 0.0
                last_lap = float(last_lap_arr[cidx]) if cidx < len(last_lap_arr) else -1.0
                best_lap = float(best_lap_arr[cidx]) if cidx < len(best_lap_arr) else -1.0
                in_pits = bool(on_pit_arr[cidx]) if cidx < len(on_pit_arr) else False
                trk_surf = int(trk_loc_arr[cidx]) if cidx < len(trk_loc_arr) else -1
                rpm = float(rpm_arr[cidx]) if cidx < len(rpm_arr) else 0.0
                car_flags = int(car_flags_arr[cidx]) if cidx < len(car_flags_arr) else 0

                off_entry = official_res.get(cidx)
                # Lock driver once they take the checkered flag or session enters CoolDown (SessionState == 6)
                car_finished = False
                if race_cooldown:
                    car_finished = True
                    self._finished_cars.add(cidx)
                elif race_checkered:
                    if (
                        cidx in self._finished_cars
                        or bool(car_flags & FLAG_CHECKERED)
                        or (total_laps > 0 and comp_lap >= total_laps)
                        or (off_entry and off_entry["laps"] > 0 and comp_lap >= off_entry["laps"])
                        or (sim_mode != "replay" and off_entry and max_official_laps > 0 and off_entry["laps"] >= max_official_laps and off_entry["pos"] > 0)
                    ):
                        car_finished = True
                        self._finished_cars.add(cidx)

                # Track on-track history & detect Towing vs normal Pit Stop vs OUT
                prev_pit = self._was_in_pits.get(cidx, False)
                prev_surf = self._last_surface.get(cidx, trk_surf)
                prev_dist = self._last_dist.get(cidx, dist_pct)
                was_on_trk = self._was_on_track.get(cidx, False)
                prev_towing = self._is_towing.get(cidx, False)

                if trk_surf in (0, 3) and not in_pits:
                    self._was_on_track[cidx] = True
                    was_on_trk = True

                # Suppress false TOW/PIT/OUT transitions during post-checkered cool-down lap!
                if car_finished:
                    is_towing = False
                    tow_time = 0.0
                    in_pits = False
                    pit_time = 0.0
                    self._is_towing[cidx] = False
                    self._tow_start_time.pop(cidx, None)
                    self._pit_enter_time.pop(cidx, None)
                    self._was_in_pits[cidx] = False
                    self._last_surface[cidx] = trk_surf
                    self._last_dist[cidx] = dist_pct
                    reason_out = off_entry["reasonOut"] if off_entry else ""
                    is_out = bool(reason_out) and reason_out.lower() != "running"
                else:
                    # Detect abrupt tow trigger from track:
                    #  1) Player car official tow countdown active (PlayerCarTowTime > 0)
                    #  2) Car was on track (not approaching pits) and abruptly vanished to NotInWorld (-1)
                    #  3) Car is NotInWorld (-1) while flagged on pit road (active iRacing tow phase)
                    #  4) Car teleported > 5% of track directly from OnTrack/OffTrack into pit stall/pit road
                    dist_jump = 0.0
                    if prev_dist >= 0.0 and dist_pct >= 0.0:
                        raw_d = abs(dist_pct - prev_dist)
                        dist_jump = min(raw_d, 1.0 - raw_d)

                    is_towing = prev_towing
                    if cidx == player_cidx and player_tow_time > 0.1:
                        is_towing = True
                    elif trk_surf == -1 and in_pits:
                        is_towing = True
                    elif was_on_trk and prev_surf in (0, 3) and not prev_pit and trk_surf == -1:
                        is_towing = True
                    elif was_on_trk and prev_surf in (0, 3) and not prev_pit and (in_pits or trk_surf == 1) and dist_jump > 0.05:
                        is_towing = True

                    # Clear towing state once car is back on track, actively servicing/driving in pits,
                    # or has been NotInWorld offline for > 180s (disconnected / OUT)
                    if is_towing:
                        if cidx not in self._tow_start_time:
                            self._tow_start_time[cidx] = sess_time
                        tow_elapsed = max(0.0, sess_time - self._tow_start_time[cidx])
                        if trk_surf in (0, 3) and not in_pits:
                            is_towing = False
                        elif trk_surf == 2:
                            # Driving down pit lane after tow completed
                            is_towing = False
                        elif trk_surf == 1 and rpm > 120.0 and tow_elapsed > 2.0 and not (cidx == player_cidx and player_tow_time > 0.1):
                            # Car materialized in pit stall with engine running (actively in pits)
                            is_towing = False
                        elif trk_surf == -1 and not in_pits and tow_elapsed > 180.0:
                            # Offline > 3 min -> classify as OUT rather than towing
                            is_towing = False
                    if not is_towing:
                        self._tow_start_time.pop(cidx, None)

                    self._is_towing[cidx] = is_towing
                    tow_time = (
                        player_tow_time
                        if (cidx == player_cidx and player_tow_time > 0.1)
                        else (max(0.0, sess_time - self._tow_start_time[cidx]) if is_towing and cidx in self._tow_start_time else 0.0)
                    )

                    # Track pit stops, live pit-lane duration, and PIT EXIT events
                    if in_pits and not prev_pit:
                        self._pit_enter_time[cidx] = sess_time
                        self._pit_stop_count[cidx] = self._pit_stop_count.get(cidx, 0) + 1
                    elif not in_pits and prev_pit:
                        enter_t = self._pit_enter_time.pop(cidx, None)
                        # Trigger cascading Pit Exit Popup when leaving pit road while car is physically on track/blend lane
                        # Note: iRacing sets CarIdxTrackSurface == 2 (AproachingPits) on the pit-exit blend apron
                        # at the exact tick CarIdxOnPitRoad flips True -> False, so accept any in-world surface (trk_surf >= 0)!
                        if enter_t is not None and trk_surf >= 0:
                            final_pit_time = sess_time - enter_t
                            if final_pit_time >= 1.5:
                                prev_stint_lap = self._pit_stint_start_lap.get(cidx, 0)
                                stint_laps = max(0, comp_lap - prev_stint_lap)
                                self._pit_stint_start_lap[cidx] = comp_lap
                                self._pit_exit_events.append({
                                    "id": self._next_pit_event_id,
                                    "carIdx": cidx,
                                    "num": car_num,
                                    "name": format_driver_name(clean_user_name),
                                    "pos": pos,
                                    "classPos": pos,
                                    "className": cls_meta["name"],
                                    "classColor": cls_meta["bar"],
                                    "classAccent": cls_meta["accent"],
                                    "classLogo": cls_meta["logo"],
                                    "pitTime": round(final_pit_time, 1),
                                    "stopNum": self._pit_stop_count.get(cidx, 1),
                                    "stintLaps": stint_laps,
                                    "wasTow": prev_towing,
                                    "ts": time.time(),
                                })
                                self._next_pit_event_id += 1
                    self._was_in_pits[cidx] = in_pits
                    self._last_surface[cidx] = trk_surf
                    self._last_dist[cidx] = dist_pct

                    pit_time = max(0.0, sess_time - self._pit_enter_time[cidx]) if (in_pits and not is_towing and cidx in self._pit_enter_time) else 0.0
                    is_out = (trk_surf == -1 and dist_pct < 0 and not in_pits and not is_towing)

                if best_lap > 0 and best_lap < best_overall_lap:
                    best_overall_lap = best_lap
                    best_overall_idx = cidx
                    best_overall_lap_num = max(1, comp_lap)

                progress = (max(0, cur_lap) + max(0.0, dist_pct)) if dist_pct >= 0 else -1.0

                # Meatball flag (irsdk_repair) & Local Caution detection (for Director Console highlighting)
                has_meatball = (not car_finished) and bool(car_flags & FLAG_REPAIR)
                local_caution = False
                is_fcy = bool(flags & (FLAG_CAUTION | FLAG_CAUTION_WAVING | FLAG_RED))
                if (not car_finished) and (not in_pits) and (not is_towing) and (not is_out) and (not is_fcy) and sess_state == 4:
                    # Measure smoothed progress rate over ~0.6s window to detect stopped / spinning / crawling cars
                    speed_pct = 0.01  # default normal speed until measured
                    if progress >= 0.0:
                        ref = self._vel_ref.get(cidx)
                        if ref is None or sess_time < ref[0]:
                            self._vel_ref[cidx] = (sess_time, progress)
                        else:
                            dt = sess_time - ref[0]
                            if dt >= 0.55:
                                speed_pct = (progress - ref[1]) / dt
                                self._vel_ref[cidx] = (sess_time, progress)
                            elif dt > 0.15:
                                speed_pct = (progress - ref[1]) / dt

                    is_off_track = (trk_surf == 0)
                    is_stopped_or_spin = (trk_surf == 3 and speed_pct < 0.0018)
                    is_yellow_slow = bool(car_flags & (FLAG_YELLOW | FLAG_YELLOW_WAVING)) and (speed_pct < 0.0045)
                    if is_off_track or is_stopped_or_spin or is_yellow_slow:
                        self._caution_hold_until[cidx] = sess_time + 1.5
                        local_caution = True
                    elif sess_time < self._caution_hold_until.get(cidx, 0.0):
                        local_caution = True
                else:
                    self._caution_hold_until.pop(cidx, None)
                    if in_pits or is_towing or is_out:
                        self._vel_ref.pop(cidx, None)

                raw_drivers.append({
                    "carIdx": cidx,
                    "custId": cust_id,
                    "num": car_num,
                    "name": format_driver_name(clean_user_name),
                    "fullName": clean_user_name,
                    "ir": f"{irating:,}" if irating > 0 else "--",
                    "pos": pos,
                    "startPos": self._start_pos_map.get(cidx, 0),
                    "qualTime": format_lap_time(self._qual_time_map.get(cidx, 0.0)),
                    "lap": max(0, cur_lap),
                    "lapsCompleted": max(0, comp_lap),
                    "distPct": dist_pct,
                    "progress": progress,
                    "estTime": est_time,
                    "f2Time": f2_time,
                    "lastLapSec": last_lap if last_lap > 0 else 0.0,
                    "bestLapSec": best_lap if best_lap > 0 else 0.0,
                    "lastLap": format_lap_time(last_lap),
                    "bestLap": format_lap_time(best_lap),
                    "inPits": in_pits,
                    "isTowing": is_towing,
                    "hasMeatball": has_meatball,
                    "localCaution": local_caution,
                    "towTime": tow_time,
                    "pitTime": pit_time,
                    "pits": self._pit_stop_count.get(cidx, 0),
                    "out": is_out,
                    "finished": car_finished,
                    "officialPos": off_entry["pos"] if (off_entry and off_entry["pos"] > 0) else pos,
                    "officialTime": off_entry["time"] if off_entry else -1.0,
                    "officialLaps": off_entry["laps"] if off_entry else max(0, comp_lap),
                    "carPath": car_path,
                    "carName": car_screen_name,
                    "mfgLogo": mfg_logo,
                    "classId": class_id,
                    "classKey": cls_meta["key"],
                    "className": cls_meta["name"],
                    "classOrder": cls_meta["order"],
                    "classColor": cls_meta["bar"],
                    "classAccent": cls_meta["accent"],
                    "classPillText": cls_meta["pillText"],
                    "classLogo": cls_meta["logo"],
                    "designStr": design_str,
                    "isFollowed": (cidx == cam_car_idx),
                })

            # Sort drivers live:
            # In Race:
            #   - Once a car takes the checkered flag (or SessionState == CoolDown), LOCK its order to
            #     official ResultsPositions / CarIdxPosition so cool-down in-laps NEVER change results!
            #   - While still racing, sort by live track progress.
            if sess_label == "RACE":
                if race_cooldown:
                    raw_drivers.sort(key=lambda d: (
                        0 if d["officialPos"] > 0 else 1,
                        d["officialPos"] if d["officialPos"] > 0 else 999,
                        -d["officialLaps"],
                    ))
                elif race_checkered:
                    raw_drivers.sort(key=lambda d: (
                        0 if d["finished"] else 1,
                        d["officialPos"] if (d["finished"] and d["officialPos"] > 0) else 999,
                        1 if (not d["finished"] and d["out"]) else 0,
                        -d["progress"] if (not d["finished"] and d["progress"] > 0) else 0.0,
                        d["officialPos"] if d["officialPos"] > 0 else 999,
                    ))
                else:
                    raw_drivers.sort(key=lambda d: (
                        1 if d["out"] else 0,
                        0 if d["progress"] > 0 else 1,
                        -d["progress"] if d["progress"] > 0 else (d["pos"] if d["pos"] > 0 else 999),
                        d["pos"] if d["pos"] > 0 else 999,
                    ))
            else:
                raw_drivers.sort(key=lambda d: (
                    0 if d["bestLapSec"] > 0 else 1,
                    d["bestLapSec"] if d["bestLapSec"] > 0 else 999999.0,
                    d["pos"] if d["pos"] > 0 else 999,
                ))

            # Compute per-class standings, in-class intervals/gaps, and in-class fastest laps
            class_groups: Dict[str, List[Dict[str, Any]]] = {}
            for d in raw_drivers:
                class_groups.setdefault(d["classKey"], []).append(d)

            # Compute overall fallback lap time BEFORE per-class loop (needed when a class has 0 timed laps yet!)
            avg_lap = best_overall_lap if best_overall_lap < 999999.0 else 128.0

            class_best_idx: Dict[str, int] = {}
            class_best_lap: Dict[str, float] = {}
            class_summaries: List[Dict[str, Any]] = []
            for ckey, members in sorted(class_groups.items(), key=lambda kv: (kv[1][0]["classOrder"], kv[0])):
                # Compute in-class starting grid order
                by_start = sorted(members, key=lambda x: (x["startPos"] if x["startPos"] > 0 else 999, x["pos"]))
                for cs_i, m in enumerate(by_start):
                    m["classStart"] = cs_i + 1

                # Best lap in class
                c_best = 999999.0
                c_best_drv = None
                for m in members:
                    if 0 < m["bestLapSec"] < c_best:
                        c_best = m["bestLapSec"]
                        c_best_drv = m
                if c_best_drv is not None:
                    class_best_idx[ckey] = c_best_drv["carIdx"]
                    class_best_lap[ckey] = c_best

                c_ldr = members[0]
                c_avg_lap = c_best if c_best < 999999.0 else avg_lap
                for ci, m in enumerate(members):
                    cpos = ci + 1
                    m["classPos"] = cpos
                    if m["out"]:
                        m["classInt"] = "OUT"
                        m["classGap"] = "OUT"
                        m["classIntSec"] = 0.0
                    elif cpos == 1:
                        m["classInt"] = "LDR"
                        m["classGap"] = "LDR"
                        m["classIntSec"] = 0.0
                    else:
                        c_ahead = members[ci - 1]
                        if sess_label == "RACE":
                            if m["finished"] and c_ldr:
                                ldr_l = c_ldr["officialLaps"]
                                m_l = m["officialLaps"]
                                a_l = c_ahead["officialLaps"]
                                if m_l < ldr_l:
                                    m["classGap"] = f"+{ldr_l - m_l}L"
                                elif m["officialTime"] >= 0.0 and c_ldr["officialTime"] >= 0.0:
                                    m["classGap"] = f"-{max(0.0, m['officialTime'] - c_ldr['officialTime']):.3f}"
                                else:
                                    m["classGap"] = "--.---"
                                if m_l < a_l:
                                    m["classIntSec"] = 0.0
                                    m["classInt"] = f"-{a_l - m_l}L"
                                elif m["officialTime"] >= 0.0 and c_ahead["officialTime"] >= 0.0:
                                    m["classIntSec"] = max(0.0, m["officialTime"] - c_ahead["officialTime"])
                                    m["classInt"] = f"-{m['classIntSec']:.3f}"
                                else:
                                    m["classIntSec"] = 0.0
                                    m["classInt"] = "--.---"
                            else:
                                c_g = self._calc_time_gap(c_ldr, m, c_avg_lap)
                                c_i = self._calc_time_gap(c_ahead, m, c_avg_lap)
                                l_ldr = max(0, int(c_ldr["progress"] - m["progress"])) if c_ldr and m["progress"] > 0 else 0
                                l_ahd = max(0, int(c_ahead["progress"] - m["progress"])) if m["progress"] > 0 else 0
                                m["classGap"] = f"+{l_ldr}L" if l_ldr >= 1 else f"-{c_g:.3f}"
                                m["classInt"] = f"-{l_ahd}L" if l_ahd >= 1 else f"-{c_i:.3f}"
                                m["classIntSec"] = round(c_i, 3)
                        else:
                            if m["bestLapSec"] > 0 and c_ldr and c_ldr["bestLapSec"] > 0:
                                m["classGap"] = f"+{max(0.0, m['bestLapSec'] - c_ldr['bestLapSec']):.3f}"
                                c_i = max(0.0, m["bestLapSec"] - c_ahead["bestLapSec"]) if c_ahead["bestLapSec"] > 0 else 0.0
                                m["classInt"] = f"+{c_i:.3f}"
                                m["classIntSec"] = round(c_i, 3)
                            else:
                                m["classGap"] = "--.---"
                                m["classInt"] = "--.---"
                                m["classIntSec"] = 0.0

                fl_str = (
                    f"{members[0]['className']} FASTEST LAP: #{c_best_drv['num']} {c_best_drv['name']} — {format_lap_time(c_best)}"
                    if c_best_drv is not None
                    else ""
                )
                class_summaries.append({
                    "key": ckey,
                    "name": members[0]["className"],
                    "order": members[0]["classOrder"],
                    "bar": members[0]["classColor"],
                    "accent": members[0]["classAccent"],
                    "pillText": members[0]["classPillText"],
                    "logo": members[0]["classLogo"],
                    "count": len(members),
                    "fastestLapText": fl_str,
                })

            # Compute combined GT (GTD PRO + GTD) overall order, intervals, gaps & fastest lap
            gt_members = [d for d in raw_drivers if d["classKey"] in ("GTD PRO", "GTD")]
            gt_best = 999999.0
            gt_best_idx = -1
            for m in gt_members:
                if 0 < m["bestLapSec"] < gt_best:
                    gt_best = m["bestLapSec"]
                    gt_best_idx = m["carIdx"]
            gt_ldr = gt_members[0] if gt_members else None
            gt_avg_lap = gt_best if gt_best < 999999.0 else avg_lap
            for gi, m in enumerate(gt_members):
                gpos = gi + 1
                m["gtPos"] = gpos
                m["gtFL"] = (m["carIdx"] == gt_best_idx and gt_best < 999999.0)
                if m["out"]:
                    m["gtInt"] = "OUT"
                    m["gtGap"] = "OUT"
                    m["gtIntSec"] = 0.0
                elif gpos == 1:
                    m["gtInt"] = "LDR"
                    m["gtGap"] = "LDR"
                    m["gtIntSec"] = 0.0
                else:
                    g_ahead = gt_members[gi - 1]
                    if sess_label == "RACE":
                        if m["finished"] and gt_ldr:
                            ldr_l = gt_ldr["officialLaps"]
                            m_l = m["officialLaps"]
                            a_l = g_ahead["officialLaps"]
                            if m_l < ldr_l:
                                m["gtGap"] = f"+{ldr_l - m_l}L"
                            elif m["officialTime"] >= 0.0 and gt_ldr["officialTime"] >= 0.0:
                                m["gtGap"] = f"-{max(0.0, m['officialTime'] - gt_ldr['officialTime']):.3f}"
                            else:
                                m["gtGap"] = "--.---"
                            if m_l < a_l:
                                m["gtIntSec"] = 0.0
                                m["gtInt"] = f"-{a_l - m_l}L"
                            elif m["officialTime"] >= 0.0 and g_ahead["officialTime"] >= 0.0:
                                m["gtIntSec"] = max(0.0, m["officialTime"] - g_ahead["officialTime"])
                                m["gtInt"] = f"-{m['gtIntSec']:.3f}"
                            else:
                                m["gtIntSec"] = 0.0
                                m["gtInt"] = "--.---"
                        else:
                            g_g = self._calc_time_gap(gt_ldr, m, gt_avg_lap)
                            g_i = self._calc_time_gap(g_ahead, m, gt_avg_lap)
                            l_ldr = max(0, int(gt_ldr["progress"] - m["progress"])) if gt_ldr and m["progress"] > 0 else 0
                            l_ahd = max(0, int(g_ahead["progress"] - m["progress"])) if m["progress"] > 0 else 0
                            m["gtGap"] = f"+{l_ldr}L" if l_ldr >= 1 else f"-{g_g:.3f}"
                            m["gtInt"] = f"-{l_ahd}L" if l_ahd >= 1 else f"-{g_i:.3f}"
                            m["gtIntSec"] = round(g_i, 3)
                    else:
                        if m["bestLapSec"] > 0 and gt_ldr and gt_ldr["bestLapSec"] > 0:
                            m["gtGap"] = f"+{max(0.0, m['bestLapSec'] - gt_ldr['bestLapSec']):.3f}"
                            g_i = max(0.0, m["bestLapSec"] - g_ahead["bestLapSec"]) if g_ahead["bestLapSec"] > 0 else 0.0
                            m["gtInt"] = f"+{g_i:.3f}"
                            m["gtIntSec"] = round(g_i, 3)
                        else:
                            m["gtGap"] = "--.---"
                            m["gtInt"] = "--.---"
                            m["gtIntSec"] = 0.0

            # Assign live overall positions & compute thousandths Interval & Gap
            leader = raw_drivers[0] if raw_drivers else None
            drivers_out: List[Dict[str, Any]] = []

            for i, d in enumerate(raw_drivers):
                live_pos = i + 1
                d["pos"] = live_pos
                if d["startPos"] <= 0:
                    d["startPos"] = live_pos

                if d["out"]:
                    interval_str = "OUT"
                    gap_str = "OUT"
                    interval_sec = 0.0
                elif live_pos == 1:
                    interval_str = "LDR"
                    gap_str = "LDR"
                    interval_sec = 0.0
                else:
                    ahead = raw_drivers[i - 1]
                    if sess_label == "RACE":
                        if d["finished"] and leader:
                            # Use locked official finishing gap & interval from iRacing ResultsPositions
                            ldr_laps = leader["officialLaps"]
                            d_laps = d["officialLaps"]
                            ahd_laps = ahead["officialLaps"]
                            if d_laps < ldr_laps:
                                gap_str = f"+{ldr_laps - d_laps}L"
                            elif d["officialTime"] >= 0.0:
                                gap_str = f"-{d['officialTime']:.3f}"
                            else:
                                gap_str = "--.---"

                            if d_laps < ahd_laps:
                                interval_sec = 0.0
                                interval_str = f"-{ahd_laps - d_laps}L"
                            elif d["officialTime"] >= 0.0 and ahead["officialTime"] >= 0.0:
                                interval_sec = max(0.0, d["officialTime"] - ahead["officialTime"])
                                interval_str = f"-{interval_sec:.3f}"
                            else:
                                interval_sec = 0.0
                                interval_str = "--.---"
                        else:
                            gap_sec = self._calc_time_gap(leader, d, avg_lap)
                            interval_sec = self._calc_time_gap(ahead, d, avg_lap)
                            laps_behind_ldr = max(0, int(leader["progress"] - d["progress"])) if leader and d["progress"] > 0 else 0
                            laps_behind_ahd = max(0, int(ahead["progress"] - d["progress"])) if d["progress"] > 0 else 0
                            gap_str = f"+{laps_behind_ldr}L" if laps_behind_ldr >= 1 else f"-{gap_sec:.3f}"
                            interval_str = f"-{laps_behind_ahd}L" if laps_behind_ahd >= 1 else f"-{interval_sec:.3f}"
                    else:
                        if d["bestLapSec"] > 0 and leader and leader["bestLapSec"] > 0:
                            gap_sec = max(0.0, d["bestLapSec"] - leader["bestLapSec"])
                            interval_sec = max(0.0, d["bestLapSec"] - ahead["bestLapSec"]) if ahead["bestLapSec"] > 0 else gap_sec
                            gap_str = f"+{gap_sec:.3f}"
                            interval_str = f"+{interval_sec:.3f}"
                        else:
                            gap_str = "--.---"
                            interval_str = "--.---"
                            interval_sec = 0.0

                badge = ""
                if d["out"]:
                    badge = "out"
                elif d["isTowing"]:
                    badge = "tow"
                elif d["inPits"]:
                    badge = "pit"
                elif d["carIdx"] == best_overall_idx and best_overall_lap < 999999.0:
                    badge = "fl"

                livery = self._get_livery_info(d["custId"], d["carPath"], d["num"], d["designStr"]) if (d["isFollowed"] or live_pos == 1) else None

                drivers_out.append({
                    "carIdx": d["carIdx"],
                    "custId": d["custId"],
                    "pos": live_pos,
                    "start": d["startPos"],
                    "qualTime": d.get("qualTime", "--.---"),
                    "classPos": d.get("classPos", live_pos),
                    "classStart": d.get("classStart", d["startPos"]),
                    "classKey": d["classKey"],
                    "className": d["className"],
                    "classColor": d["classColor"],
                    "classAccent": d["classAccent"],
                    "classPillText": d["classPillText"],
                    "classLogo": d["classLogo"],
                    "carName": d["carName"],
                    "mfgLogo": d["mfgLogo"],
                    "num": d["num"],
                    "name": d["name"],
                    "fullName": d["fullName"],
                    "int": interval_str,
                    "intSec": round(interval_sec, 3),
                    "gap": gap_str,
                    "classInt": d.get("classInt", interval_str),
                    "classIntSec": d.get("classIntSec", round(interval_sec, 3)),
                    "classGap": d.get("classGap", gap_str),
                    "classFL": (d["carIdx"] == class_best_idx.get(d["classKey"], -1)),
                    "gtPos": d.get("gtPos", d.get("classPos", live_pos)),
                    "gtInt": d.get("gtInt", d.get("classInt", interval_str)),
                    "gtIntSec": d.get("gtIntSec", d.get("classIntSec", round(interval_sec, 3))),
                    "gtGap": d.get("gtGap", d.get("classGap", gap_str)),
                    "gtFL": bool(d.get("gtFL", False)),
                    "last": d["lastLap"],
                    "lastSec": d["lastLapSec"],
                    "best": d["bestLap"],
                    "pits": f"{d['pits']}P",
                    "inPits": d["inPits"],
                    "isTowing": d["isTowing"],
                    "finished": bool(d["finished"]),
                    "hasMeatball": d["hasMeatball"],
                    "localCaution": d["localCaution"],
                    "towTime": round(d["towTime"], 1),
                    "pitTime": round(d["pitTime"], 1),
                    "stintLaps": max(0, d["lapsCompleted"] - self._pit_stint_start_lap.get(d["carIdx"], 0)),
                    "badge": badge,
                    "ir": d["ir"],
                    "isFollowed": d["isFollowed"],
                    "livery": livery,
                })

            # Live lap counter (handles lap-limited AND timed races accurately!)
            leader_lap = 1
            if leader:
                leader_lap = max(1, leader["lap"], leader["lapsCompleted"] + 1)
            if total_laps > 0 and 0 < laps_rem <= total_laps:
                leader_lap = max(leader_lap, (total_laps - laps_rem) + 1)
            if total_laps > 0:
                leader_lap = min(leader_lap, total_laps)

            # Unified Flag state (combines global SessionFlags, per-car CarIdxSessionFlags,
            # SessionState, lap-limit, timed expiry, and saved-replay ResultsLapsComplete)
            eff_flags = flags
            if any_car_red:
                eff_flags |= FLAG_RED
            if any_car_checkered or race_checkered:
                eff_flags |= FLAG_CHECKERED
            if any_car_caution:
                eff_flags |= FLAG_CAUTION
            if sess_label == "RACE" and not race_checkered and (
                any_car_white or replay_white or lap_limit_white or timed_white
            ):
                eff_flags |= FLAG_WHITE
            flag_key, flag_text, is_caution = self._decode_flags(eff_flags)

            # Primary header clock:
            # - Timed races: ALWAYS show Time Remaining (clamping at 00:00 if expired before white flag),
            #   switching to "LAST LAP" on the white flag and "CHECKERED" on checkered/cooldown.
            # - Lap-limited races: show LAP X / N until white flag ("LAST LAP") and checkered ("CHECKERED").
            is_white_flag = (flag_key == "white") or (sess_label == "RACE" and laps_rem == 1 and not race_checkered)
            if sess_label == "RACE" and (flag_key == "checkered" or race_checkered or race_cooldown):
                clock_primary = "CHECKERED"
            elif sess_label == "RACE" and is_white_flag:
                clock_primary = "LAST LAP"
            elif sess_label == "RACE" and total_laps > 0 and total_time <= 0:
                clock_primary = f"LAP {leader_lap} / {total_laps}"
            elif total_time > 0:
                clock_primary = format_clock(max(0.0, time_rem))
            elif time_rem > 0:
                clock_primary = format_clock(time_rem)
            elif total_laps > 0:
                clock_primary = f"LAP {leader_lap} / {total_laps}"
            else:
                clock_primary = "00:00"

            # Weather & track state (directly from iRacing telemetry & WeekendInfo)
            air_c = float(self._read_var("AirTemp", boff, 24.0) or 24.0)
            trk_c = float(self._read_var("TrackTempCrew", boff, self._read_var("TrackTemp", boff, 35.0)) or 35.0)
            wind_ms = float(self._read_var("WindVel", boff, 0.0) or 0.0)
            wind_dir = float(self._read_var("WindDir", boff, 0.0) or 0.0)
            humidity = float(self._read_var("RelativeHumidity", boff, 0.45) or 0.45)
            skies_code = int(self._read_var("Skies", boff, 0) or 0)
            wetness_code = int(self._read_var("TrackWetness", boff, 0) or 0)

            skies_map = {0: "CLEAR", 1: "PARTLY CLOUDY", 2: "MOSTLY CLOUDY", 3: "OVERCAST"}
            wet_map = {0: "DRY", 1: "DRY", 2: "MOSTLY DRY", 3: "LIGHT DAMP", 4: "DAMP", 5: "WET", 6: "VERY WET", 7: "SOAKED"}
            track_usage = str(cur_sess.get("SessionTrackRubberState") or weekend.get("TrackDynamicTrack") or "MODERATE").upper()
            track_id = int(weekend.get("TrackID", 0) or 0)
            track_name = str(weekend.get("TrackDisplayName") or "IRACING CIRCUIT").upper()
            track_cfg = str(weekend.get("TrackConfigName") or "").upper()
            raw_len = str(weekend.get("TrackLength") or "")
            m_len = re.search(r"(\d+(?:\.\d+)?)", raw_len)
            if m_len and "km" in raw_len.lower():
                km = float(m_len.group(1))
                mi = km * 0.621371
                track_length = f"{mi:.2f} MI ({km:.2f} KM)"
            else:
                track_length = raw_len.upper()
            track_turns = weekend.get("TrackNumTurns", "")

            fastest_driver = next((x for x in drivers_out if x["carIdx"] == best_overall_idx), None)
            fastest_lap_str = (
                f"FASTEST LAP: #{fastest_driver['num']} {fastest_driver['name']} — {format_lap_time(best_overall_lap)} (LAP {best_overall_lap_num})"
                if fastest_driver and best_overall_lap < 999999.0
                else ""
            )

            # Keep recent Pit Exit events (last 5s) with live updated overall & class position
            now_wall = time.time()
            live_pos_by_cidx = {d["carIdx"]: d["pos"] for d in drivers_out}
            live_cpos_by_cidx = {d["carIdx"]: d["classPos"] for d in drivers_out}
            self._pit_exit_events = [e for e in self._pit_exit_events if (now_wall - e["ts"]) <= 5.0]
            for ev in self._pit_exit_events:
                if ev["carIdx"] in live_pos_by_cidx:
                    ev["pos"] = live_pos_by_cidx[ev["carIdx"]]
                    ev["classPos"] = live_cpos_by_cidx[ev["carIdx"]]

            return {
                "connected": True,
                "mode": "LIVE",
                "pitExits": list(self._pit_exit_events),
                "classes": class_summaries,
                "session": {
                    "label": sess_label,
                    "clockPrimary": clock_primary,
                    "lap": leader_lap,
                    "totalLaps": total_laps,
                    "timeRemaining": round(time_rem, 1),
                    "isReplay": is_replay,
                    "flagKey": flag_key,
                    "flagText": flag_text,
                    "isCaution": is_caution,
                    "cameraTab": cam_tab,
                    "cameraGroupNum": cam_group_num,
                    "cameraGroups": cam_groups,
                    "fastestLapText": fastest_lap_str,
                },
                "track": {
                    "id": track_id,
                    "name": track_name,
                    "config": track_cfg,
                    "length": track_length,
                    "turns": f"{track_turns} TURNS" if track_turns else "",
                    "airTemp": f"{air_c:.0f}°C  /  {(air_c * 9 / 5 + 32):.0f}°F",
                    "trackTemp": f"{trk_c:.0f}°C  /  {(trk_c * 9 / 5 + 32):.0f}°F",
                    "trackState": track_usage,
                    "wind": f"{(wind_ms * 3.6):.0f} KM/H  {rad_to_compass(wind_dir)}",
                    "skiesHumidity": f"{skies_map.get(skies_code, 'CLEAR')}  •  {(humidity * 100 if humidity <= 1 else humidity):.0f}%",
                    "lengthSurface": f"{track_length}  •  {wet_map.get(wetness_code, 'DRY')}".strip(" •"),
                },
                "drivers": drivers_out,
            }

    @staticmethod
    def _calc_time_gap(front: Optional[Dict[str, Any]], back: Dict[str, Any], avg_lap: float) -> float:
        if not front:
            return 0.0
        # Prefer CarIdxEstTime delta when on same lap; smoothly handle S/F wraparound
        if front["estTime"] > 0 and back["estTime"] > 0:
            diff = front["estTime"] - back["estTime"]
            if diff < 0:
                diff += avg_lap
            if 0.0 <= diff < avg_lap * 1.1:
                return max(0.0, diff)
        # Fallback to progress delta * average lap time
        prog_diff = max(0.0, front["progress"] - back["progress"])
        return prog_diff * avg_lap

    @staticmethod
    def _decode_flags(flags: int) -> Tuple[str, str, bool]:
        if flags & FLAG_RED:
            return ("red", "RED FLAG", False)
        if flags & FLAG_CHECKERED:
            return ("checkered", "CHECKERED FLAG", False)
        if flags & (FLAG_CAUTION | FLAG_CAUTION_WAVING):
            return ("yellow", "FULL COURSE CAUTION", True)
        if flags & (FLAG_YELLOW | FLAG_YELLOW_WAVING):
            return ("yellow", "YELLOW FLAG", False)
        if flags & FLAG_WHITE:
            return ("white", "LAST LAP", False)
        return ("none", "", False)

    @staticmethod
    def _map_camera_tab(cam_name: str) -> str:
        u = (cam_name or "").upper()
        if any(k in u for k in ("COCKPIT", "GYRO", "ROLL", "NOSE", "GEARBOX", "ROOF", "SUSP", "REAR", "ONBOARD")):
            return "ONBOARD"
        if "CHASE" in u:
            return "CHASE CAM"
        if any(k in u for k in ("CHOPPER", "BLIMP", "HELI")):
            return "HELI CAM"
        if "PIT" in u:
            return "PIT LANE"
        return "TV CAM"
