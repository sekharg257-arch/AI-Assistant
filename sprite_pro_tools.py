"""Project Sprite Pro Desktop Utilities: Hardware Vitals, Clipboard AI, Pomodoro Timers & Quick Media Controls."""

from __future__ import annotations

import ctypes
from datetime import datetime, timedelta, timezone
import gc
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.request

import psutil

from sprite_clipboard import is_sensitive_text
from sprite_tasks import SpriteTaskManager, parse_duration_seconds


try:
    import pyperclip
except Exception:  # pragma: no cover
    pyperclip = None


# Prime non-blocking CPU sampling once on import
try:
    psutil.cpu_percent(interval=None)
except Exception:
    pass

_VITALS_LOCK = threading.Lock()
_LAST_GPU_CACHE: dict[str, Any] = {"ts": 0.0, "data": {}}

# Win32 Virtual Key codes for instant (< 5 ms) media & desktop shortcuts
VK_LWIN = 0x5B
VK_D = 0x44
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002


def _read_nvidia_gpu_metrics(cache_ttl: float = 2.0) -> dict[str, Any]:
    """Query RTX 3050 utilization, temp, and VRAM via nvidia-smi with short TTL cache."""
    now = time.monotonic()
    with _VITALS_LOCK:
        if now - float(_LAST_GPU_CACHE.get("ts", 0.0)) < cache_ttl and _LAST_GPU_CACHE.get("data"):
            return dict(_LAST_GPU_CACHE["data"])

    smi = shutil.which("nvidia-smi")
    data: dict[str, Any] = {
        "gpu_name": "NVIDIA GPU",
        "gpu_percent": None,
        "gpu_temp_c": None,
        "vram_used_mb": None,
        "vram_total_mb": None,
    }
    if not smi:
        return data

    try:
        proc = subprocess.run(
            [
                smi,
                "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total,name",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2.5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        raw = (proc.stdout or "").strip().splitlines()
        if raw:
            parts = [p.strip() for p in raw[0].split(",")]
            if len(parts) >= 2:
                try:
                    data["gpu_percent"] = float(parts[0])
                except Exception:
                    pass
                try:
                    data["gpu_temp_c"] = float(parts[1])
                except Exception:
                    pass
            if len(parts) >= 4:
                try:
                    data["vram_used_mb"] = float(parts[2])
                    data["vram_total_mb"] = float(parts[3])
                except Exception:
                    pass
            if len(parts) >= 5 and parts[4]:
                data["gpu_name"] = parts[4]
    except Exception:
        pass

    with _VITALS_LOCK:
        _LAST_GPU_CACHE["ts"] = now
        _LAST_GPU_CACHE["data"] = dict(data)
    return data


def get_system_vitals() -> dict[str, Any]:
    """Return structured Dell G15 hardware vitals (CPU, RAM, Battery, RTX 3050 GPU/Temp) + speech summary."""
    cpu = round(float(psutil.cpu_percent(interval=None)), 1)
    ram = psutil.virtual_memory()
    ram_pct = round(float(ram.percent), 1)
    ram_used_gb = round(ram.used / (1024 ** 3), 1)
    ram_total_gb = round(ram.total / (1024 ** 3), 1)

    bat = psutil.sensors_battery()
    bat_pct = round(float(bat.percent), 1) if bat else None
    bat_plugged = bool(bat.power_plugged) if bat else None

    gpu = _read_nvidia_gpu_metrics()
    gpu_pct = gpu.get("gpu_percent")
    gpu_temp = gpu.get("gpu_temp_c")
    gpu_name = str(gpu.get("gpu_name") or "NVIDIA GPU")
    vram_used = gpu.get("vram_used_mb")
    vram_total = gpu.get("vram_total_mb")

    bat_txt = (
        f"Battery {bat_pct:.0f}% ({'AC' if bat_plugged else 'DC'})"
        if bat_pct is not None
        else "Battery AC"
    )
    if gpu_pct is not None and gpu_temp is not None:
        vram_txt = f", {vram_used:.0f}/{vram_total:.0f} MiB VRAM" if vram_used is not None and vram_total else ""
        gpu_txt = f"{gpu_name} {gpu_pct:.0f}% at {gpu_temp:.0f}C{vram_txt}"
    else:
        gpu_txt = "GPU stats idle"

    summary = f"CPU {cpu:.0f}%, RAM {ram_pct:.0f}% ({ram_used_gb}/{ram_total_gb} GB), {bat_txt}, {gpu_txt}."
    return {
        "ok": True,
        "cpu_percent": cpu,
        "ram_percent": ram_pct,
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "battery_percent": bat_pct,
        "battery_plugged": bat_plugged,
        "gpu_index": 0,
        "gpu_name": gpu_name,
        "gpu_percent": gpu_pct,
        "gpu_temp_c": gpu_temp,
        "vram_used_mb": vram_used,
        "vram_total_mb": vram_total,
        "summary": summary,
    }


_LAST_GOVERNOR_RUN = 0.0
_GOVERNOR_LOCK = threading.Lock()


def _unload_idle_ollama_models(timeout: float = 0.8) -> list[str]:
    """Query Ollama /api/ps and unload loaded models with keep_alive=0 to reclaim RAM/VRAM cleanly."""
    unloaded: list[str] = []
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=timeout) as resp:
            ps_data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        models = ps_data.get("models") or []
        for m in models:
            name = str(m.get("name") or m.get("model") or "").strip()
            if not name:
                continue
            try:
                body = json.dumps({"model": name, "keep_alive": 0, "prompt": "", "stream": False}).encode("utf-8")
                req = urllib.request.Request(
                    "http://127.0.0.1:11434/api/generate",
                    data=body,
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=1.5):
                    unloaded.append(name)
            except Exception:
                pass
    except Exception:
        pass
    return unloaded


def optimize_memory_and_gpu(
    force: bool = False,
    threshold_pct: float = 80.0,
    unload_models: bool = True,
    trim_cb: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Balanced RAM & GPU 0 VRAM governor: gc.collect, trim idle image/TTS caches, and unload idle Ollama models when RAM > 80%."""
    before = get_system_vitals()
    before_ram = float(before.get("ram_percent", 0.0))
    triggered = bool(force or before_ram >= threshold_pct)
    unloaded: list[str] = []
    trimmed_files = 0

    if triggered:
        gc.collect()
        if trim_cb is not None:
            try:
                trim_cb()
            except Exception:
                pass
        try:
            tts_dir = Path(tempfile.gettempdir()) / "sprite_tts_cache"
            if tts_dir.exists():
                wavs = sorted(tts_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
                for old_wav in wavs[20:]:
                    if old_wav.name != "sprite_purr_chime.wav":
                        old_wav.unlink(missing_ok=True)
                        trimmed_files += 1
        except Exception:
            pass
        if unload_models:
            unloaded = _unload_idle_ollama_models()

    with _VITALS_LOCK:
        _LAST_GPU_CACHE["ts"] = 0.0
    after = get_system_vitals()
    after_ram = float(after.get("ram_percent", 0.0))
    reclaimed = round(max(0.0, before_ram - after_ram), 1)
    gpu_str = (
        f"GPU 0 ({after.get('gpu_percent', 0):.0f}%, {after.get('vram_used_mb', 0):.0f}/{after.get('vram_total_mb', 6144):.0f} MiB VRAM, {after.get('gpu_temp_c', 0):.0f}C)"
        if after.get("gpu_temp_c") is not None
        else "GPU 0 RTX 3050 ready"
    )
    if triggered:
        unloaded_txt = f" Unloaded idle Ollama model(s): {', '.join(unloaded)}." if unloaded else ""
        summary = f"Balanced memory: RAM {before_ram:.0f}% -> {after_ram:.0f}% (freed {reclaimed:.1f}%, {trimmed_files} cached files trimmed).{unloaded_txt} {gpu_str}."
    else:
        summary = f"Memory balanced: RAM at {after_ram:.0f}% (below {threshold_pct:.0f}% governor threshold). {gpu_str}."

    return {
        "ok": True,
        "triggered": triggered,
        "threshold_pct": threshold_pct,
        "before_ram_pct": before_ram,
        "after_ram_pct": after_ram,
        "reclaimed_pct": reclaimed,
        "trimmed_files": trimmed_files,
        "unloaded_models": unloaded,
        "vitals": after,
        "summary": summary,
    }


def maybe_govern_memory(
    threshold_pct: float = 82.0,
    cooldown_sec: float = 45.0,
    trim_cb: Callable[[], None] | None = None,
) -> dict[str, Any] | None:
    """Auto-run memory/VRAM trim when system RAM exceeds threshold (cooldown-throttled)."""
    global _LAST_GOVERNOR_RUN
    ram_pct = float(psutil.virtual_memory().percent)
    if ram_pct < threshold_pct:
        return None
    now = time.monotonic()
    with _GOVERNOR_LOCK:
        if now - _LAST_GOVERNOR_RUN < cooldown_sec:
            return None
        _LAST_GOVERNOR_RUN = now
    return optimize_memory_and_gpu(force=True, threshold_pct=threshold_pct, unload_models=True, trim_cb=trim_cb)


def read_clipboard_text() -> str:
    """Read current Windows clipboard text via pyperclip with hidden tkinter fallback."""
    if pyperclip is not None:
        try:
            txt = pyperclip.paste()
            if isinstance(txt, str) and txt:
                return txt
        except Exception:
            pass
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            return str(root.clipboard_get() or "")
        finally:
            root.destroy()
    except Exception:
        return ""


def write_clipboard_text(text: str) -> bool:
    """Copy text onto the Windows clipboard cleanly."""
    clean = str(text or "")
    if pyperclip is not None:
        try:
            pyperclip.copy(clean)
            return True
        except Exception:
            pass
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            root.clipboard_clear()
            root.clipboard_append(clean)
            root.update()
            return True
        finally:
            root.destroy()
    except Exception:
        return False


def explain_clipboard(
    instruction: str = "explain",
    brain: Any = None,
    copy_reply: bool = False,
    clipboard_text: str | None = None,
) -> dict[str, Any]:
    """Explain or summarize clipboard contents via sprite-fast with secret guard and optional copy-back."""
    raw = clipboard_text if clipboard_text is not None else read_clipboard_text()
    text = (raw or "").strip()
    if not text:
        return {
            "ok": False,
            "source_chars": 0,
            "copied": False,
            "summary": "Your clipboard is currently empty. Copy some text or code first, then ask me again.",
        }

    if is_sensitive_text(text):
        return {
            "ok": False,
            "source_chars": len(text),
            "copied": False,
            "summary": "Your clipboard appears to contain an API key, token, or password, so Sprite skipped reading it aloud for safety.",
        }

    clipped = text[:4500]
    mode_word = "summarize concisely" if "summar" in instruction.lower() else "explain clearly in plain spoken sentences"
    prompt = (
        f"You are Sprite. {mode_word.capitalize()} the following copied clipboard snippet in 2 to 4 concise plain sentences "
        f"(no markdown, no asterisks):\n\n{clipped}"
    )

    summary = ""
    if brain is not None:
        try:
            summary = str(brain.think(prompt, max_tokens=220) or "").strip()
        except Exception:
            summary = ""

    if not summary:
        try:
            from sprite_brain import SpriteBrain

            temp_brain = SpriteBrain(prefer="local")
            summary = str(temp_brain.think(prompt, max_tokens=220) or "").strip()
        except Exception:
            summary = ""

    if not summary or summary.lower().startswith("sprite brain"):
        lines = [ln.strip() for ln in clipped.splitlines() if ln.strip()]
        preview = " ".join(lines[:3])[:220]
        summary = f"Copied snippet has {len(text)} characters across {len(lines) or 1} line(s). Preview: {preview}"

    copied_ok = write_clipboard_text(summary) if copy_reply else False
    return {
        "ok": True,
        "source_chars": len(text),
        "copied": copied_ok,
        "summary": summary,
    }


class PomodoroTimerManager:
    """Thread-safe active study/code Pomodoro & reminder timer tracker with SQLite logging."""

    def __init__(
        self,
        tasks: SpriteTaskManager | None = None,
        on_complete: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.tasks = tasks or SpriteTaskManager()
        self.on_complete = on_complete
        self._lock = threading.Lock()
        self._timers: dict[int, dict[str, Any]] = {}
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._tick_loop, daemon=True, name="SpritePomodoroTick")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    @staticmethod
    def format_remaining(seconds: int) -> str:
        rem = max(0, int(seconds))
        hrs, rem_s = divmod(rem, 3600)
        mins, secs = divmod(rem_s, 60)
        if hrs > 0:
            return f"{hrs}:{mins:02d}:{secs:02d}"
        return f"{mins:02d}:{secs:02d}"

    def start_timer(
        self,
        duration: str | int = "25m",
        label: str = "Focus session",
        kind: str = "pomodoro",
    ) -> dict[str, Any]:
        secs = max(1, parse_duration_seconds(duration))
        clean_label = (label or "Focus session").strip()
        db_item = self.tasks.add_task(title=clean_label, kind=kind, delay_seconds=secs)
        tid = int(db_item["id"])
        now_mono = time.monotonic()
        end_mono = now_mono + secs
        due_utc = datetime.now(timezone.utc) + timedelta(seconds=secs)
        entry = {
            "id": tid,
            "label": clean_label,
            "kind": kind,
            "total_seconds": secs,
            "end_mono": end_mono,
            "due_at": due_utc.isoformat(),
            "status": "running",
        }
        with self._lock:
            self._timers[tid] = entry
        self.start()
        return self._serialize(entry)

    def _serialize(self, entry: dict[str, Any]) -> dict[str, Any]:
        rem = max(0, int(round(float(entry["end_mono"]) - time.monotonic())))
        return {
            "id": entry["id"],
            "label": entry["label"],
            "kind": entry["kind"],
            "total_seconds": entry["total_seconds"],
            "remaining_seconds": rem,
            "formatted": self.format_remaining(rem),
            "due_at": entry["due_at"],
            "status": entry["status"],
        }

    def get_active_timer(self) -> dict[str, Any] | None:
        with self._lock:
            running = [v for v in self._timers.values() if v.get("status") == "running"]
            if not running:
                return None
            soonest = min(running, key=lambda x: x["end_mono"])
            return self._serialize(soonest)

    def list_timers(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._serialize(v) for v in self._timers.values() if v.get("status") == "running"]
        items.sort(key=lambda x: x["remaining_seconds"])
        return items

    def cancel_active(self) -> dict[str, Any] | None:
        with self._lock:
            running = [v for v in self._timers.values() if v.get("status") == "running"]
            if not running:
                return None
            target = min(running, key=lambda x: x["end_mono"])
            target["status"] = "cancelled"
            snap = self._serialize(target)
        try:
            self.tasks.complete_task(int(snap["id"]))
        except Exception:
            pass
        return snap

    def cancel_by_label(self, label_query: str) -> dict[str, Any] | None:
        q = (label_query or "").strip().lower()
        if not q:
            return self.cancel_active()
        with self._lock:
            running = [v for v in self._timers.values() if v.get("status") == "running"]
            matches = [v for v in running if q in str(v.get("label", "")).lower()]
            if not matches:
                return None
            target = min(matches, key=lambda x: x["end_mono"])
            target["status"] = "cancelled"
            snap = self._serialize(target)
        try:
            self.tasks.complete_task(int(snap["id"]))
        except Exception:
            pass
        return snap

    def cancel_all(self) -> list[dict[str, Any]]:
        snaps: list[dict[str, Any]] = []
        with self._lock:
            running = [v for v in self._timers.values() if v.get("status") == "running"]
            for target in running:
                target["status"] = "cancelled"
                snaps.append(self._serialize(target))
        for snap in snaps:
            try:
                self.tasks.complete_task(int(snap["id"]))
            except Exception:
                pass
        return snaps

    def summarize_timers(self) -> str:
        items = self.list_timers()
        if not items:
            return "You have no active timers running right now."
        parts = [f"{it['label']} ({it['formatted']} left)" for it in items]
        prefix = "You have 1 active timer: " if len(items) == 1 else f"You have {len(items)} active timers: "
        return prefix + ", ".join(parts) + "."

    def _tick_loop(self) -> None:
        while self._running:
            expired: list[dict[str, Any]] = []
            now = time.monotonic()
            with self._lock:
                for entry in list(self._timers.values()):
                    if entry.get("status") == "running" and now >= float(entry["end_mono"]):
                        entry["status"] = "completed"
                        expired.append(self._serialize(entry))
            for item in expired:
                try:
                    self.tasks.complete_task(int(item["id"]))
                except Exception:
                    pass
                if self.on_complete:
                    try:
                        self.on_complete(item)
                    except Exception:
                        pass
            time.sleep(1.0)


def _tap_vk(vk: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def _combo_win_d() -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(VK_LWIN, 0, 0, 0)
    user32.keybd_event(VK_D, 0, 0, 0)
    user32.keybd_event(VK_D, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, 0)


def execute_quick_media_action(action: str, dry_run: bool = False) -> str:
    """Execute ultra-fast (< 5 ms) Tier-1 Win32 media & desktop control keys."""
    act = action.strip().lower()
    vk_map = {
        "play_pause": (VK_MEDIA_PLAY_PAUSE, "Toggled media play/pause."),
        "next_track": (VK_MEDIA_NEXT_TRACK, "Skipped to next track."),
        "prev_track": (VK_MEDIA_PREV_TRACK, "Went back to previous track."),
        "volume_mute": (VK_VOLUME_MUTE, "Toggled system audio mute."),
    }
    if act in vk_map:
        vk, msg = vk_map[act]
        if dry_run:
            return f"Dry-run: {msg}"
        _tap_vk(vk)
        return msg
    if act in ("volume_up", "volume_down"):
        vk = VK_VOLUME_UP if act == "volume_up" else VK_VOLUME_DOWN
        label = "up" if act == "volume_up" else "down"
        if dry_run:
            return f"Dry-run: Turned volume {label}."
        for _ in range(3):
            _tap_vk(vk)
        return f"Turned volume {label}."
    if act == "minimize_all":
        if dry_run:
            return "Dry-run: Minimized all windows (Win+D)."
        _combo_win_d()
        return "Minimized all windows to show desktop."
    return f"Unknown quick action: {action}."


def parse_timer_request(text: str) -> tuple[str, str, str] | None:
    """Parse named multi-timers, timer status/cancel, alarms & reminders into (duration_spec, label, kind)."""
    low = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not low:
        return None

    if re.search(
        r"\b(?:how\s+much\s+time\s+(?:is\s+)?left(?:\s+on)?|check\s+(?:my\s+)?timers?|what\s+timers?\s+are\s+running|list\s+(?:my\s+)?timers?|active\s+timers?)\b",
        low,
    ):
        return ("0s", "__status__", "status")

    if any(k in low for k in ("cancel all timers", "stop all timers", "clear all timers", "delete all timers")):
        return ("0s", "__cancel_all__", "cancel_all")

    m_cancel_named = re.match(
        r"^(?:stop|cancel|clear|delete)\s+(?:the\s+|my\s+)?(.+?)\s+timer$",
        low,
    )
    if m_cancel_named:
        tname = m_cancel_named.group(1).strip()
        if tname and tname not in ("all", "active", "my", "the", "a", "focus", "pomodoro"):
            return ("0s", tname, "cancel_named")

    if any(k in low for k in ("stop timer", "cancel timer", "clear timer", "stop pomodoro", "cancel pomodoro", "cancel alarm", "stop alarm")):
        return ("0s", "__cancel__", "cancel")

    if low in ("start pomodoro", "start a pomodoro", "pomodoro", "start focus timer"):
        return ("25m", "Pomodoro focus session", "pomodoro")

    m_pom = re.search(
        r"(?:start|set|begin|create|add)?\s*(?:a\s+|an\s+)?(\d+\s*(?:s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours))\s+([a-z0-9][a-z0-9\s_-]{0,28}?)\s*(timer|alarm)\b",
        low,
    )
    if m_pom:
        dur = m_pom.group(1)
        mid = (m_pom.group(2) or "").strip()
        kind_word = m_pom.group(3).lower()
        is_alarm = kind_word == "alarm" or mid == "alarm"
        if mid in ("", "focus", "study", "code", "coding", "pomodoro", "break", "alarm"):
            tag = "Alarm" if is_alarm else f"{(mid or 'focus').title()} timer"
        else:
            tag = f"{mid.title()} {'alarm' if is_alarm else 'timer'}"
        return (dur, tag, "alarm" if is_alarm else "pomodoro")

    m_plain_timer = re.search(
        r"(?:start|set|begin|create)\s+(?:a\s+)?(\d+\s*(?:s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours))\s+(timer|alarm)\b",
        low,
    )
    if m_plain_timer:
        dur = m_plain_timer.group(1)
        is_alarm = m_plain_timer.group(2).lower() == "alarm"
        return (dur, "Alarm" if is_alarm else "Focus timer", "alarm" if is_alarm else "pomodoro")

    m_alarm_rel = re.search(
        r"(?:set\s+(?:an?\s+)?alarm\s+(?:for|in)|alarm\s+(?:for|in)|wake\s+me\s+(?:up\s+)?in)\s+(\d+\s*(?:s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours))(?:\s+(?:to|for)\s+(.+))?",
        low,
    )
    if m_alarm_rel:
        dur = m_alarm_rel.group(1)
        label = (m_alarm_rel.group(2) or "Alarm").strip()
        return (dur, label, "alarm")

    m_alarm_clock = re.search(
        r"(?:set\s+(?:an?\s+)?alarm\s+(?:for|at)|alarm\s+(?:for|at))\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        low,
    )
    if m_alarm_clock:
        hr = int(m_alarm_clock.group(1))
        mn = int(m_alarm_clock.group(2) or 0)
        ampm = (m_alarm_clock.group(3) or "").lower()
        if ampm == "pm" and hr < 12:
            hr += 12
        elif ampm == "am" and hr == 12:
            hr = 0
        hr = max(0, min(23, hr))
        mn = max(0, min(59, mn))
        now_local = datetime.now()
        target = now_local.replace(hour=hr, minute=mn, second=0, microsecond=0)
        if target <= now_local:
            target = target + timedelta(days=1)
        delta_secs = max(1, int((target - now_local).total_seconds()))
        return (f"{delta_secs}s", f"Alarm ({target.strftime('%I:%M %p').lstrip('0')})", "alarm_clock")

    m_rem = re.search(
        r"(?:remind\s+me\s+in|set\s+(?:a\s+)?timer\s+for)\s+(\d+\s*(?:s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours))(?:\s+(?:to|that|for)\s+(.+))?",
        low,
    )
    if m_rem:
        dur = m_rem.group(1)
        label = (m_rem.group(2) or "Timer finished!").strip()
        return (dur, label, "timer")
    return None
