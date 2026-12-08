"""Sprite AI OS — Standalone Native Windows Desktop App & Floating Always-On-Top Overlay."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Any

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
if sys.stdout is None:
    sys.stdout = open(Path(__file__).resolve().parent / "sprite_app.log", "a", encoding="utf-8", buffering=1)
if sys.stderr is None:
    sys.stderr = sys.stdout

import psutil
import uvicorn

from sprite_overlay import (
    PID_PATH as OVERLAY_PID_PATH,
    compute_overlay_geometry,
    is_overlay_running,
    run_tkinter_overlay,
    wait_for_hud,
)


BASE_DIR = Path(__file__).resolve().parent
HOST = os.environ.get("SPRITE_BIND_HOST", "127.0.0.1")
PORT = 8765
UI_URL = f"http://127.0.0.1:{PORT}"
APP_TITLE = "Sprite AI OS"
OVERLAY_TITLE = "SPRITE OVERLAY"
APP_WIDTH = 1280
APP_HEIGHT = 760
OVERLAY_WIDTH = 390
OVERLAY_HEIGHT = 190
OVERLAY_URL = f"{UI_URL}/?overlay=1"


def _is_port_live(port: int = PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _focus_existing_window(title: str) -> bool:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if hwnd:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            else:
                user32.ShowWindow(hwnd, 5)  # SW_SHOW (unhides from tray if SW_HIDE)
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def _post_local_json(path: str, payload: dict[str, Any] | None = None, timeout: float = 3.0) -> dict[str, Any]:
    try:
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            f"{UI_URL}{path}",
            data=data,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def restore_existing_instance(open_overlay: bool = False, corner: str = "bottom-right") -> dict[str, Any]:
    """If port 8765 is already live in tray/headless, restore Sprite AI OS window without spawning duplicates."""
    if not _is_port_live(PORT):
        return {"live": False, "restored": False}
    wait_for_hud(timeout_sec=3.0)
    res = _post_local_json("/api/app/open", {"spawn_if_missing": False}, timeout=3.0)
    focused = _focus_existing_window(APP_TITLE)
    restored = bool(res.get("restored") or res.get("has_window") or focused)
    if open_overlay and restored:
        _post_local_json("/api/overlay", {"action": "open", "corner": corner}, timeout=3.0)
    return {"live": True, "restored": restored, "focused": focused, "response": res}


def _apply_win11_dark_titlebar(title: str) -> None:
    """Enable Windows 11 DWM immersive dark mode and #0a0b0e caption bar cleanly."""
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = 0
        for _ in range(25):
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return
        val = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 20H1)
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
        # DWMWA_CAPTION_COLOR = 35, COLORREF = 0x00BBGGRR (#0a0b0e -> 0x000e0b0a)
        caption = ctypes.c_int(0x000E0B0A)
        dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
    except Exception:
        pass


def ensure_backend_server() -> threading.Thread | None:
    """Start FastAPI HUD backend in background thread if port 8765 is not already bound."""
    if _is_port_live(PORT):
        wait_for_hud(timeout_sec=4.0)
        return None

    from sprite_ui import app

    srv_thread = threading.Thread(
        target=lambda: uvicorn.run(app, host=HOST, port=PORT, log_level="warning", log_config=None),
        daemon=True,
        name="SpriteAppBackend",
    )
    srv_thread.start()
    wait_for_hud(timeout_sec=12.0)
    return srv_thread


def _find_edge_or_chrome() -> str | None:
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge.exe"),
        shutil.which("chrome.exe"),
    ):
        if cand and Path(cand).exists():
            return str(cand)
    return None


def launch_overlay_from_app(corner: str = "bottom-right") -> None:
    running, _ = is_overlay_running()
    if running:
        return
    pyw = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw if pyw.exists() else Path(sys.executable))
    subprocess.Popen(
        [exe, str(Path(__file__).resolve()), "--overlay", "--corner", corner],
        cwd=str(BASE_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
    )


class _OverlayJsApi:
    """Native JS-to-pywebview bridge so frameless overlay Close/Fade always respond immediately."""

    def __init__(self, win: Any = None) -> None:
        self._win = win
        self._faded = False

    def bind_window(self, win: Any) -> None:
        self._win = win

    def close_overlay(self) -> dict[str, Any]:
        OVERLAY_PID_PATH.unlink(missing_ok=True)
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
        threading.Timer(0.25, lambda: os._exit(0)).start()
        return {"ok": True, "closed": True}

    def toggle_fade(self) -> dict[str, Any]:
        self._faded = not self._faded
        return {"ok": True, "faded": self._faded}


def run_overlay_mode(corner: str = "bottom-right") -> int:
    running, _ = is_overlay_running()
    if running:
        _focus_existing_window(OVERLAY_TITLE)
        return 0

    OVERLAY_PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    ensure_backend_server()
    x, y, w, h = compute_overlay_geometry(corner=corner, width=OVERLAY_WIDTH, height=OVERLAY_HEIGHT)
    try:
        try:
            import webview

            js_api = _OverlayJsApi()
            ov_win = webview.create_window(
                title=OVERLAY_TITLE,
                url=OVERLAY_URL,
                width=w,
                height=h,
                x=x,
                y=y,
                frameless=True,
                on_top=True,
                easy_drag=False,
                resizable=True,
                background_color="#07080b",
                js_api=js_api,
            )
            js_api.bind_window(ov_win)
            ov_win.events.closing += lambda: OVERLAY_PID_PATH.unlink(missing_ok=True)
            webview.start()
            return 0
        except Exception:
            run_tkinter_overlay(corner=corner)
            return 0
    finally:
        OVERLAY_PID_PATH.unlink(missing_ok=True)


_QUIT_REQUESTED = threading.Event()


def _is_tray_running() -> bool:
    tray_pid = BASE_DIR / "sprite_tray.pid"
    if not tray_pid.exists():
        return False
    try:
        pid = int(tray_pid.read_text(encoding="utf-8").strip())
        if psutil.pid_exists(pid) and "python" in psutil.Process(pid).name().lower():
            return True
    except Exception:
        pass
    return False


def run_main_app(no_overlay: bool = False, corner: str = "bottom-right", no_tray: bool = False) -> int:
    want_overlay = not no_overlay and os.environ.get("SPRITE_NO_OVERLAY", "0") != "1"
    if _is_port_live(PORT):
        restore = restore_existing_instance(open_overlay=want_overlay, corner=corner)
        if restore.get("restored"):
            return 0

    backend_thread = ensure_backend_server()

    if _focus_existing_window(APP_TITLE):
        if want_overlay:
            launch_overlay_from_app(corner=corner)
        return 0

    if want_overlay:
        threading.Timer(1.2, launch_overlay_from_app, kwargs={"corner": corner}).start()

    tray = None
    main_win = None

    def _window_ctrl(cmd: str) -> bool:
        nonlocal main_win
        if main_win is None:
            return False
        if cmd == "show":
            try:
                main_win.show()
                main_win.restore()
            except Exception:
                pass
            _focus_existing_window(APP_TITLE)
            return True
        if cmd == "hide":
            try:
                main_win.hide()
            except Exception:
                pass
            return True
        return False

    def _quit_everything() -> None:
        _QUIT_REQUESTED.set()
        try:
            from sprite_ui import runtime

            runtime.shutdown_completely()
        except Exception:
            _post_local_json("/api/shutdown", {}, timeout=1.5)
        try:
            if main_win is not None:
                main_win.destroy()
        except Exception:
            pass
        try:
            if tray is not None:
                tray.stop()
        except Exception:
            pass
        os._exit(0)

    try:
        from sprite_ui import runtime

        runtime.register_app_controller(window_cb=_window_ctrl, shutdown_cb=lambda: (_QUIT_REQUESTED.set(), tray.stop() if tray else None))
    except Exception:
        pass

    if not no_tray and not _is_tray_running():
        try:
            from sprite_tray import SpriteTrayDaemon

            tray = SpriteTrayDaemon(
                on_open_app=lambda: _window_ctrl("show"),
                on_toggle_overlay=lambda: _post_local_json("/api/overlay", {"action": "toggle", "corner": corner}),
                on_look_screen=lambda: _post_local_json("/api/what_i_see", {"mode": "screen", "speak": True}, timeout=25.0),
                on_toggle_mic=lambda: _post_local_json("/api/mic_toggle", {}),
                on_run_doctor=lambda: _post_local_json("/api/doctor", {}, timeout=12.0),
                on_quit=_quit_everything,
            )
            tray.start_background()
        except Exception:
            tray = None

    try:
        import webview

        main_win = webview.create_window(
            title=APP_TITLE,
            url=UI_URL,
            width=APP_WIDTH,
            height=APP_HEIGHT,
            resizable=True,
            frameless=False,
            background_color="#0a0b0e",
        )

        def _on_main_closing() -> bool:
            if _QUIT_REQUESTED.is_set():
                return True
            try:
                main_win.hide()
            except Exception:
                pass
            # pywebview Event.set treats False return value as "cancel window destruction" (hide to System Tray)
            return False

        main_win.events.closing += _on_main_closing
        webview.start(func=lambda: _apply_win11_dark_titlebar(APP_TITLE))
        return 0
    except Exception:
        browser = _find_edge_or_chrome()
        if browser:
            subprocess.Popen([browser, f"--app={UI_URL}"], shell=False)
        else:
            webbrowser.open(UI_URL)
        # Keep in-process FastAPI server / tray alive until Quit is clicked
        while not _QUIT_REQUESTED.is_set():
            if backend_thread is not None and not backend_thread.is_alive() and tray is None:
                break
            time.sleep(0.5)
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sprite AI OS Native Windows Desktop App")
    parser.add_argument("--overlay", action="store_true", help="Launch compact bottom-right always-on-top Command Pill overlay (390x190)")
    parser.add_argument("--corner", choices=["bottom-right", "top-right"], default="bottom-right")
    parser.add_argument("--no-overlay", action="store_true", help="Skip spawning floating overlay alongside main app")
    parser.add_argument("--no-tray", action="store_true", help="Skip registering System Tray icon")
    parser.add_argument("--dry-run", action="store_true", help="Validate app & overlay geometry without opening windows")
    args = parser.parse_args()

    if args.dry_run:
        has_wv = False
        try:
            import webview  # noqa: F401

            has_wv = True
        except Exception:
            pass
        if args.overlay:
            geom = compute_overlay_geometry(corner=args.corner, width=OVERLAY_WIDTH, height=OVERLAY_HEIGHT)
            print(json.dumps({"ok": True, "mode": "overlay", "title": OVERLAY_TITLE, "geometry": geom, "url": OVERLAY_URL, "pywebview": has_wv}))
        else:
            print(json.dumps({"ok": True, "mode": "app", "title": APP_TITLE, "width": APP_WIDTH, "height": APP_HEIGHT, "url": UI_URL, "pywebview": has_wv}))
        return 0

    if args.overlay:
        return run_overlay_mode(corner=args.corner)
    return run_main_app(no_overlay=args.no_overlay, corner=args.corner, no_tray=args.no_tray)


if __name__ == "__main__":
    raise SystemExit(main())
