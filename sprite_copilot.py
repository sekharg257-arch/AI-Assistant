"""Sprite Proactive Context Monitor & Co-Pilot (zero focus-steal 4s active-window observer)."""

from __future__ import annotations

import ctypes
import threading
import time
from typing import Any


IGNORED_TITLES = ("SPRITE AI OS", "SPRITE HOLOGRAPHIC HUD", "SPRITE OVERLAY")


def get_foreground_window_title() -> str:
    """Read active Windows foreground window title without stealing focus."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return str(buf.value or "").strip()
    except Exception:
        return ""


def classify_window_context(title: str) -> str:
    """Classify window title into dev, terminal, browser, docs, or general."""
    low = title.lower()
    if any(k in low for k in ("visual studio code", "vscode", "antigravity", "cursor", "pycharm", ".py", ".js", ".ts")):
        return "dev"
    if any(k in low for k in ("powershell", "windows terminal", "command prompt", "cmd.exe", "bash", "wsl")):
        return "terminal"
    if any(k in low for k in ("chrome", "edge", "firefox", "github", "stackoverflow", "youtube", "localhost", "127.0.0.1")):
        return "browser"
    if any(k in low for k in (".pdf", "adobe", "word", "notepad", "obsidian", "notion", "markdown")):
        return "docs"
    return "general"


def build_hints_for_title(title: str) -> dict[str, Any]:
    """Return subtle visual quick-action chips for the given window title."""
    ctx = classify_window_context(title)
    if ctx == "dev":
        chips = [
            {"label": "Explain active code", "command": "what am I looking at", "mode": "screen"},
            {"label": "Inspect git status", "command": "inspect git workspace", "mode": "chat"},
            {"label": "Save notes to vault", "command": "what am I looking at and then save it to my vault", "mode": "chat"},
        ]
    elif ctx == "terminal":
        chips = [
            {"label": "Inspect terminal error", "command": "what am I looking at", "mode": "screen"},
            {"label": "Run Doctor", "command": "__doctor__", "mode": "doctor"},
            {"label": "Save log to vault", "command": "what am I looking at and then save it to my vault", "mode": "chat"},
        ]
    elif ctx == "browser":
        chips = [
            {"label": "Explain page", "command": "what am I looking at", "mode": "screen"},
            {"label": "Save summary to vault", "command": "what am I looking at and then save it to my vault", "mode": "chat"},
        ]
    elif ctx == "docs":
        chips = [
            {"label": "Read & summarize", "command": "read my screen", "mode": "screen"},
            {"label": "Save to vault", "command": "what am I looking at and then save it to my vault", "mode": "chat"},
        ]
    else:
        chips = [
            {"label": "What I See", "command": "what am I looking at", "mode": "screen"},
            {"label": "Check Camera", "command": "open cam", "mode": "cam"},
        ]
    return {"context": ctx, "window_title": title, "chips": chips}


class SpriteCopilot:
    """Low-CPU 4s polling daemon remembering the user's actual active workspace window."""

    def __init__(self, poll_seconds: float = 4.0) -> None:
        self.poll_seconds = max(1.0, float(poll_seconds))
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_work_window = ""
        self.last_updated = 0.0

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="SpriteCopilotObserver")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def poll_once(self) -> str:
        title = get_foreground_window_title()
        if title and not any(ig in title.upper() for ig in IGNORED_TITLES):
            with self._lock:
                self.last_work_window = title
                self.last_updated = time.time()
        return self.last_work_window

    def _loop(self) -> None:
        while self._running:
            try:
                self.poll_once()
            except Exception:
                pass
            time.sleep(self.poll_seconds)

    def get_proactive_hint(self, window_title: str | None = None) -> dict[str, Any]:
        if window_title is None:
            current = self.poll_once()
        else:
            current = window_title
        return build_hints_for_title(current)


COPILOT = SpriteCopilot(poll_seconds=4.0)
