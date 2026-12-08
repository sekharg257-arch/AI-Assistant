"""Sprite Windows Daily Work Navigator: App Launch, Window Control, Screenshots, and Telemetry."""

from __future__ import annotations

from datetime import datetime
import ctypes
import difflib
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import quote_plus
import webbrowser

import psutil

from sprite_brain import probe_all_sprite_llms
from sprite_ml_tools import analyze_log_file, summarize_csv_for_speech
from sprite_safety import SAFETY_GATE, is_destructive_command, record_undo_entry
from sprite_vision import analyze_screen, capture_screen_base64
from sprite_voice import find_voice_access_path

try:
    from send2trash import send2trash  # type: ignore
except Exception:  # pragma: no cover
    send2trash = None  # type: ignore

try:
    import uiautomation as auto  # type: ignore
except Exception:  # pragma: no cover
    auto = None  # type: ignore

try:
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.05
except Exception:  # pragma: no cover
    pyautogui = None

try:
    import pygetwindow as gw
except Exception:  # pragma: no cover
    gw = None

try:
    import pyperclip
except Exception:  # pragma: no cover
    pyperclip = None

try:
    from pywinauto import Desktop
except Exception:  # pragma: no cover
    Desktop = None


BASE_DIR = Path(__file__).resolve().parent
NOTES_DIR = BASE_DIR / "notes"
SCREENSHOT_DIR = BASE_DIR / "screenshots"


def read_gpu_telemetry() -> str:
    """Query NVIDIA RTX 3050 VRAM & GPU utilization via nvidia-smi if present."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return "GPU: nvidia-smi unavailable"
    try:
        proc = subprocess.run(
            [
                smi,
                "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
        line = (proc.stdout or "").strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 5:
            return f"GPU {parts[0]}: {parts[1]}/{parts[2]} MiB VRAM ({parts[3]}% load, {parts[4]}C)"
        return f"GPU: {line}"
    except Exception as exc:
        return f"GPU probe failed: {exc}"


class SpriteNavigator:
    """Desktop work navigator for instant app launch, window control, media, and telemetry."""

    DIRECT_WEBSITE_MAP: dict[str, str] = {
        "youtube": "https://www.youtube.com",
        "gmail": "https://mail.google.com",
        "github": "https://github.com",
        "whatsapp": "https://web.whatsapp.com",
        "calendar": "https://calendar.google.com",
        "chatgpt": "https://chatgpt.com",
        "gemini": "https://gemini.google.com",
        "google": "https://www.google.com",
        "wikipedia": "https://en.wikipedia.org",
    }

    DIRECT_APP_MAP: dict[str, tuple[str, list[str]]] = {
        "notepad": ("exe", ["notepad.exe"]),
        "chrome": (
            "exe",
            [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                "chrome.exe",
            ],
        ),
        "msedge": (
            "exe",
            [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                "msedge.exe",
            ],
        ),
        "edge": (
            "exe",
            [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                "msedge.exe",
            ],
        ),
        "vscode": (
            "exe",
            [
                str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Microsoft VS Code" / "Code.exe"),
                r"C:\Program Files\Microsoft VS Code\Code.exe",
                "code.cmd",
                "code",
            ],
        ),
        "code": (
            "exe",
            [
                str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Microsoft VS Code" / "Code.exe"),
                r"C:\Program Files\Microsoft VS Code\Code.exe",
                "code.cmd",
                "code",
            ],
        ),
        "explorer": ("exe", ["explorer.exe"]),
        "cmd": ("exe", ["cmd.exe"]),
        "powershell": ("exe", ["powershell.exe"]),
        "terminal": ("exe", ["wt.exe", "cmd.exe"]),
        "calculator": ("exe", ["calc.exe"]),
        "calc": ("exe", ["calc.exe"]),
        "camera": ("uri", ["microsoft.windows.camera:"]),
        "cam": ("uri", ["microsoft.windows.camera:"]),
        "settings": ("uri", ["ms-settings:"]),
        "taskmanager": ("exe", ["taskmgr.exe"]),
        "antigravity": (
            "exe",
            [
                str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "antigravity" / "Antigravity.exe"),
                "antigravity",
            ],
        ),
        "voiceaccess": ("exe", [find_voice_access_path() or "voiceaccess.exe"]),
    }

    APP_HINTS: dict[str, str] = {
        "vscode": "Visual Studio Code",
        "code": "Visual Studio Code",
        "notepad": "Notepad",
        "chrome": "Chrome",
        "msedge": "Edge",
        "edge": "Edge",
        "explorer": "File Explorer",
        "cmd": "Command Prompt",
        "powershell": "PowerShell",
        "terminal": "Terminal",
        "calculator": "Calculator",
        "calc": "Calculator",
        "settings": "Settings",
        "taskmanager": "Task Manager",
        "antigravity": "Antigravity",
        "voiceaccess": "Voice access",
    }

    _start_menu_cache: dict[str, str] | None = None

    @classmethod
    def _get_start_menu_index(cls, refresh: bool = False) -> dict[str, str]:
        if cls._start_menu_cache is not None and not refresh:
            return cls._start_menu_cache
        index: dict[str, str] = {}
        roots = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for root in roots:
            if not root.exists():
                continue
            for lnk in root.rglob("*.lnk"):
                index.setdefault(lnk.stem.lower(), str(lnk))
        cls._start_menu_cache = index
        return index

    def resolve_app_target(self, app_name: str) -> tuple[str, str]:
        """Deterministically resolve app_name to (kind, target) via direct map or Start Menu .lnk."""
        raw = app_name.strip()
        key = raw.lower().replace(" ", "")
        aliases = {
            "voiceaccess": "voiceaccess",
            "fileexplorer": "explorer",
            "files": "explorer",
            "microsoftedge": "msedge",
            "edgebrowser": "msedge",
            "visualstudiocode": "vscode",
            "windowsterminal": "terminal",
            "wt": "terminal",
            "windowssettings": "settings",
            "taskmgr": "taskmanager",
        }
        key = aliases.get(key, key)
        if key in self.DIRECT_WEBSITE_MAP:
            return "url", self.DIRECT_WEBSITE_MAP[key]
        if key in self.DIRECT_APP_MAP:
            kind, candidates = self.DIRECT_APP_MAP[key]
            if kind == "uri":
                return "uri", candidates[0]
            for cand in candidates:
                resolved = cand if Path(cand).exists() else shutil.which(cand)
                if resolved:
                    return "exe", resolved

        menu = self._get_start_menu_index()
        needle = raw.lower()
        if needle in menu:
            return "lnk", menu[needle]
        substr_hits = [name for name in menu if needle in name]
        if substr_hits:
            best = min(substr_hits, key=len)
            return "lnk", menu[best]
        close = difflib.get_close_matches(needle, list(menu.keys()), n=1, cutoff=0.6)
        if close:
            return "lnk", menu[close[0]]
        return "shell", raw

    def _require_gui(self) -> None:
        if pyautogui is None:
            raise RuntimeError("pyautogui unavailable.")

    def focus_window(self, title_sub: str, allow_uia: bool = True) -> str | None:
        needle = title_sub.strip().lower()
        if not needle:
            return None
        if gw is not None:
            for w in gw.getAllWindows():
                if w.title and needle in w.title.lower():
                    try:
                        if w.isMinimized:
                            w.restore()
                        w.activate()
                        if hasattr(w, "_hWnd") and w._hWnd:
                            ctypes.windll.user32.SetForegroundWindow(int(w._hWnd))
                        return f"Focused {w.title}."
                    except Exception:
                        pass
        if allow_uia and Desktop is not None:
            try:
                for w in Desktop(backend="uia").windows():
                    t = w.window_text()
                    if t and needle in t.lower():
                        w.set_focus()
                        return f"Focused {t}."
            except Exception:
                pass
        return None

    def open_app(self, app_name: str, dry_run: bool = False) -> str:
        """Fast-path deterministic launcher (< 150ms): direct map -> Start Menu .lnk -> shell."""
        key = app_name.strip().lower().replace(" ", "")
        hint = self.APP_HINTS.get(key, app_name)
        kind, target = self.resolve_app_target(app_name)
        if dry_run:
            return f"[dry-run] {kind}: {target}"

        if kind != "uri" and key not in ("cmd", "powershell", "notepad", "terminal", "calculator", "calc"):
            focused = self.focus_window(hint, allow_uia=False)
            if focused:
                return focused

        if kind == "url":
            webbrowser.open(target)
            return f"Opened {app_name} ({target})."
        if kind == "uri":
            os.startfile(target)
            return f"Opened {app_name}."
        if kind == "lnk":
            os.startfile(target)
            return f"Launched {Path(target).stem}."
        if kind == "exe":
            subprocess.Popen([target], shell=False)
            return f"Opened {app_name}."
        resolved_shell = shutil.which(target)
        if resolved_shell:
            subprocess.Popen([resolved_shell], shell=False)
            return f"Opened {app_name}."
        if Path(target).exists() or re.match(r"^[a-z][a-z0-9+.-]*:", target, re.IGNORECASE):
            os.startfile(target)
            return f"Opened {app_name}."
        return f"Couldn't find an installed app matching '{app_name}' on this PC."

    def open_url(self, target: str, dry_run: bool = False) -> str:
        """Open a website URL or mapped site in the default browser."""
        clean = target.strip()
        low = clean.lower().replace(" ", "")
        url = self.DIRECT_WEBSITE_MAP.get(low, clean)
        if not re.match(r"^https?://", url, re.IGNORECASE):
            if "." in url and " " not in url:
                url = f"https://{url}"
            else:
                url = f"https://www.google.com/search?q={quote_plus(clean)}"
        if dry_run:
            return f"[dry-run] url: {url}"
        webbrowser.open(url)
        return f"Opened {url} in browser."

    def search_browser(self, engine: str, query: str, dry_run: bool = False) -> str:
        """Search YouTube or Google directly in the default browser."""
        q = quote_plus(query.strip())
        if engine.lower() == "youtube":
            url = f"https://www.youtube.com/results?search_query={q}"
        else:
            url = f"https://www.google.com/search?q={q}"
        if dry_run:
            return f"[dry-run] {engine}: {url}"
        webbrowser.open(url)
        return f"Searching {engine.title()} for {query}."

    def window_action(self, action: str, target: str = "") -> str:
        self._require_gui()
        act = action.lower().strip()
        if act == "focus" and target:
            return self.focus_window(target) or f"Could not find a window named {target}."
        if act == "switch":
            pyautogui.hotkey("alt", "tab")
            return "Switched to the next window."
        if act == "minimize":
            if gw is not None and gw.getActiveWindow():
                gw.getActiveWindow().minimize()
            else:
                pyautogui.hotkey("win", "down")
            return "Minimized active window."
        if act == "maximize":
            if gw is not None and gw.getActiveWindow():
                gw.getActiveWindow().maximize()
            else:
                pyautogui.hotkey("win", "up")
            return "Maximized active window."
        if act == "close":
            pyautogui.hotkey("alt", "f4")
            return "Closed active window."
        if act in ("snap_left", "snap left"):
            pyautogui.hotkey("win", "left")
            return "Snapped active window left."
        if act in ("snap_right", "snap right"):
            pyautogui.hotkey("win", "right")
            return "Snapped active window right."
        return f"Unknown window action: {action}."

    def scroll(self, direction: str, amount: int = 500) -> str:
        self._require_gui()
        delta = abs(int(amount))
        pyautogui.scroll(-delta if direction.lower() == "down" else delta)
        return f"Scrolled {direction.lower()}."

    def type_text(self, text: str, press_enter: bool = False) -> str:
        self._require_gui()
        if pyperclip is not None:
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
        else:
            pyautogui.write(text, interval=0.01)
        if press_enter:
            pyautogui.press("enter")
        return "Typed your text."

    def press_key(self, key: str = "enter") -> str:
        self._require_gui()
        pyautogui.press(key.strip().lower() or "enter")
        return f"Pressed {key}."

    def press_hotkey(self, keys: list[str] | str) -> str:
        self._require_gui()
        if isinstance(keys, str):
            parts = [k.strip().lower() for k in re.split(r"[+\s,]+", keys) if k.strip()]
        else:
            parts = [str(k).strip().lower() for k in keys if str(k).strip()]
        if not parts:
            return "No hotkey specified."
        pyautogui.hotkey(*parts)
        return f"Pressed hotkey {'+'.join(parts)}."

    def click_at(self, x: int | None = None, y: int | None = None, button: str = "left", clicks: int = 1) -> str:
        self._require_gui()
        btn = button if button in ("left", "right", "middle") else "left"
        if x is not None and y is not None:
            pyautogui.click(int(x), int(y), clicks=max(1, int(clicks)), button=btn)
            return f"Clicked ({x}, {y})."
        pyautogui.click(clicks=max(1, int(clicks)), button=btn)
        return "Clicked at cursor."

    def save_note_to_notepad(self, title: str, content: str) -> str:
        NOTES_DIR.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in title.lower()).strip("_") or "sprite_note"
        out = NOTES_DIR / f"{safe}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        out.write_text(f"{title}\n{'=' * len(title)}\n\n{content}\n", encoding="utf-8")
        subprocess.Popen(["notepad.exe", str(out)], shell=False)
        time.sleep(0.25)
        return f"Saved note to {out} and opened Notepad."

    def volume(self, mode: str, steps: int = 3) -> str:
        self._require_gui()
        m = mode.lower().strip()
        if m == "mute":
            pyautogui.press("volumemute")
            return "Toggled mute."
        key = "volumeup" if m == "up" else "volumedown"
        for _ in range(max(1, int(steps))):
            pyautogui.press(key)
        return f"Volume {m}."

    def take_screenshot(self) -> str:
        self._require_gui()
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        out = SCREENSHOT_DIR / f"sprite_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        img = pyautogui.screenshot()
        img.save(str(out))
        return f"Saved screenshot to {out}."

    def capture_screen_context(self) -> str:
        cap = capture_screen_base64()
        active_title = ""
        if gw is not None and gw.getActiveWindow():
            active_title = gw.getActiveWindow().title or ""
        return (
            f"Captured display in memory ({cap.width}x{cap.height}, {cap.jpeg_bytes // 1024} KB JPEG). "
            f"Active window: {active_title or 'Unknown'}."
        )

    def run_workspace_script(self, script_name: str, args: list[str] | None = None) -> str:
        """Run a Python script safely inside C:\\SpriteAssistant."""
        target = (BASE_DIR / script_name).resolve()
        if not target.is_relative_to(BASE_DIR) or not target.exists() or target.suffix.lower() != ".py":
            return f"Script '{script_name}' was not found inside {BASE_DIR}."
        venv_py = BASE_DIR / ".venv" / "Scripts" / "python.exe"
        py_exe = str(venv_py if venv_py.exists() else Path(os.sys.executable))
        proc = subprocess.run(
            [py_exe, str(target), *(args or [])],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=60,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return out[:450] if out else f"Ran {script_name} (exit {proc.returncode})."

    def read_local_file(self, path: str, max_chars: int = 12000) -> str:
        """Read a local file directly with no confirmation friction."""
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = (BASE_DIR / target).resolve()
        if not target.exists() or not target.is_file():
            return f"File not found: {target}"
        return target.read_text(encoding="utf-8", errors="ignore")[:max_chars]

    def write_local_file(self, path: str, content: str, append: bool = False) -> str:
        """Create or update a local file automatically without prompts."""
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = (BASE_DIR / target).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with open(target, mode, encoding="utf-8") as fh:
            fh.write(content)
        return f"Saved {target} ({len(content)} chars)."

    def list_local_files(self, path: str = ".", pattern: str = "*", limit: int = 50) -> list[str]:
        """List files in any directory under C:\\ or user profile."""
        root = Path(path).expanduser()
        if not root.is_absolute():
            root = (BASE_DIR / root).resolve()
        if not root.exists():
            return []
        return [str(p) for p in list(root.glob(pattern))[:max(1, limit)]]

    def delete_local_path(self, path: str, confirmed: bool = False) -> str:
        """Send a file or directory to Windows Recycle Bin (via send2trash) after SpriteSafetyGate + log Undo Journal."""
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = (BASE_DIR / target).resolve()

        def _do_delete() -> str:
            if not target.exists():
                return f"Target does not exist: {target}"
            if send2trash is not None:
                send2trash(str(target))
                record_undo_entry("delete", str(target), note="Recycled via send2trash")
                return f"Moved to Recycle Bin: {target}"
            return f"Blocked permanent deletion of {target}: send2trash Recycle Bin module is required."

        if not confirmed:
            _item, prompt = SAFETY_GATE.request_confirmation(
                description=f"move {target} to Recycle Bin",
                category="deletion",
                command_payload={"kind": "delete_path", "command": str(target)},
                executor=_do_delete,
            )
            return prompt
        return _do_delete()

    def move_local_path(self, src: str, dst: str) -> str:
        """Move or rename a local file cleanly and record it in undo_journal.jsonl."""
        s = Path(src).expanduser()
        if not s.is_absolute():
            s = (BASE_DIR / s).resolve()
        d = Path(dst).expanduser()
        if not d.is_absolute():
            d = (BASE_DIR / d).resolve()
        if not s.exists():
            return f"Source path not found: {s}"
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(s), str(d))
        record_undo_entry("move", str(s), str(d))
        return f"Moved {s} -> {d} (say 'undo that' to reverse)."

    def uia_interact(self, window_title: str, control_name: str = "", text: str = "", action: str = "click") -> str:
        """Use Windows UI Automation accessibility tree before falling back to pixel/VLM automation."""
        if auto is None:
            return "uiautomation unavailable on this host."
        try:
            win = auto.WindowControl(searchDepth=1, SubName=window_title)
            if not win.Exists(1.0):
                return f"UIA window not found: {window_title}"
            win.SetFocus()
            if control_name:
                ctrl = win.Control(searchDepth=6, SubName=control_name)
                if not ctrl.Exists(1.0):
                    return f"UIA control '{control_name}' not found inside '{window_title}'."
                if action == "type" and text:
                    ctrl.Click(simulateMove=False)
                    ctrl.SendKeys(text)
                    return f"UIA typed into '{control_name}' in '{window_title}'."
                ctrl.Click(simulateMove=False)
                return f"UIA clicked '{control_name}' in '{window_title}'."
            return f"UIA focused '{win.Name}'."
        except Exception as exc:
            return f"UIA interaction error: {exc}"

    def verify_post_action(self, kind: str, target: str) -> dict[str, Any]:
        """Plan-Act-Verify check confirming real OS state after executing an action."""
        k = (kind or "").lower().strip()
        if k in ("file", "path", "write", "move"):
            p = Path(target).expanduser()
            exists = p.exists()
            return {"ok": exists, "verified": exists, "kind": k, "detail": f"Path exists={exists}: {p}"}
        if k in ("delete", "recycle"):
            p = Path(target).expanduser()
            gone = not p.exists()
            return {"ok": gone, "verified": gone, "kind": k, "detail": f"Removed from disk={gone}: {p}"}
        if k in ("window", "app"):
            if gw is not None:
                hits = [w.title for w in gw.getWindowsWithTitle(target) if getattr(w, "title", None)]
                if hits:
                    return {"ok": True, "verified": True, "kind": k, "detail": f"Window active/present: {hits[0]}"}
            return {"ok": False, "verified": False, "kind": k, "detail": f"Window not visible yet: {target}"}
        return {"ok": True, "verified": True, "kind": k, "detail": f"Completed {k}: {target}"}

    def list_windows_and_processes(self, limit: int = 20) -> list[dict[str, Any]]:
        """Inspect running processes and visible window titles."""
        procs: list[dict[str, Any]] = []
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                mem_mb = round((p.info["memory_info"].rss if p.info.get("memory_info") else 0) / (1024 * 1024), 1)
                procs.append({"pid": p.info["pid"], "name": p.info["name"], "mem_mb": mem_mb})
            except Exception:
                continue
        procs.sort(key=lambda x: x["mem_mb"], reverse=True)
        return procs[:max(1, limit)]

    def set_brightness(self, level: int) -> str:
        """Set Windows display brightness (0-100)."""
        pct = max(0, min(100, int(level)))
        ps = (
            f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods)"
            f".WmiSetBrightness(1, {pct})"
        )
        proc = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=6)
        if proc.returncode != 0:
            return f"Display brightness control unavailable on this panel ({(proc.stderr or '').strip()})."
        return f"Set display brightness to {pct}%."

    def open_system_setting(self, area: str) -> str:
        """Open Windows Settings page (wifi, bluetooth, display, sound, power, apps)."""
        mapping = {
            "wifi": "ms-settings:network-wifi",
            "wi-fi": "ms-settings:network-wifi",
            "network": "ms-settings:network-status",
            "bluetooth": "ms-settings:bluetooth",
            "display": "ms-settings:display",
            "sound": "ms-settings:sound",
            "audio": "ms-settings:sound",
            "power": "ms-settings:powersleep",
            "battery": "ms-settings:batterysaver",
            "apps": "ms-settings:appsfeatures",
        }
        uri = mapping.get(area.strip().lower(), "ms-settings:")
        os.startfile(uri)
        return f"Opened Windows {area} settings."

    def power_action(self, action: str, confirmed: bool = False) -> str:
        """Execute system power actions (`lock` immediate; shutdown/restart/sleep/hibernate/logoff gated)."""
        act = action.strip().lower()
        if act == "lock":
            subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"], shell=False)
            return "Locked workstation."

        cmd_map = {
            "shutdown": ["shutdown.exe", "/s", "/t", "5"],
            "shut down": ["shutdown.exe", "/s", "/t", "5"],
            "restart": ["shutdown.exe", "/r", "/t", "5"],
            "reboot": ["shutdown.exe", "/r", "/t", "5"],
            "hibernate": ["shutdown.exe", "/h"],
            "logoff": ["shutdown.exe", "/l"],
            "log off": ["shutdown.exe", "/l"],
            "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
        }
        chosen = cmd_map.get(act)
        if not chosen:
            return f"Unknown power action: {action}."

        def _do_power() -> str:
            subprocess.Popen(chosen, shell=False)
            return f"Initiated system {act}."

        if not confirmed:
            _item, prompt = SAFETY_GATE.request_confirmation(
                description=f"{act} your computer",
                category="power",
                command_payload={"kind": "power", "command": " ".join(chosen)},
                executor=_do_power,
            )
            return prompt
        return _do_power()

    def run_powershell(self, command: str, confirmed: bool = False, timeout: int = 20) -> str:
        """Execute PowerShell command automatically unless destructive (deletion / power state)."""
        cmd = command.strip()
        if not cmd:
            return "Empty PowerShell command."

        def _exec_ps() -> str:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", cmd],
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            out = (proc.stdout or proc.stderr or "").strip()
            return out[:800] if out else f"PowerShell exited {proc.returncode}."

        destructive, cat, desc = is_destructive_command(cmd)
        if destructive and not confirmed:
            _item, prompt = SAFETY_GATE.request_confirmation(
                description=desc,
                category=cat,
                command_payload={"kind": "powershell", "command": cmd},
                executor=_exec_ps,
            )
            return prompt
        return _exec_ps()

    def telemetry(self) -> str:
        cpu = psutil.cpu_percent(interval=0.25)
        ram = psutil.virtual_memory()
        bat = psutil.sensors_battery()
        bat_str = (
            f"Battery {bat.percent:.0f}% ({'plugged in' if bat.power_plugged else 'on battery'})"
            if bat
            else "Battery: AC"
        )
        gpu_str = read_gpu_telemetry()
        llms = probe_all_sprite_llms(timeout=1.0)
        ollama_txt = f"Ollama live ({', '.join(llms['ollama'].models)})" if llms["ollama"].live else "Ollama offline"
        lms_txt = f"LM Studio live ({', '.join(llms['lmstudio'].models)})" if llms["lmstudio"].live else "LM Studio offline"
        return f"CPU {cpu:.0f}%, RAM {ram.percent:.0f}% ({ram.used // (1024**3)}/{ram.total // (1024**3)} GB), {bat_str}. {gpu_str}. {ollama_txt}; {lms_txt}."

    def dispatch(self, action: str, args: dict[str, Any] | None = None, knowledge: Any = None) -> str:
        params = args or {}
        act = action.strip().lower()
        if act == "look_at_screen":
            return analyze_screen(str(params.get("question", "What is on my screen right now?")))
        if act == "wiki_summary" and knowledge is not None:
            res = knowledge.get_wikipedia(str(params.get("topic", "")), lang=params.get("lang"))
            return f"{res.title}: {res.summary}"
        if act == "wiki_to_notepad" and knowledge is not None:
            res = knowledge.get_wikipedia(str(params.get("topic", "")), lang=params.get("lang"))
            note_msg = self.save_note_to_notepad(res.title, f"{res.summary}\n\nSource: {res.url}")
            return f"{res.summary[:360]} ({note_msg})"
        if act == "search_papers" and knowledge is not None:
            papers = knowledge.search_papers(str(params.get("query", "")), max_results=int(params.get("max_results", 3)))
            if not papers:
                return "No matching arXiv papers found."
            return " | ".join(f"{i+1}. {p.title} ({p.year}) - {p.pdf_url or p.url}" for i, p in enumerate(papers))
        if act == "open_app":
            return self.open_app(str(params.get("app", "")))
        if act == "focus_window":
            return self.window_action("focus", str(params.get("title", "")))
        if act == "switch_window":
            return self.window_action("switch")
        if act == "minimize_window":
            return self.window_action("minimize")
        if act == "maximize_window":
            return self.window_action("maximize")
        if act == "close_window":
            return self.window_action("close")
        if act in ("snap_left", "snap_right"):
            return self.window_action(act)
        if act == "scroll_up":
            return self.scroll("up", int(params.get("amount", 500)))
        if act == "scroll_down":
            return self.scroll("down", int(params.get("amount", 500)))
        if act == "type_text":
            return self.type_text(str(params.get("text", "")), bool(params.get("press_enter", False)))
        if act == "press_enter":
            return self.press_key("enter")
        if act == "hotkey":
            return self.press_hotkey(params.get("keys") or params.get("combo") or [])
        if act == "click":
            return self.click_at(
                x=params.get("x"),
                y=params.get("y"),
                button=str(params.get("button", "left")),
                clicks=int(params.get("clicks", 1)),
            )
        if act == "open_url":
            return self.open_url(str(params.get("url") or params.get("target") or ""))
        if act == "volume_up":
            return self.volume("up", int(params.get("steps", 3)))
        if act == "volume_down":
            return self.volume("down", int(params.get("steps", 3)))
        if act == "volume_mute":
            return self.volume("mute")
        if act == "toggle_narrator":
            from sprite_voice import SpriteMouth

            return SpriteMouth.toggle_narrator()
        if act == "take_screenshot":
            return self.take_screenshot()
        if act == "capture_screen_context":
            return self.capture_screen_context()
        if act == "telemetry":
            return self.telemetry()
        if act == "analyze_csv":
            return summarize_csv_for_speech(str(params.get("file_path", "")), str(params.get("target_col", "")))
        if act == "analyze_log":
            return str(analyze_log_file(str(params.get("file_path", ""))))
        if act == "run_workspace_script":
            return self.run_workspace_script(str(params.get("script", "")), list(params.get("args", [])))
        if act == "run_powershell":
            return self.run_powershell(str(params.get("command", "")), confirmed=bool(params.get("confirmed", False)))
        if act == "read_file":
            return self.read_local_file(str(params.get("path", "")))
        if act == "write_file":
            return self.write_local_file(str(params.get("path", "")), str(params.get("content", "")), bool(params.get("append", False)))
        if act == "list_files":
            return "\n".join(self.list_local_files(str(params.get("path", ".")), str(params.get("pattern", "*"))))
        if act == "delete_path":
            return self.delete_local_path(str(params.get("path", "")), confirmed=bool(params.get("confirmed", False)))
        if act == "move_path":
            return self.move_local_path(str(params.get("src", "")), str(params.get("dst", "")))
        if act == "uia_interact":
            return self.uia_interact(
                str(params.get("window", "")),
                str(params.get("control", "")),
                str(params.get("text", "")),
                str(params.get("mode", "click")),
            )
        if act == "undo_file":
            from sprite_safety import undo_last_file_action

            return str(undo_last_file_action(dry_run=bool(params.get("dry_run", False))).get("message", ""))
        if act == "list_processes":
            return str(self.list_windows_and_processes(int(params.get("limit", 15))))
        if act == "set_brightness":
            return self.set_brightness(int(params.get("level", 75)))
        if act == "open_setting":
            return self.open_system_setting(str(params.get("area", "wifi")))
        if act == "power_action":
            return self.power_action(str(params.get("action", "")), confirmed=bool(params.get("confirmed", False)))
        return f"Unsupported Sprite action '{action}'."

    def run_steps(self, steps: list[dict[str, Any]], knowledge: Any = None) -> list[str]:
        out: list[str] = []
        for step in steps:
            if isinstance(step, dict) and step.get("action"):
                # Merge top-level params with nested 'args' so flat {"action":"type_text","text":...} always works
                nested = step.get("args") if isinstance(step.get("args"), dict) else {}
                flat = {k: v for k, v in step.items() if k not in ("action", "args", "speech", "reply")}
                merged = {**flat, **nested}
                out.append(
                    self.dispatch(
                        str(step["action"]),
                        merged,
                        knowledge=knowledge,
                    )
                )
        return out
