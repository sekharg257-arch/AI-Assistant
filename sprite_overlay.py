"""Project Sprite Floating Always-On-Top Screen Overlay (pywebview primary + tkinter fallback)."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Any

import psutil


BASE_DIR = Path(__file__).resolve().parent
PID_PATH = BASE_DIR / "sprite_overlay.pid"
OVERLAY_URL = "http://127.0.0.1:8765/?overlay=1"
FULL_HUD_URL = "http://127.0.0.1:8765/"
HEALTH_URL = "http://127.0.0.1:8765/api/health"


def _screen_dimensions() -> tuple[int, int]:
    try:
        user32 = ctypes.windll.user32
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
    except Exception:
        return 1920, 1080


def compute_overlay_geometry(corner: str = "bottom-right", width: int = 390, height: int = 190) -> tuple[int, int, int, int]:
    """Return (x, y, width, height) docked cleanly to top-right or bottom-right."""
    sw, sh = _screen_dimensions()
    margin_x = 18
    x = max(0, sw - width - margin_x)
    if corner.strip().lower() == "top-right":
        y = 18
    else:
        y = max(0, sh - height - 64)
    return x, y, width, height


def is_overlay_running() -> tuple[bool, int | None]:
    if not PID_PATH.exists():
        return False, None
    try:
        pid = int(PID_PATH.read_text(encoding="utf-8").strip())
        if pid != os.getpid() and psutil.pid_exists(pid):
            proc = psutil.Process(pid)
            if "python" in proc.name().lower():
                return True, pid
    except Exception:
        pass
    return False, None


def stop_overlay_process() -> bool:
    stopped = False
    running, pid = is_overlay_running()
    if running and pid:
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
            stopped = True
        except Exception:
            pass
    # Clean up any orphaned --overlay processes cleanly so zero ghosts remain
    me = os.getpid()
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if p.info["pid"] == me:
                continue
            cmd = " ".join(p.info.get("cmdline") or []).lower()
            if ("sprite_app.py" in cmd and "--overlay" in cmd) or ("sprite_overlay.py" in cmd and "--dry-run" not in cmd):
                p.terminate()
                try:
                    p.wait(timeout=1.0)
                except Exception:
                    p.kill()
                stopped = True
        except Exception:
            continue
    PID_PATH.unlink(missing_ok=True)
    return stopped


def wait_for_hud(timeout_sec: float = 8.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=1.0) as resp:
                if getattr(resp, "status", 0) == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def _launch_full_hud() -> None:
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        if Path(cand).exists():
            subprocess.Popen([cand, f"--app={FULL_HUD_URL}"], shell=False)
            return
    webbrowser.open(FULL_HUD_URL)


def run_tkinter_overlay(corner: str = "bottom-right") -> None:
    """Frameless always-on-top tkinter overlay fallback with What I See, Cam, Mic & Full HUD controls."""
    import tkinter as tk

    x, y, w, h = compute_overlay_geometry(corner=corner)
    root = tk.Tk()
    root.title("SPRITE OVERLAY")
    root.geometry(f"{w}x{h}+{x}+{y}")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.94)
    root.configure(bg="#0a0b0e", highlightbackground="#ff5500", highlightthickness=1)

    drag_state = {"x": 0, "y": 0, "alpha": 0.94, "mini": False}

    def start_drag(ev: Any) -> None:
        drag_state["x"] = ev.x
        drag_state["y"] = ev.y

    def do_drag(ev: Any) -> None:
        nx = root.winfo_x() + ev.x - drag_state["x"]
        ny = root.winfo_y() + ev.y - drag_state["y"]
        root.geometry(f"+{nx}+{ny}")

    header = tk.Frame(root, bg="#12141a", height=30)
    header.pack(fill=tk.X)
    header.bind("<ButtonPress-1>", start_drag)
    header.bind("<B1-Motion>", do_drag)

    title_lbl = tk.Label(
        header,
        text="SPRITE // OVERLAY",
        fg="#ff5500",
        bg="#12141a",
        font=("Segoe UI", 9, "bold"),
    )
    title_lbl.pack(side=tk.LEFT, padx=8, pady=4)
    title_lbl.bind("<ButtonPress-1>", start_drag)
    title_lbl.bind("<B1-Motion>", do_drag)

    tier_lbl = tk.Label(header, text="T1", fg="#f5f7fa", bg="#26140c", font=("Segoe UI", 8, "bold"), padx=6)
    tier_lbl.pack(side=tk.LEFT, padx=4)

    def toggle_alpha() -> None:
        drag_state["alpha"] = 0.72 if drag_state["alpha"] > 0.8 else 0.94
        root.attributes("-alpha", drag_state["alpha"])

    def toggle_mini() -> None:
        drag_state["mini"] = not drag_state["mini"]
        nh = 74 if drag_state["mini"] else h
        root.geometry(f"{w}x{nh}+{root.winfo_x()}+{root.winfo_y()}")

    def close_tk_overlay() -> None:
        PID_PATH.unlink(missing_ok=True)
        try:
            root.destroy()
        except Exception:
            pass

    tk.Button(header, text="x", command=close_tk_overlay, fg="#ff6b6b", bg="#12141a", bd=0, padx=6).pack(side=tk.RIGHT)
    tk.Button(header, text="_", command=toggle_mini, fg="#9aa3b2", bg="#12141a", bd=0, padx=6).pack(side=tk.RIGHT)
    tk.Button(header, text="Fade", command=toggle_alpha, fg="#ff8800", bg="#12141a", bd=0, padx=6).pack(side=tk.RIGHT)

    summary_var = tk.StringVar(value="Ready. Click 'What I See' or say 'Sprite, what am I looking at?'")
    summary = tk.Label(
        root,
        textvariable=summary_var,
        fg="#f5f7fa",
        bg="#12141a",
        wraplength=w - 28,
        justify=tk.LEFT,
        anchor="nw",
        font=("Segoe UI", 9),
        padx=10,
        pady=8,
    )
    summary.pack(fill=tk.BOTH, expand=True, padx=8, pady=(6, 4))

    btn_bar = tk.Frame(root, bg="#0a0b0e")
    btn_bar.pack(fill=tk.X, padx=8, pady=(2, 8))

    def call_api_async(path: str, payload: dict[str, Any] | None = None, label: str = "Analyzing...") -> None:
        summary_var.set(label)

        def _work() -> None:
            try:
                data = json.dumps(payload or {}).encode("utf-8")
                req = urllib.request.Request(
                    f"http://127.0.0.1:8765{path}",
                    data=data,
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=35.0) as resp:
                    body = json.loads(resp.read().decode("utf-8", errors="ignore"))
                txt = str(body.get("description") or body.get("message") or body.get("summary") or "Done.")
                tier = str(body.get("tier") or "T2")
                root.after(0, lambda: (tier_lbl.config(text=tier), summary_var.set(txt[:260])))
            except Exception as exc:
                root.after(0, lambda: summary_var.set(f"HUD offline or busy: {exc}"))

        threading.Thread(target=_work, daemon=True).start()

    bcfg = {"fg": "#f5f7fa", "bg": "#1a1310", "activebackground": "#ff5500", "bd": 1, "font": ("Segoe UI", 8, "bold"), "pady": 4}
    tk.Button(btn_bar, text="What I See", command=lambda: call_api_async("/api/what_i_see", {"mode": "screen"}, "Reading your screen..."), **bcfg).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
    tk.Button(btn_bar, text="Look Cam", command=lambda: call_api_async("/api/camera", {"prompt": "What are you seeing right now?"}, "Checking webcam..."), **bcfg).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
    tk.Button(btn_bar, text="Mic", command=lambda: call_api_async("/api/mic_test", {}, "Checking mic..."), **bcfg).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
    tk.Button(btn_bar, text="Full HUD", command=_launch_full_hud, **bcfg).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)

    root.mainloop()


def run_pywebview_overlay(corner: str = "bottom-right") -> None:
    """Launch compact always-on-top pywebview widget pointed at http://127.0.0.1:8765/?overlay=1."""
    import webview

    x, y, w, h = compute_overlay_geometry(corner=corner)
    win = webview.create_window(
        title="SPRITE OVERLAY",
        url=OVERLAY_URL,
        width=w,
        height=h,
        x=x,
        y=y,
        frameless=True,
        on_top=True,
        easy_drag=True,
        resizable=True,
    )
    _ = win
    webview.start()


def launch_overlay_background(corner: str = "bottom-right") -> dict[str, Any]:
    """Spawn sprite_overlay.py silently in pythonw if not already running."""
    running, pid = is_overlay_running()
    if running:
        return {"ok": True, "running": True, "pid": pid, "already_running": True}

    pyw = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw if pyw.exists() else Path(sys.executable))
    app_script = BASE_DIR / "sprite_app.py"
    target_script = str(app_script if app_script.exists() else Path(__file__).resolve())
    cmd = [exe, target_script, "--overlay", "--corner", corner] if app_script.exists() else [exe, target_script, "--corner", corner]
    proc = subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
    )
    return {"ok": True, "running": True, "pid": proc.pid, "already_running": False}


def main() -> int:
    parser = argparse.ArgumentParser(description="Project Sprite Floating Screen Overlay")
    parser.add_argument("--corner", choices=["bottom-right", "top-right"], default="bottom-right")
    parser.add_argument("--tk-fallback", action="store_true", help="Force frameless tkinter fallback")
    parser.add_argument("--dry-run", action="store_true", help="Verify overlay geometry and engine without opening window")
    args = parser.parse_args()

    geom = compute_overlay_geometry(corner=args.corner)
    if args.dry_run:
        has_wv = False
        try:
            import webview  # noqa: F401

            has_wv = True
        except Exception:
            pass
        print(json.dumps({"ok": True, "geometry": geom, "pywebview": has_wv, "url": OVERLAY_URL}))
        return 0

    running, _pid = is_overlay_running()
    if running:
        return 0

    PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    wait_for_hud(timeout_sec=8.0)
    try:
        if not args.tk_fallback:
            try:
                run_pywebview_overlay(corner=args.corner)
                return 0
            except Exception:
                pass
        run_tkinter_overlay(corner=args.corner)
        return 0
    finally:
        PID_PATH.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
