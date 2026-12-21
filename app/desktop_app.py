"""
Elbows Out Racing — Standalone Desktop Broadcast Suite (.exe entrypoint)

Launches the local 2560x1440 OBS Browser Source HTTP server + 60 Hz iRacing shared-memory
telemetry bridge in the background, and displays the Series Hub & Director Consoles inside
a native Windows desktop window (Edge WebView2 via pywebview).

OBS Browser Source URLs (remain active while the app is open):
  - MX-5 (Miata Open) : http://127.0.0.1:8080/mx5/overlay   (2560 x 1440)
  - IMSA Invitational : http://127.0.0.1:8080/imsa/overlay  (2560 x 1440)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
import urllib.request

_APP_DIR = os.path.dirname(os.path.abspath(__file__))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import broadcast_server


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "ElbowsOutRacing.BroadcastSuite.1"
        )
    except Exception:
        pass


def _is_eor_server_running(host: str, port: int) -> bool:
    url = f"http://{host}:{port}/api/status"
    try:
        with urllib.request.urlopen(url, timeout=1.0) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
                return isinstance(payload, dict) and "series" in payload
    except Exception:
        return False
    return False


def _start_or_attach_server(host: str, preferred_port: int):
    """
    Start the local OBS HTTP + telemetry server on preferred_port.
    - If preferred_port already hosts an active EOR Broadcast instance, attach to it.
    - If preferred_port is busy with another program, automatically bind the next free port.
    Returns (active_port, server_or_none, stop_event_or_none).
    """
    try:
        server, stop_event, _, _ = broadcast_server.start_background_server(host, preferred_port)
        return preferred_port, server, stop_event
    except OSError:
        if _is_eor_server_running(host, preferred_port):
            return preferred_port, None, None
        for candidate in range(preferred_port + 1, preferred_port + 25):
            try:
                server, stop_event, _, _ = broadcast_server.start_background_server(host, candidate)
                return candidate, server, stop_event
            except OSError:
                continue
        raise


def _wait_until_ready(host: str, port: int, timeout_sec: float = 5.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if _is_eor_server_running(host, port):
            return
        time.sleep(0.08)


def main() -> None:
    parser = argparse.ArgumentParser(description="Elbows Out Racing Broadcast Suite")
    parser.add_argument("--host", default="127.0.0.1", help="Local bind host (default: 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=broadcast_server.PORT,
        help=f"Local OBS server port (default: {broadcast_server.PORT})",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run only the local OBS HTTP server without opening the desktop window.",
    )
    args = parser.parse_args()

    _set_windows_app_id()
    active_port, server, stop_event = _start_or_attach_server(args.host, args.port)
    _wait_until_ready(args.host, active_port)

    hub_url = f"http://{args.host}:{active_port}/"

    if args.headless:
        print(f"EOR Broadcast Server running headless at {hub_url}")
        print(f"  MX-5 OBS Overlay : http://{args.host}:{active_port}/mx5/overlay")
        print(f"  IMSA OBS Overlay : http://{args.host}:{active_port}/imsa/overlay")
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass
        finally:
            if server is not None:
                broadcast_server.stop_background_server(server, stop_event)
        return

    import webview

    window = webview.create_window(
        title="Elbows Out Racing — Broadcast Suite",
        url=hub_url,
        width=1540,
        height=940,
        min_size=(1100, 700),
        background_color="#0c0e13",
        resizable=True,
    )

    try:
        webview.start(gui="edgechromium", debug=False)
    finally:
        if server is not None:
            broadcast_server.stop_background_server(server, stop_event)


if __name__ == "__main__":
    main()
