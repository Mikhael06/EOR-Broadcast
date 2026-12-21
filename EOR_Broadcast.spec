# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller build spec for Elbows Out Racing — Standalone Desktop Broadcast Suite.

Builds a single self-contained Windows executable:
  dist/EOR_Broadcast.exe

Run via:
  build_exe.bat
or:
  py -3 -m PyInstaller --clean --noconfirm EOR_Broadcast.spec
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve()
PNG_DIR = ROOT / "assets" / "png"

datas = [
    (str(ROOT / "app" / "web"), "app/web"),
    (str(PNG_DIR / "boards"), "assets/png/boards"),
    (str(PNG_DIR / "classes"), "assets/png/classes"),
    (str(PNG_DIR / "flags"), "assets/png/flags"),
    (str(PNG_DIR / "icons"), "assets/png/icons"),
    (str(PNG_DIR / "lower_third"), "assets/png/lower_third"),
    (str(PNG_DIR / "sponsors"), "assets/png/sponsors"),
    (str(PNG_DIR / "tower"), "assets/png/tower"),
    (str(PNG_DIR / "widgets"), "assets/png/widgets"),
    (str(ROOT / "data" / "standings.csv"), "data"),
    (str(ROOT / "data" / "imsa_standings.csv"), "data"),
    (str(ROOT / "data" / "tracks" / "by-id"), "data/tracks/by-id"),
]

# Include only normalized manufacturer crests (exclude raw/ source subfolder)
for mfg_png in sorted((PNG_DIR / "manufacturers").glob("*.png")):
    datas.append((str(mfg_png), "assets/png/manufacturers"))

hiddenimports = [
    "broadcast_server",
    "irsdk_reader",
    "webview",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr",
    "pythonnet",
]

a = Analysis(
    [str(ROOT / "app" / "desktop_app.py")],
    pathex=[str(ROOT / "app")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "test", "pdb"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="EOR_Broadcast",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "icons" / "eor_app.ico"),
)
