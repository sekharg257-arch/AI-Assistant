"""Sprite Holographic Studio HUD — Minimalist 3-Panel Local AI Desktop App (http://127.0.0.1:8765)."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from typing import Any

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
if sys.stdout is None:
    sys.stdout = open(Path(__file__).resolve().parent / "sprite_hud.log", "a", encoding="utf-8", buffering=1)
if sys.stderr is None:
    sys.stderr = sys.stdout

from dotenv import set_key
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
import speech_recognition as sr
import uvicorn

from sprite_brain import ENV_PATH, SpriteBrain, probe_all_sprite_llms, reload_env
from sprite_cloud_sync import (
    configure_supabase_env,
    is_cloud_sync_configured,
    run_background_maintenance,
)
from sprite_copilot import COPILOT
from sprite_entity_memory import ENTITY_MEMORY
from sprite_knowledge import SpriteKnowledge
from sprite_memory import list_skills, read_memory, remember_fact
from sprite_navigator import SpriteNavigator
from sprite_network import get_network_status
from sprite_overlay import is_overlay_running, launch_overlay_background, stop_overlay_process
from sprite_pro_tools import (
    PomodoroTimerManager,
    explain_clipboard,
    get_system_vitals,
    maybe_govern_memory,
    optimize_memory_and_gpu,
)
from sprite_rag import SpriteLocalRAG
from sprite_router import SpriteRouter, sanitize_spoken_reply
from sprite_safety import SAFETY_GATE, resolve_confirmation
from sprite_vision import analyze_screen_with_capture, capture_screen_base64
from sprite_voice import VOICE_PRESETS, GlobalHotkeyListener, SpriteEars, SpriteMouth, normalize_lang_code


HOST = os.environ.get("SPRITE_BIND_HOST", "127.0.0.1")
PORT = 8765
UI_URL = f"http://127.0.0.1:{PORT}"
KEY_NAMES = ("GEMINI_API_KEY", "GROQ_API_KEY", "GOOGLE_TTS_API_KEY", "SARVAM_API_KEY", "ELEVENLABS_API_KEY")

app = FastAPI(title="Sprite Holographic HUD")


class CsvAnalyzePayload(BaseModel):
    file_path: str
    target_col: str = ""


class VoicePreviewPayload(BaseModel):
    preset_id: str
    text: str = ""
    speed: float = 1.02
    pause_scale: float = 1.0


class MemoryPayload(BaseModel):
    note: str
    section: str = "Learned Notes"


class ConfirmPayload(BaseModel):
    decision: str = "cancel"


class ModePayload(BaseModel):
    mode: str = "companion"


class TimerPayload(BaseModel):
    duration: str = "25m"
    label: str = "Pomodoro focus session"
    kind: str = "pomodoro"
    action: str = "start"


class ClipboardExplainPayload(BaseModel):
    instruction: str = "explain"
    copy_reply: bool = False
    text: str | None = None


class SpriteHolographicRuntime:
    """100% Local-First Sprite Runtime: Listen -> Think/Plan (sprite-fast) -> Act -> Speak."""

    def __init__(self) -> None:
        self.knowledge = SpriteKnowledge()
        self.brain = SpriteBrain(prefer="local")
        self.nav = SpriteNavigator()
        self.ears = SpriteEars()
        self.mouth = SpriteMouth()
        self.timers = PomodoroTimerManager(on_complete=self._on_timer_complete)
        self.router = SpriteRouter(
            brain=self.brain,
            navigator=self.nav,
            knowledge=self.knowledge,
            mouth=self.mouth,
            timers=self.timers,
        )
        self.brain_mode = "local"
        self.operating_mode = "companion"
        self.voice_lang = "auto"
        self.auto_act = True
        self.speak_enabled = True
        self.hands_free = False
        self.stop_flag = False
        self.orb_state = "IDLE"
        self.last_tier = "T1"
        self.last_screenshot_b64 = ""
        self.last_targets: list[dict[str, Any]] = []
        self.last_thought = "Standing by on GPU 0 RTX 3050 (Qwen 3.5 4B)."
        self.last_tool_step = "None"
        self.last_reply = "Hey, Sprite is online. Tap the Cyber-Deck orb or say 'Sprite' anytime."
        self.clients: set[WebSocket] = set()
        self.chat_history: list[dict[str, str]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake_thread: threading.Thread | None = None
        self._maint_stop = threading.Event()
        self._maint_thread: threading.Thread | None = None
        self._app_window_cb: Any = None
        self._shutdown_cb: Any = None
        self.mouth.set_amplitude_callback(self._on_tts_amplitude)
        self.ears.on_barge_in = self._on_voice_barge_in
        self._hotkey = GlobalHotkeyListener(
            {
                "ptt": self.hotkey_toggle_ptt,
                "what_i_see": lambda: self.run_what_i_see("Explain clearly what I am looking at right now.", mode="screen", speak=True),
                "toggle_overlay": self.hotkey_toggle_overlay,
                "toggle_mute": self.hotkey_toggle_mute,
                "emergency_stop": self.hotkey_emergency_stop,
            }
        )
        self._lock = threading.Lock()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _on_tts_amplitude(self, level: float) -> None:
        self.broadcast({"type": "audio_level", "level": float(level)})

    def _on_voice_barge_in(self) -> None:
        if self.mouth.stop_speaking():
            self.set_orb("LISTENING", "Interrupted — listening...")

    def _start_background_maintenance(self) -> None:
        if self._maint_thread is not None and self._maint_thread.is_alive():
            return
        self._maint_stop.clear()

        def _worker() -> None:
            if self._maint_stop.wait(45.0):
                return
            while not self._maint_stop.is_set():
                try:
                    from sprite_presence import sync_presence_state

                    run_background_maintenance()
                    sync_presence_state("active", background=True)
                except Exception:
                    pass
                if self._maint_stop.wait(1800.0):
                    break

        self._maint_thread = threading.Thread(target=_worker, daemon=True, name="SpriteBgMaintenance")
        self._maint_thread.start()

    def broadcast(self, event: dict[str, Any]) -> None:
        if self._loop is None:
            return
        msg = json.dumps(event, ensure_ascii=False)

        async def _send_all() -> None:
            dead: list[WebSocket] = []
            for ws in list(self.clients):
                try:
                    await ws.send_text(msg)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.clients.discard(ws)

        asyncio.run_coroutine_threadsafe(_send_all(), self._loop)

    def set_orb(self, state: str, detail: str = "") -> None:
        self.orb_state = state.upper()
        self.broadcast({"type": "orb", "state": self.orb_state, "detail": detail})

    def push_reasoning(
        self,
        thought: str,
        tool_step: str,
        reply: str,
        latency_ms: float = 0.0,
        tier: str = "T2",
        record_turn: bool = True,
    ) -> None:
        safe_reply = sanitize_spoken_reply(reply) if ("{" in reply and '"action"' in reply) else reply
        self.last_thought = thought
        self.last_tool_step = tool_step
        self.last_reply = safe_reply
        self.last_tier = tier
        if record_turn and safe_reply:
            self.chat_history = (self.chat_history + [{"role": "sprite", "text": safe_reply, "tier": tier}])[-10:]
        self.broadcast(
            {
                "type": "reasoning",
                "tier": tier,
                "thought": thought,
                "tool_step": tool_step,
                "reply": safe_reply,
                "latency_ms": latency_ms,
                "chat_history": self.chat_history[-8:],
            }
        )

    def status_snapshot(self) -> dict[str, Any]:
        llms = probe_all_sprite_llms(timeout=0.25)
        order = ["ollama", "lmstudio", "gemini", "groq"] if self.brain_mode == "local" else ["gemini", "groq", "ollama", "lmstudio"]
        active = next((llms[k] for k in order if llms[k].live), None)
        self.brain.active = active
        return {
            "type": "status",
            "orb_state": self.orb_state,
            "brain_mode": self.brain_mode,
            "operating_mode": self.operating_mode,
            "voice_lang": self.voice_lang,
            "auto_act": self.auto_act,
            "hands_free": self.hands_free,
            "speak_enabled": self.speak_enabled,
            "last_tier": self.last_tier,
            "bind_host": HOST,
            "proactive_hint": COPILOT.get_proactive_hint(),
            "pending_confirmation": SAFETY_GATE.pending(),
            "chat_history": self.chat_history[-8:],
            "active_timer": self.timers.get_active_timer(),
            "hotkeys": list(GlobalHotkeyListener.HOTKEY_SPECS.keys()),
            "active_provider": f"{active.provider}:{active.selected_model}" if active else "offline",
            "network_badge": get_network_status().get("badge", "HYBRID ONLINE"),
            "last_latency_ms": self.brain.last_latency_ms,
            "providers": {k: {"live": v.live, "model": v.selected_model} for k, v in llms.items()},
        }

    def _on_timer_complete(self, item: dict[str, Any]) -> None:
        label = str(item.get("label") or "Focus timer")
        msg = f"Timer complete: {label}. Take a breath or start your next sprint!"
        if self.speak_enabled:
            SpriteMouth.play_purr_chime()
        self.push_reasoning("Pomodoro/reminder countdown finished.", f"Timer · {label}", msg, 1.0, tier="T1")
        self.broadcast({"type": "timer_done", "timer": item, "message": msg})
        self.broadcast(self.status_snapshot())
        if self.speak_enabled:
            threading.Thread(target=self._speak, args=(msg,), daemon=True).start()

    def hotkey_toggle_ptt(self) -> None:
        if self.orb_state == "LISTENING":
            self.stop_flag = True
            self.set_orb("IDLE", "Listening paused (Ctrl+Alt+J)")
            return
        self.push_to_talk_once()

    def hotkey_toggle_overlay(self) -> None:
        running, _ = is_overlay_running()
        if running:
            stop_overlay_process()
            self.push_reasoning("Hid Command Pill Overlay via Ctrl+Alt+O.", "Hotkey · Overlay OFF", self.last_reply, 1.0, tier="T1", record_turn=False)
        else:
            launch_overlay_background(corner="bottom-right")
            self.push_reasoning("Launched Command Pill Overlay via Ctrl+Alt+O.", "Hotkey · Overlay ON", self.last_reply, 1.0, tier="T1", record_turn=False)
        self.broadcast(self.status_snapshot())

    def hotkey_toggle_mute(self) -> None:
        self.speak_enabled = not self.speak_enabled
        state_lbl = "ON" if self.speak_enabled else "OFF (Muted)"
        msg = f"Sprite audio is now {state_lbl}."
        self.push_reasoning("Toggled voice mute via Ctrl+Alt+M.", f"Hotkey · Audio {state_lbl}", msg, 1.0, tier="T1")
        self.broadcast(self.status_snapshot())

    def hotkey_emergency_stop(self) -> None:
        self.auto_act = False
        self.stop_flag = True
        self.hands_free = False
        self.mouth.stop_speaking()
        self.set_orb("ALERT", "Emergency stop (Ctrl+Alt+X)")
        self.push_reasoning("Emergency stop triggered via Ctrl+Alt+X.", "Hotkey · Emergency Stop", "Stopped active execution and paused Auto-Act.", 1.0, tier="T1")
        self.broadcast(self.status_snapshot())

    def register_app_controller(self, window_cb: Any = None, shutdown_cb: Any = None) -> None:
        self._app_window_cb = window_cb
        self._shutdown_cb = shutdown_cb

    def restore_or_open_main_app(self) -> dict[str, Any]:
        """Bring the Sprite AI OS window back from hidden/minimized tray state if hosted here."""
        restored = False
        if self._app_window_cb is not None:
            try:
                restored = bool(self._app_window_cb("show"))
            except Exception:
                restored = False
        if not restored:
            try:
                import ctypes

                user32 = ctypes.windll.user32
                for title in ("Sprite AI OS", "SPRITE HOLOGRAPHIC HUD"):
                    hwnd = user32.FindWindowW(None, title)
                    if hwnd:
                        user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)
                        user32.SetForegroundWindow(hwnd)
                        restored = True
                        break
            except Exception:
                pass
        return {
            "ok": True,
            "restored": restored,
            "has_window": bool(self._app_window_cb is not None or restored),
            "url": UI_URL,
        }

    def toggle_mic_and_wake(self) -> dict[str, Any]:
        """Toggle always-on wake word / mic listening cleanly from System Tray or API."""
        new_state = not self.hands_free
        self.toggle_hands_free(new_state)
        if new_state:
            threading.Thread(target=self.push_to_talk_once, daemon=True).start()
        return {"ok": True, "hands_free": self.hands_free}

    def trim_idle_caches(self) -> None:
        """Free large in-memory preview images and trim old chat turns under RAM pressure."""
        if len(self.last_screenshot_b64) > 250_000:
            self.last_screenshot_b64 = ""
        if len(self.brain.history) > 8:
            self.brain.history = self.brain.history[-6:]

    def shutdown_completely(self) -> None:
        """Stop all background threads, audio, camera/timers, hotkeys, overlay, and System Tray cleanly."""
        self.stop_flag = True
        self.hands_free = False
        try:
            self._maint_stop.set()
        except Exception:
            pass
        try:
            self.mouth.stop_speaking()
            self.mouth.close()
        except Exception:
            pass
        try:
            COPILOT.stop()
        except Exception:
            pass
        try:
            self.timers.cancel_all()
            self.timers.stop()
        except Exception:
            pass
        try:
            self._hotkey.stop()
        except Exception:
            pass
        try:
            stop_overlay_process()
        except Exception:
            pass
        if self._shutdown_cb is not None:
            try:
                self._shutdown_cb()
            except Exception:
                pass

    def hide_main_app(self) -> dict[str, Any]:
        """Hide Sprite AI OS main window cleanly to System Tray without stopping background voice."""
        hidden = False
        if self._app_window_cb is not None:
            try:
                hidden = bool(self._app_window_cb("hide"))
            except Exception:
                hidden = False
        if not hidden:
            try:
                import ctypes

                user32 = ctypes.windll.user32
                for title in ("Sprite AI OS", "SPRITE HOLOGRAPHIC HUD"):
                    hwnd = user32.FindWindowW(None, title)
                    if hwnd:
                        user32.ShowWindow(hwnd, 0)  # SW_HIDE
                        hidden = True
                        break
            except Exception:
                pass
        return {"ok": True, "hidden": hidden}

    def _speak(self, text: str) -> None:
        clean_txt = sanitize_spoken_reply(text) if ("{" in text and '"action"' in text) else text
        if not self.speak_enabled or not clean_txt.strip():
            return
        self.set_orb("SPEAKING", "Speaking reply...")
        lang_arg = None if self.voice_lang == "auto" else self.voice_lang
        self.mouth.speak(clean_txt, wait=True, language=lang_arg)

    def _try_cli_terminal_bridge(self, text: str) -> tuple[bool, str, str]:
        """Execute direct `sprite ...`, POSIX shell (`ls`, `df`, `ps`, `run ...`), ECE, undo, & privacy commands inline."""
        import shlex

        low = re.sub(r"\s+", " ", (text or "").strip().lower())
        if not low:
            return False, "", ""

        posix_cmds = {"ls", "grep", "cat", "df", "top", "ps", "chmod", "find", "tail", "head", "wc", "pwd", "uname", "du", "git", "dir"}
        first = low.split()[0]
        from sprite_cli import run_cli
        from sprite_voice_router import parse_voice_to_cli_argv

        argv: list[str] | None = None
        if low.startswith("sprite "):
            try:
                argv = shlex.split(text[7:].strip())
            except Exception:
                argv = text[7:].strip().split()
        elif low.startswith("run ") or first in posix_cmds:
            cmd_str = text[4:].strip() if low.startswith("run ") else text.strip()
            argv = ["sh", cmd_str]
        elif any(
            k in low
            for k in (
                "balance ram",
                "workspace clean",
                "undo that",
                "local only mode",
                "local-only mode",
                "go offline",
                "go online",
                "hybrid mode",
                "network status",
                "sensor reading",
                "git summary",
                "what did i change today",
                "ros2 topic",
                "safety_stop",
                "safety stop",
            )
        ):
            argv = ["workspace", "clean"] if "balance ram" in low else parse_voice_to_cli_argv(text)

        if not argv:
            return False, "", ""
        rc, out = run_cli(argv, dry_run=False, emit=False)
        tool = f"T1 Terminal · {' '.join(argv[:2])}"
        return True, (out or f"Command finished (exit {rc})."), tool

    def process_message(self, user_text: str) -> None:
        """Listen -> Sub-second CLI Bridge / SpriteRouter (T1/T2/T3) -> Execute -> Speak."""
        text = user_text.strip()
        if not text:
            return
        self.stop_flag = False
        self.chat_history = (self.chat_history + [{"role": "user", "text": text, "tier": "USER"}])[-10:]
        self.broadcast({"type": "user", "text": text, "chat_history": self.chat_history[-8:]})
        self.set_orb("THINKING", f"Routing: {text[:42]}")
        self.push_reasoning(f"Analyzing request: {text}", "SpriteRouter (T1/T2/T3)", self.last_reply, tier=self.last_tier, record_turn=False)

        try:
            t_cli0 = time.perf_counter()
            cli_handled, cli_out, cli_tool = self._try_cli_terminal_bridge(text)
            if cli_handled:
                ms = round((time.perf_counter() - t_cli0) * 1000.0, 1)
                self.brain.last_latency_ms = ms
                self.push_reasoning("Executed inside Cyber-Deck terminal bridge.", cli_tool, cli_out, ms, tier="T1")
                self._speak(cli_out.splitlines()[0][:200])
                return

            self.brain.set_mode(self.brain_mode)
            if self.voice_lang != "auto":
                self.brain.set_language(self.voice_lang)
            res = self.router.route(
                text,
                auto_act=self.auto_act,
                stop_check=lambda: self.stop_flag,
                speak_enabled=self.speak_enabled,
            )
            if res.mode_changed:
                self.set_operating_mode(res.mode_changed, speak_ack=False)
            self.brain.last_latency_ms = float(res.latency_ms)
            if res.screenshot_b64 or res.targets:
                self.last_screenshot_b64 = res.screenshot_b64
                self.last_targets = res.targets
                self.broadcast(
                    {
                        "type": "screen",
                        "screenshot_b64": self.last_screenshot_b64,
                        "targets": self.last_targets,
                        "actions": [res.tool_step],
                    }
                )
            self.push_reasoning(res.thought, res.tool_step, res.reply, float(res.latency_ms), tier=res.tier)
            if not res.already_spoken:
                self._speak(res.reply)
        except Exception as exc:
            err = f"Execution paused: {exc}"
            self.set_orb("ALERT", "Runtime error")
            self.push_reasoning("Encountered a runtime error.", "error_handler", err, tier=self.last_tier)
        finally:
            self.set_orb("IDLE", "Listening for 'Sprite'..." if self.hands_free else "Ready")
            self.broadcast(self.status_snapshot())

    def run_what_i_see(
        self,
        prompt: str = "Explain clearly what I am looking at right now.",
        mode: str = "auto",
        speak: bool = True,
    ) -> dict[str, Any]:
        """Capture active screen (or webcam) and summarize for the HUD + floating overlay."""
        t0 = time.perf_counter()
        self.set_orb("THINKING", "Looking at what you see...")
        try:
            lang = "en" if self.voice_lang == "auto" else normalize_lang_code(self.voice_lang)
            use_cam = mode == "camera" or any(
                k in prompt.lower() for k in ("on camera", "through camera", "webcam")
            )
            if use_cam:
                from sprite_camera import analyze_camera_view

                res = analyze_camera_view(prompt=prompt, active_language=lang)
                b64 = res.get("image_b64", "")
                step_label = "What I See · Camera"
            else:
                res = analyze_screen_with_capture(question=prompt, prefer=self.brain_mode)
                b64 = res.get("screenshot_b64", "")
                step_label = "What I See · Screen"

            desc = str(res.get("description") or "Captured view.")
            if b64:
                self.last_screenshot_b64 = b64
                self.last_targets = []
                self.broadcast(
                    {
                        "type": "screen",
                        "screenshot_b64": b64,
                        "targets": [],
                        "actions": [step_label],
                    }
                )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.push_reasoning(
                f"Inspected live view via {res.get('provider', 'vision')}.",
                step_label,
                desc,
                elapsed_ms,
                tier="T2",
            )
            if speak and self.speak_enabled:
                self._speak(desc)
            return {
                "ok": bool(res.get("ok", True)),
                "tier": "T2",
                "mode": "camera" if use_cam else "screen",
                "description": desc,
                "provider": res.get("provider", "vision"),
                "latency_ms": elapsed_ms,
                "has_image": bool(b64),
            }
        finally:
            self.set_orb("IDLE", "Listening for 'Sprite'..." if self.hands_free else "Ready")
            self.broadcast(self.status_snapshot())

    def set_operating_mode(self, mode: str, speak_ack: bool = False) -> dict[str, Any]:
        """Switch Sprite between companion, code, and focus modes."""
        norm = mode.strip().lower()
        if norm not in ("companion", "code", "focus"):
            norm = "companion"
        self.operating_mode = norm
        self.router.set_operating_mode(norm)
        if norm == "focus":
            self.speak_enabled = False
        elif norm == "companion":
            self.speak_enabled = True
        msg = {
            "focus": "Focus mode enabled. Audio muted except confirmations.",
            "code": "Code mode enabled. Workspace git and screen code diagnostics prioritized.",
            "companion": "Companion mode enabled. Full voice, singing, and camera recognition ready.",
        }[norm]
        self.push_reasoning(f"Switched operating mode to {norm}.", f"Mode · {norm.title()}", msg, 1.0, tier="T1")
        self.broadcast(self.status_snapshot())
        if speak_ack and self.speak_enabled:
            threading.Thread(target=self._speak, args=(msg,), daemon=True).start()
        return {"ok": True, "mode": self.operating_mode, "speak_enabled": self.speak_enabled, "message": msg}

    def snap_preview(self) -> None:
        self.set_orb("THINKING", "Capturing display...")
        try:
            cap = capture_screen_base64(max_width=1280)
            self.last_screenshot_b64 = cap.base64_jpeg
            self.last_targets = []
            self.broadcast(
                {
                    "type": "screen",
                    "screenshot_b64": self.last_screenshot_b64,
                    "targets": [],
                    "actions": [f"Display {cap.width}x{cap.height} ({cap.jpeg_bytes // 1024} KB JPEG)"],
                }
            )
            self.push_reasoning("Updated live screen thumbnail in RAM.", f"mss capture ({cap.width}x{cap.height})", self.last_reply)
        except Exception as exc:
            self.push_reasoning("Display capture unavailable in current session.", "mss capture error", str(exc))
        finally:
            self.set_orb("IDLE", "Ready")

    def push_to_talk_once(self) -> None:
        if not self._lock.acquire(blocking=False):
            return
        try:
            self.set_orb("LISTENING", "Listening to microphone...")
            self.ears.calibrate()
            heard = self.ears.listen_once(timeout=6.0, phrase_time_limit=12.0, require_wake_word=False)
            if heard:
                self.process_message(heard)
            else:
                self.push_reasoning("No speech detected during window.", "SpriteEars", "Didn't catch anything—tap the orb to try again.")
        except Exception as exc:
            self.push_reasoning("Microphone capture error.", "SpriteEars", str(exc))
        finally:
            self.set_orb("IDLE", "Ready")
            self._lock.release()

    def toggle_hands_free(self, enabled: bool) -> None:
        self.hands_free = enabled
        if enabled and (self._wake_thread is None or not self._wake_thread.is_alive()):
            self._wake_thread = threading.Thread(target=self._wake_loop, daemon=True)
            self._wake_thread.start()
        self.broadcast(self.status_snapshot())

    def _wake_loop(self) -> None:
        self.ears.run_continuous_wake_loop(
            on_command=self.process_message,
            on_wake_only=lambda: self._speak("Yes, I am listening!"),
            on_state=self.set_orb,
            is_active=lambda: self.hands_free,
        )
        self.set_orb("IDLE", "Ready")

    def run_doctor(self) -> dict[str, Any]:
        """Self-healing diagnostic check for Ollama, audio I/O, vision, and local vault."""
        healed: list[str] = []
        llms = probe_all_sprite_llms(timeout=1.0)
        ollama = llms.get("ollama")
        if not ollama or not ollama.live:
            try:
                subprocess.Popen(
                    ["ollama", "serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
                time.sleep(1.5)
                llms = probe_all_sprite_llms(timeout=1.5)
                ollama = llms.get("ollama")
                if ollama and ollama.live:
                    healed.append("Restarted local Ollama daemon on 127.0.0.1:11434")
            except Exception:
                pass

        try:
            mics = sr.Microphone.list_microphone_names()
            mic_count = len(mics)
        except Exception:
            mic_count = 0

        def _count_rag() -> int:
            try:
                import sqlite3

                rag = SpriteLocalRAG()
                with sqlite3.connect(rag.db_path) as conn:
                    cnt = int(conn.execute("SELECT COUNT(*) FROM local_docs").fetchone()[0])
                if cnt > 0:
                    return cnt
                return int(rag.index_directory().get("total_docs", 0))
            except Exception:
                return 0

        def _check_vision() -> bool:
            try:
                return capture_screen_base64(max_width=640).jpeg_bytes > 0
            except Exception:
                return False

        from concurrent.futures import ThreadPoolExecutor
        from sprite_camera import probe_camera

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_rag = pool.submit(_count_rag)
            f_vis = pool.submit(_check_vision)
            f_cam = pool.submit(probe_camera)
            rag_docs = f_rag.result()
            vision_ok = f_vis.result()
            camera_ok = f_cam.result()
        cloud_info = is_cloud_sync_configured()
        entity_count = ENTITY_MEMORY.count_entities()
        cloud_ready = bool(cloud_info.get("configured"))
        tts_ready = bool(self.mouth)
        ollama_ok = bool(ollama and ollama.live)
        summary = (
            f"Ollama={'OK' if ollama_ok else 'OFFLINE'} | Mics={mic_count} | TTS={'OK' if tts_ready else 'ERR'} | "
            f"Vision={'OK' if vision_ok else 'HEADLESS'} | Cam={'OK' if camera_ok else 'UNAVAILABLE'} | "
            f"Entities={entity_count} | Cloud={'SUPABASE' if cloud_ready else 'LOCAL'} | VaultRAG={rag_docs} docs"
        )
        if healed:
            summary += " | Auto-healed: " + "; ".join(healed)
        self.push_reasoning("Completed Sprite self-healing Doctor diagnostics.", "Doctor (/api/doctor)", summary, 1.0, tier="T1")
        return {
            "ok": ollama_ok and tts_ready,
            "healed": healed,
            "checks": {
                "ollama_live": ollama_ok,
                "ollama_model": ollama.selected_model if ollama else None,
                "mic_count": mic_count,
                "tts_ready": tts_ready,
                "vision_live": vision_ok,
                "camera_ready": camera_ok,
                "cloud_sync_ready": cloud_ready,
                "entity_count": entity_count,
                "rag_docs": rag_docs,
                "hands_free": self.hands_free,
            },
            "summary": summary,
        }

    def confirm_action(self, decision: str) -> dict[str, Any]:
        """Confirm, cancel, or re-prompt a pending action directly via HUD/Overlay button or API."""
        executed, msg = resolve_confirmation(decision)
        still_pending = SAFETY_GATE.pending()
        if executed:
            step = "SafetyGate · confirmed"
        elif still_pending is not None:
            step = "SafetyGate · awaiting confirm"
        else:
            step = "SafetyGate · cancelled"
        self.push_reasoning(
            "Processed action confirmation.",
            step,
            msg,
            1.0,
            tier="T1",
        )
        self.broadcast(self.status_snapshot())
        if self.speak_enabled:
            threading.Thread(target=self._speak, args=(msg,), daemon=True).start()
        return {
            "ok": True,
            "executed": executed,
            "message": msg,
            "pending_confirmation": still_pending,
        }

    def run_camera(self, prompt: str = "", speak: bool = True) -> dict[str, Any]:
        """Capture webcam frame, inspect via local vision AI, push HUD preview, and speak description."""
        from sprite_camera import DEFAULT_CAMERA_PROMPT, analyze_camera_view

        self.set_orb("THINKING", "Looking through webcam...")
        try:
            lang = "en" if self.voice_lang == "auto" else normalize_lang_code(self.voice_lang)
            res = analyze_camera_view(prompt=prompt or DEFAULT_CAMERA_PROMPT, active_language=lang)
            if res.get("image_b64"):
                self.last_screenshot_b64 = res["image_b64"]
                self.last_targets = []
                self.broadcast(
                    {
                        "type": "screen",
                        "screenshot_b64": self.last_screenshot_b64,
                        "targets": [],
                        "actions": [f"Camera vision ({res.get('provider', 'vision')})"],
                    }
                )
            desc = res.get("description") or "Camera check completed."
            self.push_reasoning(
                "Analyzed live webcam frame via SpriteCamera.",
                "Camera vision",
                desc,
                float(res.get("latency_ms", 0.0)),
                tier="T2",
            )
            if speak and self.speak_enabled:
                self._speak(desc)
            return res
        finally:
            self.set_orb("IDLE", "Listening for 'Sprite'..." if self.hands_free else "Ready")
            self.broadcast(self.status_snapshot())


runtime = SpriteHolographicRuntime()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    runtime.attach_loop(asyncio.get_running_loop())
    COPILOT.start()
    runtime.timers.start()
    threading.Thread(target=ENTITY_MEMORY.hydrate_from_cloud, daemon=True, name="SpriteCloudHydrate").start()
    runtime._start_background_maintenance()
    try:
        runtime._hotkey.start()
    except Exception:
        pass
    if os.environ.get("SPRITE_DISABLE_BG_MIC", "0") != "1":
        try:
            if sr.Microphone.list_microphone_names():
                runtime.toggle_hands_free(True)
        except Exception:
            pass
    try:
        yield
    finally:
        runtime._maint_stop.set()
        runtime.mouth.stop_speaking()
        COPILOT.stop()
        runtime.timers.stop()
        runtime.hands_free = False
        runtime._hotkey.stop()


app.router.lifespan_context = lifespan


HUD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Sprite AI OS — Wireframe Cyber-Deck</title>
<style>
  :root {
    --bg: #07080b;
    --panel: rgba(15, 17, 23, 0.78);
    --accent: #ff5500;
    --accent-bright: #ff8c00;
    --accent-alert: #ff2a00;
    --border: rgba(255, 85, 0, 0.34);
    --text: #f5f7fa;
    --muted: #939cad;
  }
  * { box-sizing: border-box; font-family: "Segoe UI", system-ui, sans-serif; }
  html, body {
    margin: 0; width: 100vw; height: 100vh; overflow: hidden;
    background:
      radial-gradient(circle at 50% 38%, rgba(255, 85, 0, 0.13), transparent 55%),
      linear-gradient(155deg, #07080b 0%, #0b0e14 55%, #07080b 100%);
    color: var(--text); display: flex; flex-direction: column;
  }
  header {
    height: 48px; padding: 0 18px; display: flex; align-items: center; justify-content: space-between;
    border-bottom: 1px solid var(--border); background: rgba(7, 8, 11, 0.88);
    backdrop-filter: blur(18px); flex-shrink: 0;
  }
  .brand { display: flex; align-items: center; gap: 8px; font-weight: 700; letter-spacing: 1.8px; font-size: 12.5px; color: var(--accent); }
  .pill {
    font-size: 10.5px; letter-spacing: 0.4px; padding: 3px 9px; border-radius: 999px;
    border: 1px solid var(--border); background: rgba(255, 85, 0, 0.10); color: var(--text); white-space: nowrap;
  }
  .top-controls { display: flex; gap: 6px; align-items: center; }
  select, button, input {
    background: rgba(18, 21, 29, 0.88); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 10px; font-size: 12px; outline: none;
  }
  #voiceLang { min-width: 244px; }
  button { cursor: pointer; font-weight: 600; transition: 0.16s ease; }
  button:hover { border-color: var(--accent-bright); box-shadow: 0 0 12px rgba(255, 85, 0, 0.28); }
  .deck-grid {
    flex: 1; display: grid; grid-template-columns: 28% 44% 28%; gap: 12px;
    padding: 12px 16px; height: calc(100vh - 48px); overflow: hidden;
  }
  .dock {
    background: var(--panel); border: 1px solid var(--border);
    backdrop-filter: blur(18px);
    clip-path: polygon(0 0, calc(100% - 14px) 0, 100% 14px, 100% 100%, 14px 100%, 0 calc(100% - 14px));
    border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 9px;
    box-shadow: inset 0 0 24px rgba(255, 85, 0, 0.04), 0 10px 32px rgba(0, 0, 0, 0.65);
    overflow: hidden; min-height: 0;
  }
  .panel-title {
    font-size: 10.5px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--accent-bright);
    display: flex; justify-content: space-between; align-items: center; flex-shrink: 0;
  }
  .fg-badge {
    font-size: 11px; padding: 5px 9px; border-radius: 8px; border: 1px solid rgba(255, 140, 0, 0.28);
    background: rgba(255, 85, 0, 0.08); color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .screen-frame {
    position: relative; width: 100%; aspect-ratio: 16 / 9; border-radius: 10px;
    border: 1px solid rgba(255, 85, 0, 0.35); background: #050608;
    overflow: hidden; display: flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .screen-frame img { width: 100%; height: 100%; object-fit: contain; display: none; }
  .screen-placeholder { color: var(--muted); font-size: 11.5px; text-align: center; padding: 14px; }
  .reticle {
    position: absolute; width: 22px; height: 22px; border: 2px solid var(--accent);
    border-radius: 50%; transform: translate(-50%, -50%); box-shadow: 0 0 12px var(--accent); pointer-events: none;
  }
  .card-mini {
    background: rgba(7, 8, 11, 0.62); border: 1px solid rgba(255, 85, 0, 0.2); border-radius: 8px; padding: 8px 10px; font-size: 12px;
  }
  .card-mini b { color: var(--accent-bright); font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.7px; }
  .quick-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin-top: auto; }
  .quick-grid button { padding: 7px 8px; font-size: 11.5px; }
  .act-btn {
    padding: 8px; border-radius: 8px; background: rgba(255, 85, 0, 0.14);
    border: 1px solid var(--accent); color: var(--text); font-size: 11.5px; flex-shrink: 0;
  }
  .act-btn.danger { background: rgba(255, 42, 0, 0.22); border-color: var(--accent-alert); color: #ffd4cc; }

  .center-stage {
    background: var(--panel); border: 1px solid var(--border); backdrop-filter: blur(18px);
    border-radius: 14px; padding: 14px 16px; display: flex; flex-direction: column; gap: 10px;
    box-shadow: inset 0 0 34px rgba(255, 85, 0, 0.06), 0 12px 36px rgba(0, 0, 0, 0.7);
    overflow: hidden; min-height: 0;
  }
  .wireframe-stage {
    position: relative; display: flex; flex-direction: column; align-items: center; gap: 6px;
    padding: 8px 10px 6px; border-radius: 12px; background: rgba(7, 8, 11, 0.56);
    border: 1px solid rgba(255, 85, 0, 0.24); flex-shrink: 0; cursor: pointer;
  }
  .wire-wrap { position: relative; width: 230px; height: 152px; display: flex; align-items: center; justify-content: center; }
  #wireCatSvg {
    width: 224px; height: 150px; overflow: visible;
    filter: drop-shadow(0 0 10px rgba(255, 85, 0, 0.42)); transition: filter 0.2s ease;
  }
  #wireVocalizer {
    position: absolute; bottom: 8px; left: 50%; transform: translateX(-50%);
    width: 156px; height: 34px; pointer-events: none;
  }
  .ear-group { transform-box: fill-box; transform-origin: center bottom; transition: transform 0.22s ease; }
  .optic-slit { transform-box: fill-box; transform-origin: center; transition: transform 0.18s ease, stroke 0.18s ease; }
  #wireScanLine { opacity: 0; transition: opacity 0.2s ease; }

  .wireframe-stage[data-state="IDLE"] #wireEarL { animation: wireIdleL 4.4s ease-in-out infinite; }
  .wireframe-stage[data-state="IDLE"] #wireEarR { animation: wireIdleR 4.4s ease-in-out infinite; }
  .wireframe-stage[data-state="IDLE"] .optic-slit { animation: wireBlink 4.6s infinite; }

  .wireframe-stage[data-state="LISTENING"] #wireCatSvg { filter: drop-shadow(0 0 18px rgba(255, 140, 0, 0.72)); }
  .wireframe-stage[data-state="LISTENING"] #wireEarL { transform: translateY(-4px) rotate(-6deg); }
  .wireframe-stage[data-state="LISTENING"] #wireEarR { transform: translateY(-4px) rotate(6deg); }
  .wireframe-stage[data-state="LISTENING"] .optic-slit { transform: scaleY(1.26); stroke: #ff8c00; }
  .wireframe-stage[data-state="LISTENING"] .ear-node { animation: nodePulse 0.9s ease-in-out infinite; }

  .wireframe-stage[data-state="THINKING"] .optic-slit { transform: scaleY(0.42); stroke: #ffb347; }
  .wireframe-stage[data-state="THINKING"] #wireScanLine { opacity: 0.95; animation: scanSweep 1.3s linear infinite; }

  .wireframe-stage[data-state="SPEAKING"] #wireCatSvg { filter: drop-shadow(0 0 20px rgba(255, 85, 0, 0.85)); }
  .wireframe-stage[data-state="SPEAKING"] .ear-node { fill: #ff8c00; }

  .wireframe-stage[data-state="ALERT"] #wireCatSvg { filter: drop-shadow(0 0 22px rgba(255, 42, 0, 0.95)); animation: alertFlash 0.55s ease-in-out infinite; }
  .wireframe-stage[data-state="ALERT"] #wireEarL { transform: rotate(-18deg) translateY(4px); }
  .wireframe-stage[data-state="ALERT"] #wireEarR { transform: rotate(18deg) translateY(4px); }
  .wireframe-stage[data-state="ALERT"] .wire-path { stroke: #ff2a00 !important; }

  @keyframes wireIdleL { 0%, 100% { transform: rotate(0deg); } 50% { transform: rotate(-2.5deg); } }
  @keyframes wireIdleR { 0%, 100% { transform: rotate(0deg); } 50% { transform: rotate(2.5deg); } }
  @keyframes wireBlink { 0%, 92%, 100% { transform: scaleY(1); } 96% { transform: scaleY(0.14); } }
  @keyframes scanSweep { 0% { transform: translateY(-14px); } 50% { transform: translateY(14px); } 100% { transform: translateY(-14px); } }
  @keyframes nodePulse { 0%, 100% { r: 2.8; opacity: 0.7; } 50% { r: 4.5; opacity: 1; } }
  @keyframes alertFlash { 0%, 100% { opacity: 1; } 50% { opacity: 0.62; } }

  .hud-ctrl-strip { width: 100%; display: flex; flex-direction: column; gap: 5px; }
  .hud-status-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .state-badge { font-size: 11px; letter-spacing: 1.6px; font-weight: 800; color: var(--accent-bright); text-transform: uppercase; }
  .state-sub { font-size: 11.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  #waveBar { width: 100%; height: 24px; border-radius: 6px; background: rgba(7, 8, 11, 0.72); border: 1px solid rgba(255, 85, 0, 0.22); }
  .btn-row { display: flex; gap: 7px; }
  .btn-row button { flex: 1; }
  .btn-glow { background: linear-gradient(135deg, rgba(255, 85, 0, 0.28), rgba(255, 140, 0, 0.34)); border-color: var(--accent); }

  .chat-feed {
    flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 7px; padding-right: 4px;
  }
  .turn { border-radius: 9px; padding: 8px 10px; font-size: 12.5px; line-height: 1.4; border: 1px solid rgba(255, 255, 255, 0.08); }
  .turn.user { align-self: flex-end; max-width: 85%; background: rgba(255, 85, 0, 0.16); border-color: rgba(255, 85, 0, 0.38); }
  .turn.sprite { align-self: flex-start; max-width: 92%; background: rgba(18, 21, 29, 0.92); border-color: rgba(255, 140, 0, 0.28); }
  .turn-meta { font-size: 10px; color: var(--accent-bright); letter-spacing: 0.7px; margin-bottom: 2px; text-transform: uppercase; }

  .confirm-inline {
    display: none; flex-direction: column; gap: 6px; padding: 9px 11px; border-radius: 9px;
    border: 1px solid var(--accent-alert); background: rgba(255, 42, 0, 0.14); flex-shrink: 0;
  }
  .cmd-bar { display: flex; gap: 7px; flex-shrink: 0; }
  .cmd-bar input { flex: 1; }

  .vitals-card { display: flex; flex-direction: column; gap: 7px; }
  .vital-row { display: flex; flex-direction: column; gap: 3px; }
  .vital-head { display: flex; justify-content: space-between; font-size: 11px; color: var(--muted); }
  .vital-head strong { color: var(--text); font-weight: 600; }
  .vital-track { height: 6px; border-radius: 999px; background: rgba(255, 255, 255, 0.08); overflow: hidden; }
  .vital-fill { height: 100%; width: 0%; background: linear-gradient(90deg, var(--accent), var(--accent-bright)); transition: width 0.35s ease; }

  .services-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
  .svc-pill {
    display: flex; justify-content: space-between; align-items: center; padding: 6px 8px; border-radius: 8px;
    border: 1px solid rgba(255, 85, 0, 0.22); background: rgba(7, 8, 11, 0.56); font-size: 11px;
  }
  .svc-pill span { color: var(--muted); }
  .svc-pill strong { color: var(--accent-bright); font-size: 10.5px; }

  .vault-modal {
    position: fixed; inset: 0; background: rgba(0, 0, 0, 0.78); display: none; align-items: center; justify-content: center; z-index: 40;
  }
  .vault-card {
    width: 470px; background: #0d1017; border: 1px solid var(--border); border-radius: 14px; padding: 18px;
    display: flex; flex-direction: column; gap: 10px;
  }
  .vault-row { display: grid; grid-template-columns: 155px 1fr; gap: 8px; align-items: center; font-size: 12px; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>SPRITE // CYBER-DECK</span>
    <span id="tierPill" class="pill">T1 · Hermes 3 (GPU 0)</span>
    <span id="hudTimerPill" class="pill" style="display:none; color:#ff8c00;">00:00</span>
  </div>
  <div class="top-controls">
    <button id="modeBtn" onclick="cycleOperatingMode()">Mode: Companion</button>
    <select id="voiceLang" onchange="changeVoiceLang()">
      <option value="auto">Voice: Auto (EN / TE / TA / ML / KN)</option>
      <option value="te">Telugu / Tenglish (తెలుగు)</option>
      <option value="ta">Tamil (தமிழ்)</option>
      <option value="ml">Malayalam (മലയാളം)</option>
      <option value="kn">Kannada (ಕನ್ನಡ)</option>
      <option value="en">Indian English</option>
    </select>
    <button id="connectGoogleBtn" onclick="connectGoogle()">Connect Google</button>
    <button id="overlayBtn" onclick="toggleOverlay()">Overlay Pill</button>
    <button onclick="runDoctor()">Run Doctor</button>
    <button id="audioBtn" onclick="toggleHudAudio()">Audio: ON</button>
    <button onclick="openVault()">API Vault</button>
  </div>
</header>

<div class="deck-grid">
  <section class="dock">
    <div class="panel-title"><span>Vision &amp; Context</span><button onclick="capturePreview()" style="padding:2px 7px; font-size:10px;">Snap</button></div>
    <div id="activeAppBadge" class="fg-badge">Foreground: Monitoring active window...</div>
    <div id="screenBox" class="screen-frame">
      <span id="screenHint" class="screen-placeholder">Click Look Screen (Ctrl+Alt+S) or Look Cam for RTX 3050 vision</span>
      <img id="screenImg" alt="Live view" />
      <div id="reticles"></div>
    </div>
    <div class="card-mini"><b>Tool &amp; Thought Trace</b><div id="thoughtText" style="margin-top:3px; color:#d8dfeb;">Ready on GPU 0 RTX 3050.</div></div>
    <div class="card-mini"><b>Active Tool / Target Lock</b><div id="toolText" style="margin-top:3px; color:var(--accent-bright);">None</div></div>
    <div class="quick-grid">
      <button onclick="runWhatISeeScreen()">Look Screen</button>
      <button onclick="snapCamera()">Look Cam</button>
      <button onclick="importContactsNow()">Import Contacts</button>
      <button onclick="sendTextCmd('check gmail')">Sync Gmail</button>
      <button onclick="sendTextCmd('quiz me on my projects')">Project Quiz</button>
      <button onclick="sendTextCmd('find a lightweight robotics simulator')">Sim Guide</button>
    </div>
    <button id="autoActBtn" class="act-btn" onclick="toggleAutoActOrStop()">AUTO-ACT: ON (Emergency Stop: Ctrl+Alt+X)</button>
  </section>

  <section class="center-stage">
    <div id="orbStage" class="wireframe-stage" data-state="IDLE" onclick="pushToTalk()" title="Click or Ctrl+Alt+J to Speak / Barge-In">
      <div class="wire-wrap">
        <svg id="wireCatSvg" viewBox="0 0 220 155" aria-label="Sprite Wireframe Cyber-Cat Silhouette">
          <!-- Outer minimal geometric framing arcs -->
          <path class="wire-path" d="M 30 92 L 22 72 L 34 48" fill="none" stroke="rgba(255,85,0,0.28)" stroke-width="1" />
          <path class="wire-path" d="M 190 92 L 198 72 L 186 48" fill="none" stroke="rgba(255,85,0,0.28)" stroke-width="1" />

          <!-- Left Wireframe Ear -->
          <g id="wireEarL" class="ear-group">
            <polyline class="wire-path" points="44,68 28,12 88,42" fill="none" stroke="#ff5500" stroke-width="2" stroke-linejoin="round" />
            <polyline class="wire-path" points="49,62 39,26 77,45" fill="none" stroke="rgba(255,140,0,0.58)" stroke-width="1" />
            <circle class="ear-node" cx="28" cy="12" r="2.8" fill="#ff8c00" />
            <circle class="ear-node" cx="55" cy="40" r="2" fill="#ff5500" />
          </g>

          <!-- Right Wireframe Ear -->
          <g id="wireEarR" class="ear-group">
            <polyline class="wire-path" points="176,68 192,12 132,42" fill="none" stroke="#ff5500" stroke-width="2" stroke-linejoin="round" />
            <polyline class="wire-path" points="171,62 181,26 143,45" fill="none" stroke="rgba(255,140,0,0.58)" stroke-width="1" />
            <circle class="ear-node" cx="192" cy="12" r="2.8" fill="#ff8c00" />
            <circle class="ear-node" cx="165" cy="40" r="2" fill="#ff5500" />
          </g>

          <!-- Minimalist brow bridge & angular jawline trace -->
          <path class="wire-path" d="M 88 42 Q 110 35 132 42" fill="none" stroke="rgba(255,85,0,0.65)" stroke-width="1.4" />
          <path class="wire-path" d="M 44 68 L 52 96 L 76 112" fill="none" stroke="rgba(255,85,0,0.34)" stroke-width="1.1" />
          <path class="wire-path" d="M 176 68 L 168 96 L 144 112" fill="none" stroke="rgba(255,85,0,0.34)" stroke-width="1.1" />

          <!-- Minimalist slanted cyber-optic eyes -->
          <polygon id="opticL" class="optic-slit wire-path" points="62,74 90,71 96,81 70,84" fill="rgba(255,85,0,0.12)" stroke="#ff5500" stroke-width="1.8" />
          <line class="wire-path" x1="72" y1="77" x2="88" y2="76" stroke="#ff8c00" stroke-width="1.4" />
          <polygon id="opticR" class="optic-slit wire-path" points="158,74 130,71 124,81 150,84" fill="rgba(255,85,0,0.12)" stroke="#ff5500" stroke-width="1.8" />
          <line class="wire-path" x1="132" y1="76" x2="148" y2="77" stroke="#ff8c00" stroke-width="1.4" />

          <!-- THINKING state telemetry scan beam -->
          <line id="wireScanLine" x1="46" y1="77" x2="174" y2="77" stroke="#ff8c00" stroke-width="1.5" stroke-dasharray="10 4" />
        </svg>
        <canvas id="wireVocalizer" width="156" height="34"></canvas>
      </div>
      <div class="hud-ctrl-strip">
        <div class="hud-status-row">
          <div id="orbState" class="state-badge">IDLE</div>
          <div id="orbDetail" class="state-sub">Local RTX 3050 · Hermes 3 ready (Qwen 3.5 Vision)</div>
        </div>
        <canvas id="waveBar" width="320" height="24"></canvas>
        <div class="btn-row">
          <button id="pttBtn" class="btn-glow" onclick="event.stopPropagation(); pushToTalk()">Push to Talk (Ctrl+Alt+J)</button>
          <button id="wakeBtn" onclick="event.stopPropagation(); toggleWake()">Wake "Sprite": ON</button>
        </div>
      </div>
    </div>

    <div id="chatFeed" class="chat-feed">
      <div class="turn sprite">
        <div class="turn-meta">Sprite · Cyber-Deck</div>
        <div>Hey, Sprite is online with hands-free voice, terminal shell execution &amp; Qwen 3.5 4B on GPU 0. Speak, type commands, or say "run git status" anytime.</div>
      </div>
    </div>

    <div id="confirmBox" class="confirm-inline">
      <div style="font-size:11px; font-weight:700; color:#ffd1cc; letter-spacing:0.8px;">ACTION CONFIRMATION REQUIRED (<span id="confirmTimer">45s</span>)</div>
      <div id="confirmDesc" style="font-size:12px; color:#fff;"></div>
      <div class="btn-row">
        <button class="btn-glow" onclick="sendConfirm('confirm')" style="border-color:#ff8c00;">Confirm</button>
        <button onclick="sendConfirm('cancel')" style="border-color:#ff2a00;">Cancel</button>
      </div>
    </div>

    <div class="cmd-bar">
      <input id="cmdInput" placeholder="Speak or type (e.g. 'confirm send message to manju hi', 'quiz me on my projects', 'what is the weather')" />
      <button class="btn-glow" onclick="sendCmd()">Send</button>
    </div>
  </section>

  <section class="dock">
    <div class="panel-title">
      <span>Hardware &amp; Cloud Sync</span>
      <button onclick="optimizeMemoryNow()" style="padding:2px 7px; font-size:10px;">Balance RAM</button>
    </div>
    <div id="hudVitals" class="vitals-card">
      <div class="vital-row"><div class="vital-head"><span>GPU 0 (RTX 3050)</span><strong id="hudGpu">--%</strong></div><div class="vital-track"><div id="hudGpuBar" class="vital-fill"></div></div></div>
      <div class="vital-row"><div class="vital-head"><span>System RAM (16 GB)</span><strong id="hudRam">--%</strong></div><div class="vital-track"><div id="hudRamBar" class="vital-fill"></div></div></div>
      <div class="vital-row"><div class="vital-head"><span>CPU Load</span><strong id="hudCpu">--%</strong></div><div class="vital-track"><div id="hudCpuBar" class="vital-fill"></div></div></div>
      <div class="vital-row"><div class="vital-head"><span>Battery</span><strong id="hudBat">--%</strong></div><div class="vital-track"><div id="hudBatBar" class="vital-fill"></div></div></div>
    </div>

    <div id="hudIntegrations" class="services-grid">
      <div class="svc-pill"><span>Gmail</span><strong id="intGmail">--</strong></div>
      <div class="svc-pill"><span>WhatsApp</span><strong id="intWa">--</strong></div>
      <div class="svc-pill"><span>Calendar</span><strong id="intCal">--</strong></div>
      <div class="svc-pill"><span>Contacts</span><strong id="intContacts">0</strong></div>
      <div class="svc-pill"><span>Supabase</span><strong id="intSupa">--</strong></div>
      <div class="svc-pill"><span>Brain GPU0</span><strong id="intOllama">--</strong></div>
    </div>

    <div class="panel-title" style="margin-top:4px;"><span>1 CLICK MACROS</span></div>
    <div class="quick-grid">
      <button onclick="runWhatISeeScreen()">What I See</button>
      <button onclick="sendTextCmd('check gmail')">Check Gmail</button>
      <button onclick="sendTextCmd('read whatsapp')">Read WhatsApp</button>
      <button onclick="sendTextCmd('start a 25 minute focus timer')">25m Focus</button>
      <button onclick="sendTextCmd('good morning')">Morning Brief</button>
      <button onclick="sendTextCmd('play music on youtube')">Play YouTube</button>
      <button id="camBtn" onclick="snapCamera()">Webcam Snapshot</button>
    </div>
    <div class="card-mini"><b>TOOL &amp; THOUGHT</b><div id="hudToolRight" style="margin-top:3px; color:#d8dfeb;">Ready on Hermes 3 3B (GPU 0).</div></div>
  </section>
</div>

<div id="vaultModal" class="vault-modal">
  <div class="vault-card">
    <div class="panel-title"><span>API Key Vault (.env)</span><button onclick="closeVault()">Close</button></div>
    <div class="vault-row"><label>Gemini API Key</label><input id="k_GEMINI_API_KEY" type="password" placeholder="optional" /></div>
    <div class="vault-row"><label>Groq API Key</label><input id="k_GROQ_API_KEY" type="password" placeholder="optional" /></div>
    <div class="vault-row"><label>Sarvam AI Key</label><input id="k_SARVAM_API_KEY" type="password" placeholder="optional" /></div>
    <div class="vault-row"><label>ElevenLabs Key</label><input id="k_ELEVENLABS_API_KEY" type="password" placeholder="optional" /></div>
    <button class="btn-glow" onclick="saveVault()">Save Keys to C:\SpriteAssistant\.env</button>
  </div>
</div>

<script>
const ws = new WebSocket(`ws://${location.host}/ws`);
let currentState = "IDLE";
let autoAct = true;
let handsFree = false;
let operatingMode = "companion";
let ttsLevel = 0.0;
const vocC = document.getElementById("wireVocalizer");
const vocCtx = vocC.getContext("2d");
const waveC = document.getElementById("waveBar");
const waveCtx = waveC.getContext("2d");
let tPhase = 0;

function drawWireframeAudio() {
  if (document.hidden || (typeof document.hasFocus === "function" && !document.hasFocus())) {
    setTimeout(() => requestAnimationFrame(drawWireframeAudio), 350);
    return;
  }
  tPhase += 0.14;
  const active = currentState === "SPEAKING" || currentState === "LISTENING";
  const ampScale = currentState === "SPEAKING" ? Math.max(0.32, ttsLevel) : (currentState === "LISTENING" ? 0.58 : 0.10);
  const strokeCol = currentState === "ALERT" ? "#ff2a00" : (currentState === "SPEAKING" ? "#ff8c00" : "#ff5500");

  // Smooth 60 FPS live wireframe ear sway/perk/fold & optic blink
  const earL = document.getElementById("wireEarL");
  const earR = document.getElementById("wireEarR");
  const opL = document.getElementById("opticL");
  const opR = document.getElementById("opticR");
  if (earL && earR) {
    let tilt = Math.sin(tPhase * 0.25) * 2.4;
    let liftY = Math.sin(tPhase * 0.18) * 1.2;
    if (currentState === "LISTENING") { tilt = 6.5 + Math.sin(tPhase * 0.8) * 1.8; liftY = -4.5; }
    else if (currentState === "SPEAKING") { tilt = 2.0 + Math.sin(tPhase * 1.6) * (4.5 * Math.max(0.25, ttsLevel)); liftY = -2.0; }
    else if (currentState === "ALERT") { tilt = 18.0; liftY = 4.0; }
    earL.style.transform = `translateY(${liftY.toFixed(2)}px) rotate(${(-tilt).toFixed(2)}deg)`;
    earR.style.transform = `translateY(${liftY.toFixed(2)}px) rotate(${tilt.toFixed(2)}deg)`;
  }
  if (opL && opR) {
    const blinkCycle = (tPhase * 0.12) % 6.283;
    const isBlink = currentState === "IDLE" && blinkCycle > 6.08;
    const scaleY = isBlink ? 0.14 : (currentState === "THINKING" ? 0.42 : (currentState === "LISTENING" ? 1.24 : 1.0));
    opL.style.transform = `scaleY(${scaleY})`;
    opR.style.transform = `scaleY(${scaleY})`;
  }

  // 1. Central wireframe muzzle plasma vocalizer + radial LISTENING pulse rings
  vocCtx.clearRect(0, 0, 156, 34);
  if (currentState === "LISTENING") {
    const r = ((tPhase * 10) % 28) + 4;
    vocCtx.beginPath();
    vocCtx.ellipse(78, 17, r * 2.2, Math.max(3, r * 0.5), 0, 0, Math.PI * 2);
    vocCtx.strokeStyle = `rgba(255, 140, 0, ${Math.max(0.1, 1 - r / 32).toFixed(2)})`;
    vocCtx.lineWidth = 1.2;
    vocCtx.stroke();
  }
  vocCtx.beginPath();
  for (let x = 0; x <= 156; x += 3) {
    const norm = (x - 78) / 78;
    const taper = Math.max(0.05, 1 - norm * norm);
    const y = 17 + Math.sin(x * 0.19 + tPhase * (active ? 1.8 : 0.7)) * (13 * ampScale * taper)
                 + Math.cos(x * 0.09 - tPhase * 1.2) * (4 * ampScale * taper);
    if (x === 0) vocCtx.moveTo(x, y); else vocCtx.lineTo(x, y);
  }
  vocCtx.strokeStyle = strokeCol;
  vocCtx.lineWidth = active ? 2.2 : 1.3;
  vocCtx.shadowColor = strokeCol;
  vocCtx.shadowBlur = active ? 10 : 4;
  vocCtx.stroke();
  vocCtx.shadowBlur = 0;

  // 2. Wide telemetry wavebar
  waveCtx.clearRect(0, 0, 320, 24);
  for (let i = 0; i < 32; i++) {
    const base = active ? (4 + ampScale * 14 * Math.abs(Math.sin(tPhase * 1.3 + i * 0.42))) : (2 + Math.abs(Math.sin(tPhase * 0.5 + i * 0.3)) * 3);
    waveCtx.fillStyle = currentState === "ALERT" ? "#ff2a00" : (i % 2 === 0 ? "#ff5500" : "#ff8c00");
    waveCtx.fillRect(i * 10 + 2, (24 - base) / 2, 6, base);
  }
  if (currentState !== "SPEAKING") ttsLevel *= 0.85;
  requestAnimationFrame(drawWireframeAudio);
}
drawWireframeAudio();

function renderChatHistory(items) {
  if (!Array.isArray(items) || !items.length) return;
  const feed = document.getElementById("chatFeed");
  feed.innerHTML = "";
  for (const item of items) {
    const div = document.createElement("div");
    div.className = `turn ${item.role === "user" ? "user" : "sprite"}`;
    const meta = document.createElement("div");
    meta.className = "turn-meta";
    meta.textContent = item.role === "user" ? "You" : `Sprite · ${item.tier || "T1"}`;
    const body = document.createElement("div");
    body.textContent = item.text || "";
    div.appendChild(meta);
    div.appendChild(body);
    feed.appendChild(div);
  }
  feed.scrollTop = feed.scrollHeight;
}

function updateAutoActUI() {
  const b = document.getElementById("autoActBtn");
  b.textContent = autoAct ? "AUTO-ACT: ON (Emergency Stop: Ctrl+Alt+X)" : "AUTO-ACT: PAUSED (Click to Resume)";
  b.classList.toggle("danger", !autoAct);
}

ws.onmessage = (ev) => {
  const d = JSON.parse(ev.data);
  if (d.type === "audio_level") {
    ttsLevel = Math.max(ttsLevel * 0.5, Number(d.level || 0));
    return;
  }
  if (d.type === "orb") {
    currentState = (d.state || "IDLE").toUpperCase();
    document.getElementById("orbStage").setAttribute("data-state", currentState);
    document.getElementById("orbState").textContent = currentState;
    if (d.detail) document.getElementById("orbDetail").textContent = d.detail;
  } else if (d.type === "user" || d.type === "reasoning") {
    if (d.chat_history) renderChatHistory(d.chat_history);
    if (d.type === "reasoning") {
      document.getElementById("thoughtText").textContent = d.thought || "";
      document.getElementById("toolText").textContent = `${d.tool_step || "Done"} (${d.latency_ms || 0} ms)`;
      if (d.tier) document.getElementById("tierPill").textContent = `${d.tier} · Hermes 3`;
    }
  } else if (d.type === "screen") {
    if (d.screenshot_b64) {
      const img = document.getElementById("screenImg");
      img.src = "data:image/jpeg;base64," + d.screenshot_b64;
      img.style.display = "block";
      document.getElementById("screenHint").style.display = "none";
    }
    const ret = document.getElementById("reticles");
    ret.innerHTML = "";
    (d.targets || []).forEach(t => {
      const el = document.createElement("div");
      el.className = "reticle";
      el.style.left = `${(t.x || 0.5) * 100}%`;
      el.style.top = `${(t.y || 0.5) * 100}%`;
      ret.appendChild(el);
    });
  } else if (d.type === "status") {
    autoAct = !!d.auto_act;
    handsFree = !!d.hands_free;
    operatingMode = d.operating_mode || "companion";
    currentState = (d.orb_state || "IDLE").toUpperCase();
    document.getElementById("orbStage").setAttribute("data-state", currentState);
    document.getElementById("orbState").textContent = currentState;
    document.getElementById("modeBtn").textContent = `Mode: ${operatingMode.charAt(0).toUpperCase() + operatingMode.slice(1)}`;
    document.getElementById("wakeBtn").textContent = handsFree ? 'Wake "Sprite": ON' : 'Wake "Sprite": OFF';
    if (d.voice_lang) document.getElementById("voiceLang").value = d.voice_lang;
    if (d.last_tier) document.getElementById("tierPill").textContent = `${d.last_tier} · ${d.active_provider || "Hermes 3"}`;
    if (d.proactive_hint && d.proactive_hint.window_title) {
      document.getElementById("activeAppBadge").textContent = `Foreground: ${d.proactive_hint.window_title}`;
    }
    if (d.chat_history) renderChatHistory(d.chat_history);
    const cb = document.getElementById("confirmBox");
    if (d.pending_confirmation) {
      cb.style.display = "flex";
      document.getElementById("confirmTimer").textContent = `${d.pending_confirmation.seconds_left || 45}s`;
      document.getElementById("confirmDesc").textContent = `Confirm: ${d.pending_confirmation.description}`;
    } else {
      cb.style.display = "none";
    }
    updateAutoActUI();
  }
};

let hudAudioOn = true;
function toggleHudAudio() {
  hudAudioOn = !hudAudioOn;
  document.getElementById("audioBtn").textContent = hudAudioOn ? "Audio: ON" : "Audio: OFF";
  ws.send(JSON.stringify({ type: "speak_toggle", enabled: hudAudioOn }));
}
function sendTextCmd(txt) { if (txt) ws.send(JSON.stringify({ type: "chat", text: txt })); }
function sendCmd() { const inp = document.getElementById("cmdInput"); const t = inp.value.trim(); if (!t) return; inp.value = ""; sendTextCmd(t); }
document.getElementById("cmdInput").addEventListener("keydown", e => { if (e.key === "Enter") sendCmd(); });
function pushToTalk() { ws.send(JSON.stringify({ type: "ptt" })); }
function toggleWake() { ws.send(JSON.stringify({ type: "wake", enabled: !handsFree })); }
function changeVoiceLang() { ws.send(JSON.stringify({ type: "voice_lang", lang: document.getElementById("voiceLang").value })); }
function capturePreview() { ws.send(JSON.stringify({ type: "capture_only" })); }
async function sendConfirm(decision) { await fetch("/api/confirm", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision }) }); }
async function runWhatISeeScreen() { await fetch("/api/what_i_see", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode: "screen", prompt: "Explain clearly what is on screen right now." }) }); }
async function snapCamera() { await fetch("/api/camera", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt: "Describe what you see in front of the camera right now." }) }); }
async function runDoctor() { await fetch("/api/doctor"); }
async function optimizeMemoryNow() { await fetch("/api/optimize_memory", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ force: true, unload_models: false }) }); }
async function importContactsNow() { await fetch("/api/contacts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "import_csv" }) }); }
async function cycleOperatingMode() {
  const order = ["companion", "code", "focus"];
  const next = order[(order.indexOf(operatingMode) + 1) % order.length];
  await fetch("/api/mode", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode: next }) });
}
async function toggleAutoActOrStop() {
  if (currentState === "THINKING" || currentState === "SPEAKING") {
    await fetch("/api/stop", { method: "POST" });
  } else {
    autoAct = !autoAct;
    ws.send(JSON.stringify({ type: "auto_act", enabled: autoAct }));
    updateAutoActUI();
  }
}
async function toggleOverlay() {
  const res = await fetch("/api/overlay", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "toggle" }) });
  const data = await res.json();
  document.getElementById("overlayBtn").textContent = data.running ? "Pill: ON" : "Overlay Pill";
}
async function connectGoogle() {
  const btn = document.getElementById("connectGoogleBtn");
  btn.textContent = "Connecting...";
  try {
    const res = await fetch("/api/google/connect", { method: "POST" });
    const data = await res.json();
    document.getElementById("thoughtText").textContent = data.message || "Google checked.";
    btn.textContent = data.authenticated ? "Google: ON" : "Connect Google";
  } finally {
    if (btn.textContent === "Connecting...") btn.textContent = "Connect Google";
  }
}
function openVault() { document.getElementById("vaultModal").style.display = "flex"; }
function closeVault() { document.getElementById("vaultModal").style.display = "none"; }
async function saveVault() {
  const keys = ["GEMINI_API_KEY", "GROQ_API_KEY", "SARVAM_API_KEY", "ELEVENLABS_API_KEY"];
  const body = {};
  for (const k of keys) {
    const v = (document.getElementById("k_" + k) || {}).value || "";
    if (v.trim()) body[k] = v.trim();
  }
  await fetch("/api/keys", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  closeVault();
}
async function pollHudVitals() {
  try {
    const r = await fetch("/api/vitals");
    const v = await r.json();
    const cpu = Math.round(v.cpu_percent || 0);
    const ram = Math.round(v.ram_percent || 0);
    const gpuPct = Math.round(v.gpu_percent || 0);
    const gpuTemp = v.gpu_temp_c != null ? `${Math.round(v.gpu_temp_c)}C` : "Idle";
    const vramStr = v.vram_used_mb != null ? `${Math.round(v.vram_used_mb)}/${Math.round(v.vram_total_mb || 6144)}M` : gpuTemp;
    const bat = v.battery_percent != null ? Math.round(v.battery_percent) : 100;
    document.getElementById("hudCpu").textContent = `${cpu}%`;
    document.getElementById("hudCpuBar").style.width = `${Math.min(100, cpu)}%`;
    document.getElementById("hudRam").textContent = `${ram}%`;
    document.getElementById("hudRamBar").style.width = `${Math.min(100, ram)}%`;
    document.getElementById("hudGpu").textContent = `${gpuPct}% · ${vramStr} · ${gpuTemp}`;
    document.getElementById("hudGpuBar").style.width = `${Math.min(100, Math.max(8, gpuPct))}%`;
    document.getElementById("hudBat").textContent = v.battery_percent != null ? `${bat}%` : "AC";
    document.getElementById("hudBatBar").style.width = `${Math.min(100, bat)}%`;
    const tp = document.getElementById("hudTimerPill");
    if (v.active_timer && v.active_timer.remaining_seconds >= 0) {
      tp.style.display = "inline-block";
      tp.textContent = `${v.active_timer.formatted}`;
    } else {
      tp.style.display = "none";
    }
    const ir = await fetch("/api/integrations");
    const ig = await ir.json();
    document.getElementById("intGmail").textContent = ig.gmail.mode === "google_api" ? "API" : "Web";
    document.getElementById("intCal").textContent = ig.calendar.mode === "google_api" ? "API" : "Web";
    document.getElementById("intWa").textContent = ig.whatsapp.desktop_installed ? "App" : "Web";
    document.getElementById("intContacts").textContent = String(ig.contacts_count ?? 0);
    document.getElementById("intSupa").textContent = ig.supabase.configured ? "Enc·Sync" : "Local";
    document.getElementById("intOllama").textContent = ig.ollama.live ? "GPU0" : "Off";
  } catch (e) {}
}
pollHudVitals();
setInterval(pollHudVitals, 3000);
</script>
</body>
</html>
"""


OVERLAY_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>SPRITE // OVERLAY</title>
<style>
  :root { --bg: rgba(7, 8, 11, 0.86); --accent: #ff5500; --bright: #ff8c00; --border: rgba(255, 85, 0, 0.42); --text: #f5f7fa; --muted: #9aa3b2; }
  * { box-sizing: border-box; font-family: "Segoe UI", system-ui, sans-serif; }
  html, body {
    margin: 0; width: 100vw; height: 100vh; overflow: hidden;
    background: var(--bg); backdrop-filter: blur(18px); color: var(--text);
    border: 1px solid var(--border); border-radius: 14px; display: flex; flex-direction: column;
    box-shadow: 0 0 24px rgba(255, 85, 0, 0.22);
  }
  .ov-header {
    height: 28px; padding: 0 10px; display: flex; align-items: center; justify-content: space-between;
    border-bottom: 1px solid rgba(255, 85, 0, 0.25); background: rgba(15, 17, 23, 0.92);
    -webkit-app-region: no-drag; flex-shrink: 0; position: relative; z-index: 30;
  }
  .ov-brand { display: flex; align-items: center; gap: 5px; font-size: 10px; font-weight: 700; letter-spacing: 1px; color: var(--accent); }
  .ov-drag-handle { -webkit-app-region: drag; cursor: move; padding: 3px 4px; user-select: none; }
  .ov-pill { font-size: 9px; padding: 1px 6px; border-radius: 999px; border: 1px solid var(--border); color: var(--text); cursor: pointer; -webkit-app-region: no-drag; pointer-events: auto; position: relative; z-index: 35; }
  .ov-header button, .ov-btns button, .ov-confirm button { -webkit-app-region: no-drag; pointer-events: auto; position: relative; z-index: 35; }
  .ov-main { flex: 1; padding: 8px 10px; display: flex; flex-direction: column; justify-content: space-between; gap: 6px; min-height: 0; }
  .pill-row { display: flex; align-items: center; gap: 10px; min-height: 0; }
  .wire-orb-wrap {
    width: 68px; height: 64px; position: relative; flex-shrink: 0; cursor: pointer;
    border-radius: 10px; border: 1px solid rgba(255, 85, 0, 0.28); background: rgba(7, 8, 11, 0.72);
    display: flex; flex-direction: column; align-items: center; justify-content: center;
  }
  #ovWireCatSvg { width: 62px; height: 44px; filter: drop-shadow(0 0 6px rgba(255,85,0,0.45)); }
  #ovOrbCanvas { width: 58px; height: 14px; }
  .ov-readout { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
  .ov-summary {
    font-size: 11.5px; line-height: 1.3; color: var(--text);
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  .ov-telemetry { display: flex; gap: 10px; font-size: 9.5px; color: var(--muted); }
  .ov-telemetry b { color: var(--bright); font-weight: 600; }
  .ov-confirm { display: none; gap: 4px; }
  .ov-confirm button { flex: 1; padding: 3px 4px; font-size: 9.5px; }
  .ov-btns { display: flex; gap: 4px; flex-shrink: 0; }
  .ov-btns button { flex: 1 1 0; min-width: 0; padding: 4px 3px; font-size: 9.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  button {
    background: #141720; color: var(--text); border: 1px solid var(--border);
    border-radius: 7px; font-weight: 600; cursor: pointer;
  }
  button:hover { border-color: var(--bright); box-shadow: 0 0 8px rgba(255,85,0,0.3); }
  .btn-primary { background: linear-gradient(135deg, rgba(255,85,0,0.34), rgba(255,140,0,0.40)); border-color: var(--accent); }
</style>
</head>
<body>
  <div class="ov-header">
    <div class="ov-brand">
      <span class="ov-drag-handle pywebview-drag-region" title="Drag Overlay">SPRITE // OVERLAY</span>
      <span id="ovTier" class="ov-pill">T1</span>
      <span id="ovMode" class="ov-pill" onclick="cycleOvMode()">companion</span>
      <span id="ovState" class="ov-pill">IDLE</span>
      <span id="ovTimerBadge" class="ov-pill" style="display:none; color:#ff8c00;">00:00</span>
    </div>
    <div style="display:flex; gap:3px; align-items:center;">
      <button id="ovMuteBtn" type="button" onclick="toggleOvMute()" style="padding:1px 5px; font-size:8.5px;">Audio</button>
      <button id="ovFadeBtn" type="button" onclick="toggleFade()" style="padding:1px 5px; font-size:8.5px;">Fade</button>
      <button id="ovCloseBtn" type="button" onclick="closeOverlayWin()" style="padding:1px 6px; font-size:9px; color:#ff6b6b;" title="Close Overlay">x</button>
    </div>
  </div>
  <div class="ov-main">
    <div id="ovChips" style="display:none;"></div>
    <div class="pill-row">
      <div class="wire-orb-wrap" onclick="toggleMicPtt()" title="Click to Speak / Barge-In (Ctrl+Alt+J)">
        <svg id="ovWireCatSvg" viewBox="0 0 110 74" aria-label="Sprite Wireframe Pill">
          <g id="ovWireEarL" style="transform-origin:28px 40px;"><polyline points="20,40 12,8 44,24" fill="none" stroke="#ff5500" stroke-width="2" /></g>
          <g id="ovWireEarR" style="transform-origin:82px 40px;"><polyline points="90,40 98,8 66,24" fill="none" stroke="#ff5500" stroke-width="2" /></g>
          <path d="M 44 24 Q 55 20 66 24" fill="none" stroke="rgba(255,140,0,0.7)" stroke-width="1.2" />
          <polygon id="ovOpticL" points="30,44 45,42 48,48 34,50" style="transform-origin:39px 46px;" fill="rgba(255,85,0,0.16)" stroke="#ff5500" stroke-width="1.6" />
          <polygon id="ovOpticR" points="80,44 65,42 62,48 76,50" style="transform-origin:71px 46px;" fill="rgba(255,85,0,0.16)" stroke="#ff5500" stroke-width="1.6" />
          <line id="ovScanLine" x1="24" y1="46" x2="86" y2="46" stroke="#ff8c00" stroke-width="1.3" stroke-dasharray="6 3" opacity="0" />
        </svg>
        <canvas id="ovOrbCanvas" width="58" height="14"></canvas>
      </div>
      <div class="ov-readout">
        <div id="ovSummary" class="ov-summary">Wireframe Pill ready. Tap icon or press Ctrl+Alt+J.</div>
        <div class="ov-telemetry">
          <span>GPU0 <b id="vGpu">--%</b></span>
          <span>RAM <b id="vRam">--%</b></span>
          <span id="ovLinksPill">G·WA·SB</span>
        </div>
      </div>
    </div>
    <div id="ovConfirmRow" class="ov-confirm">
      <button class="btn-primary" onclick="ovConfirm('confirm')">Confirm</button>
      <button onclick="ovConfirm('cancel')" style="border-color:#ff2a00;">Cancel</button>
    </div>
    <div class="ov-btns">
      <button id="seeBtn" class="btn-primary" onclick="whatISee('screen')" title="Ctrl+Alt+S">What I See</button>
      <button onclick="lookCam()">Cam</button>
      <button onclick="toggleMicPtt()" title="Ctrl+Alt+J">Mic</button>
      <button onclick="openFullDeck()">Full Deck</button>
    </div>
  </div>
<script>
const ws = new WebSocket(`ws://${location.host}/ws`);
let ovMode = "companion";
let ovState = "IDLE";
let ovMuted = false;
let ovTtsLvl = 0.0;
const oC = document.getElementById("ovOrbCanvas");
const oCtx = oC.getContext("2d");
let ph = 0;

function drawOvVocalizer() {
  if (document.hidden) {
    setTimeout(() => requestAnimationFrame(drawOvVocalizer), 350);
    return;
  }
  ph += 0.16;
  const active = ovState === "SPEAKING" || ovState === "LISTENING";
  const amp = ovState === "SPEAKING" ? Math.max(0.32, ovTtsLvl) : (ovState === "LISTENING" ? 0.58 : 0.14);

  // Smooth 60 FPS overlay wireframe ear/optic/scan animation
  const elL = document.getElementById("ovWireEarL");
  const elR = document.getElementById("ovWireEarR");
  const opL = document.getElementById("ovOpticL");
  const opR = document.getElementById("ovOpticR");
  const scL = document.getElementById("ovScanLine");
  if (elL && elR) {
    let tilt = Math.sin(ph * 0.25) * 2.5;
    if (ovState === "LISTENING") tilt = 6.5;
    else if (ovState === "SPEAKING") tilt = 2.0 + Math.sin(ph * 1.4) * (4.0 * Math.max(0.3, ovTtsLvl));
    else if (ovState === "ALERT") tilt = 17.0;
    elL.style.transform = `rotate(${(-tilt).toFixed(2)}deg)`;
    elR.style.transform = `rotate(${tilt.toFixed(2)}deg)`;
  }
  if (opL && opR) {
    const blink = (ph * 0.11) % 6.283 > 6.08 && ovState === "IDLE";
    const sy = blink ? 0.15 : (ovState === "THINKING" ? 0.45 : (ovState === "LISTENING" ? 1.22 : 1.0));
    opL.style.transform = `scaleY(${sy})`;
    opR.style.transform = `scaleY(${sy})`;
  }
  if (scL) {
    scL.setAttribute("opacity", ovState === "THINKING" ? "0.95" : "0");
    if (ovState === "THINKING") scL.setAttribute("transform", `translate(0 ${(Math.sin(ph * 0.8) * 8).toFixed(1)})`);
  }

  oCtx.clearRect(0, 0, 58, 14);
  if (ovState === "LISTENING") {
    const r = ((ph * 5) % 18) + 4;
    oCtx.beginPath();
    oCtx.ellipse(29, 7, r * 1.4, Math.max(2, r * 0.35), 0, 0, Math.PI * 2);
    oCtx.strokeStyle = `rgba(255, 140, 0, ${Math.max(0.15, 1 - r / 22).toFixed(2)})`;
    oCtx.lineWidth = 1.0;
    oCtx.stroke();
  }
  oCtx.beginPath();
  for (let x = 0; x <= 58; x += 2) {
    const y = 7 + Math.sin(x * 0.28 + ph * (active ? 1.8 : 0.7)) * (5 * amp);
    if (x === 0) oCtx.moveTo(x, y); else oCtx.lineTo(x, y);
  }
  oCtx.strokeStyle = ovState === "ALERT" ? "#ff2a00" : (ovState === "SPEAKING" ? "#ff8c00" : "#ff5500");
  oCtx.lineWidth = active ? 1.8 : 1.1;
  oCtx.stroke();
  if (ovState !== "SPEAKING") ovTtsLvl *= 0.85;
  requestAnimationFrame(drawOvVocalizer);
}
drawOvVocalizer();

ws.onmessage = (ev) => {
  const d = JSON.parse(ev.data);
  if (d.type === "overlay_close") { closeOverlayWin(); return; }
  if (d.type === "audio_level") { ovTtsLvl = Math.max(ovTtsLvl * 0.5, Number(d.level || 0)); return; }
  if (d.type === "orb") {
    ovState = (d.state || "IDLE").toUpperCase();
    document.getElementById("ovState").textContent = ovState;
    document.getElementById("ovWireCatSvg").style.filter =
      ovState === "ALERT" ? "drop-shadow(0 0 10px #ff2a00)" : "drop-shadow(0 0 8px rgba(255,85,0,0.65))";
  } else if (d.type === "reasoning") {
    if (d.tier) document.getElementById("ovTier").textContent = d.tier;
    if (d.reply) document.getElementById("ovSummary").textContent = d.reply;
  } else if (d.type === "status") {
    ovMode = d.operating_mode || "companion";
    ovState = (d.orb_state || "IDLE").toUpperCase();
    ovMuted = d.speak_enabled === false;
    document.getElementById("ovMode").textContent = ovMode;
    document.getElementById("ovState").textContent = ovState;
    document.getElementById("ovMuteBtn").textContent = ovMuted ? "Muted" : "Audio";
    document.getElementById("ovConfirmRow").style.display = d.pending_confirmation ? "flex" : "none";
  }
};

let ovFaded = false;
function toggleFade() {
  ovFaded = !ovFaded;
  document.documentElement.style.opacity = ovFaded ? "0.42" : "1.0";
  document.getElementById("ovFadeBtn").textContent = ovFaded ? "Solid" : "Fade";
  try { if (window.pywebview && window.pywebview.api && window.pywebview.api.toggle_fade) window.pywebview.api.toggle_fade(); } catch (e) {}
}
async function closeOverlayWin() {
  try { if (window.pywebview && window.pywebview.api && window.pywebview.api.close_overlay) window.pywebview.api.close_overlay(); } catch (e) {}
  try { await fetch("/api/overlay", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "close" }) }); } catch (e) {}
  try { window.close(); } catch (e) {}
}
async function whatISee(mode) { await fetch("/api/what_i_see", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode, prompt: "Summarize concisely." }) }); }
async function lookCam() { await fetch("/api/camera", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt: "Describe who or what is visible briefly." }) }); }
async function toggleMicPtt() { await fetch("/api/mic_toggle", { method: "POST" }); }
async function toggleOvMute() { ws.send(JSON.stringify({ type: "speak_toggle", enabled: ovMuted })); }
async function ovConfirm(decision) { await fetch("/api/confirm", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision }) }); }
async function cycleOvMode() {
  const order = ["companion", "code", "focus"];
  const next = order[(order.indexOf(ovMode) + 1) % order.length];
  await fetch("/api/mode", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode: next }) });
}
async function openFullDeck() {
  const res = await fetch("/api/app/open", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ spawn_if_missing: true }) });
  const d = await res.json();
  if (!d.restored && !d.spawned && d.url) window.open(d.url, "_blank");
}
async function pollPill() {
  try {
    const r = await fetch("/api/vitals");
    const v = await r.json();
    document.getElementById("vGpu").textContent = v.gpu_percent != null ? `${Math.round(v.gpu_percent)}%` : "Idle";
    document.getElementById("vRam").textContent = `${Math.round(v.ram_percent || 0)}%`;
    const tb = document.getElementById("ovTimerBadge");
    if (v.active_timer && v.active_timer.remaining_seconds >= 0) { tb.style.display = "inline-block"; tb.textContent = v.active_timer.formatted; }
    else { tb.style.display = "none"; }
    const ir = await fetch("/api/integrations");
    const ig = await ir.json();
    document.getElementById("ovLinksPill").textContent =
      `${ig.gmail.mode === "google_api" ? "G:API" : "G:Web"}·${ig.whatsapp.desktop_installed ? "WA:App" : "WA:Web"}·${ig.supabase.configured ? "SB:Enc" : "Loc"}`;
  } catch (e) {}
}
pollPill();
setInterval(pollPill, 3000);
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> str:
    if request.query_params.get("overlay") == "1":
        return OVERLAY_HTML
    return HUD_HTML


@app.get("/api/health")
async def health() -> JSONResponse:
    snap = await asyncio.to_thread(runtime.status_snapshot)
    return JSONResponse({"status": "ok", **snap})


@app.api_route("/api/doctor", methods=["GET", "POST"])
async def doctor() -> JSONResponse:
    res = await asyncio.to_thread(runtime.run_doctor)
    return JSONResponse(res)


@app.api_route("/api/mic_test", methods=["GET", "POST"])
async def mic_test() -> JSONResponse:
    res = await asyncio.to_thread(runtime.ears.measure_mic_rms)
    return JSONResponse(res)


@app.get("/api/copilot")
async def copilot_hints() -> JSONResponse:
    return JSONResponse(COPILOT.get_proactive_hint())


@app.get("/api/integrations")
async def integrations_status() -> JSONResponse:
    from sprite_contacts import CONTACTS
    from sprite_google_bridge import get_workspace_status
    from sprite_whatsapp_bridge import whatsapp_status

    ws_info = await asyncio.to_thread(get_workspace_status)
    wa_info = await asyncio.to_thread(whatsapp_status, CONTACTS)
    supa_info = is_cloud_sync_configured()
    llms = await asyncio.to_thread(probe_all_sprite_llms, 0.35)
    ol = llms.get("ollama")
    return JSONResponse(
        {
            "ok": True,
            "gmail": {
                "ready": True,
                "mode": ws_info.get("gmail_mode", "browser_vision"),
                "credentials_configured": ws_info.get("credentials_configured", False),
            },
            "calendar": {
                "ready": True,
                "mode": ws_info.get("calendar_mode", "browser_vision"),
                "credentials_configured": ws_info.get("credentials_configured", False),
            },
            "whatsapp": {
                "ready": True,
                "mode": wa_info.get("mode", "web"),
                "desktop_installed": wa_info.get("desktop_installed", False),
                "contacts_count": wa_info.get("contacts_count", 0),
            },
            "supabase": {
                "ready": bool(supa_info.get("configured")),
                "configured": bool(supa_info.get("configured")),
                "mode": supa_info.get("mode", "local"),
            },
            "ollama": {
                "ready": bool(ol and ol.live),
                "live": bool(ol and ol.live),
                "model": ol.selected_model if ol else "",
            },
            "contacts_count": len(CONTACTS.list_contacts()),
        }
    )


@app.get("/api/vitals")
async def hardware_vitals() -> JSONResponse:
    gov = await asyncio.to_thread(maybe_govern_memory, 80.0, 45.0, runtime.trim_idle_caches)
    vitals = (gov.get("vitals") if isinstance(gov, dict) and gov.get("vitals") else None) or await asyncio.to_thread(get_system_vitals)
    return JSONResponse(
        {
            **vitals,
            "governor_triggered": bool(gov and gov.get("triggered")),
            "active_timer": runtime.timers.get_active_timer(),
            "timers": runtime.timers.list_timers(),
        }
    )


@app.api_route("/api/optimize_memory", methods=["GET", "POST"])
async def optimize_memory_endpoint(request: Request) -> JSONResponse:
    force = True
    unload_models = True
    if request.method == "POST":
        try:
            body = await request.json()
            if isinstance(body, dict):
                if "force" in body:
                    force = bool(body["force"])
                if "unload_models" in body:
                    unload_models = bool(body["unload_models"])
        except Exception:
            pass
    res = await asyncio.to_thread(optimize_memory_and_gpu, force, 82.0, unload_models, runtime.trim_idle_caches)
    runtime.push_reasoning("Executed balanced RAM & GPU 0 VRAM governor.", "Memory Governor", res["summary"], 1.0, tier="T1")
    return JSONResponse(res)


@app.api_route("/api/contacts", methods=["GET", "POST"])
async def contacts_endpoint(request: Request) -> JSONResponse:
    from sprite_contacts import CONTACTS, import_google_contacts_csv, sync_google_contacts_api

    if request.method == "GET":
        q = str(request.query_params.get("q") or "").strip()
        items = CONTACTS.list_contacts(query=q)
        return JSONResponse({"ok": True, "count": len(items), "contacts": items})

    body: dict[str, Any] = {}
    try:
        raw = await request.json()
        if isinstance(raw, dict):
            body = raw
    except Exception:
        pass

    action = str(body.get("action") or "").strip().lower()
    if action == "import_csv" or body.get("csv_path"):
        res = await asyncio.to_thread(import_google_contacts_csv, body.get("csv_path"))
        return JSONResponse(res)
    if action == "sync_api":
        res = await asyncio.to_thread(sync_google_contacts_api)
        return JSONResponse(res)

    name = str(body.get("name") or "").strip()
    if not name:
        return JSONResponse({"ok": False, "error": "Provide contact name or action='import_csv'."}, status_code=400)
    rec = CONTACTS.save_contact(
        name=name,
        phone=str(body.get("phone") or ""),
        email=str(body.get("email") or ""),
        aliases=list(body.get("aliases") or []) if isinstance(body.get("aliases"), list) else None,
        notes=str(body.get("notes") or ""),
        source=str(body.get("source") or "manual"),
    )
    return JSONResponse({"ok": True, "contact": rec, "count": len(CONTACTS.list_contacts())})


@app.api_route("/api/google/connect", methods=["GET", "POST"])
async def google_connect_endpoint(request: Request) -> JSONResponse:
    from sprite_google_bridge import connect_google_account, get_workspace_status

    if request.method == "GET":
        return JSONResponse(get_workspace_status())
    dry_run = False
    try:
        body = await request.json()
        if isinstance(body, dict) and "dry_run" in body:
            dry_run = bool(body["dry_run"])
    except Exception:
        pass
    res = await asyncio.to_thread(connect_google_account, dry_run)
    if res.get("message"):
        runtime.push_reasoning("Processed Google OAuth connect request.", "Google Workspace · Connect", str(res["message"]), 1.0, tier="T1")
    return JSONResponse(res)


@app.api_route("/api/timers", methods=["GET", "POST"])
async def timers_endpoint(request: Request) -> JSONResponse:
    if request.method == "GET":
        return JSONResponse(
            {
                "ok": True,
                "active_timer": runtime.timers.get_active_timer(),
                "timers": runtime.timers.list_timers(),
            }
        )
    action = "start"
    duration = "25m"
    label = "Pomodoro focus session"
    kind = "pomodoro"
    try:
        body = await request.json()
        if isinstance(body, dict):
            action = str(body.get("action") or action).lower()
            duration = str(body.get("duration") or duration)
            label = str(body.get("label") or label)
            kind = str(body.get("kind") or kind)
    except Exception:
        pass
    if action in ("cancel", "stop", "clear"):
        stopped = runtime.timers.cancel_active()
        msg = f"Cancelled timer: {stopped['label']}." if stopped else "No active timer running."
        runtime.broadcast(runtime.status_snapshot())
        return JSONResponse({"ok": True, "cancelled": stopped, "message": msg})
    item = runtime.timers.start_timer(duration=duration, label=label, kind=kind)
    runtime.push_reasoning("Started focus countdown timer.", f"Timer · {item['label']}", f"Started {item['label']} ({item['formatted']}).", 1.0, tier="T1")
    runtime.broadcast(runtime.status_snapshot())
    return JSONResponse({"ok": True, "timer": item, "active_timer": runtime.timers.get_active_timer()})


@app.api_route("/api/clipboard/explain", methods=["GET", "POST"])
async def clipboard_explain_endpoint(request: Request) -> JSONResponse:
    instruction = "explain"
    copy_reply = False
    clip_text: str | None = None
    if request.method == "POST":
        try:
            body = await request.json()
            if isinstance(body, dict):
                instruction = str(body.get("instruction") or instruction)
                copy_reply = bool(body.get("copy_reply", False))
                if "text" in body and body["text"] is not None:
                    clip_text = str(body["text"])
        except Exception:
            pass
    res = await asyncio.to_thread(explain_clipboard, instruction, runtime.brain, copy_reply, clip_text)
    if res.get("summary"):
        runtime.push_reasoning("Analyzed clipboard snippet.", "Smart Clipboard AI", res["summary"], tier="T2")
    return JSONResponse(res)


@app.post("/api/mic_toggle")
async def mic_toggle_endpoint() -> JSONResponse:
    res = await asyncio.to_thread(runtime.toggle_mic_and_wake)
    return JSONResponse(res)


@app.post("/api/app/open")
async def open_full_app_endpoint(request: Request) -> JSONResponse:
    spawn_if_missing = True
    try:
        body = await request.json()
        if isinstance(body, dict) and "spawn_if_missing" in body:
            spawn_if_missing = bool(body["spawn_if_missing"])
    except Exception:
        pass
    res = await asyncio.to_thread(runtime.restore_or_open_main_app)
    if not res.get("restored") and spawn_if_missing:
        pyw = Path(__file__).resolve().parent / ".venv" / "Scripts" / "pythonw.exe"
        exe = str(pyw if pyw.exists() else Path(sys.executable))
        app_script = Path(__file__).resolve().parent / "sprite_app.py"
        subprocess.Popen([exe, str(app_script), "--no-overlay"], cwd=str(Path(__file__).resolve().parent), shell=False)
        res["spawned"] = True
    return JSONResponse(res)


@app.post("/api/app/hide")
async def hide_full_app_endpoint() -> JSONResponse:
    res = await asyncio.to_thread(runtime.hide_main_app)
    return JSONResponse(res)


@app.api_route("/api/model", methods=["GET", "POST"])
async def model_endpoint(request: Request) -> JSONResponse:
    llms = await asyncio.to_thread(probe_all_sprite_llms, 0.4)
    ol = llms.get("ollama")
    available = list(ol.models) if ol else []
    if request.method == "POST":
        chosen = ""
        try:
            body = await request.json()
            if isinstance(body, dict):
                chosen = str(body.get("model") or "").strip()
        except Exception:
            pass
        if chosen:
            runtime.brain.model_override = chosen
            runtime.brain.refresh()
            runtime.broadcast(runtime.status_snapshot())
            return JSONResponse({"ok": True, "model": chosen, "available_models": available})
        runtime.brain.model_override = None
        runtime.brain.refresh()
        runtime.broadcast(runtime.status_snapshot())
        return JSONResponse({"ok": True, "model": runtime.brain.active.selected_model if runtime.brain.active else "", "available_models": available})
    active_model = runtime.brain.model_override or (runtime.brain.active.selected_model if runtime.brain.active else (ol.selected_model if ol else ""))
    return JSONResponse({"ok": True, "model": active_model, "available_models": available})


@app.post("/api/shutdown")
async def shutdown_endpoint() -> JSONResponse:
    runtime.shutdown_completely()

    def _exit_soon() -> None:
        time.sleep(0.25)
        os._exit(0)

    threading.Thread(target=_exit_soon, daemon=True, name="SpriteExit").start()
    return JSONResponse({"ok": True, "shutting_down": True})


@app.api_route("/api/mode", methods=["GET", "POST"])
async def operating_mode_endpoint(request: Request) -> JSONResponse:
    if request.method == "GET":
        return JSONResponse({"ok": True, "mode": runtime.operating_mode, "speak_enabled": runtime.speak_enabled})
    chosen = runtime.operating_mode
    try:
        body = await request.json()
        if isinstance(body, dict) and body.get("mode"):
            chosen = str(body["mode"])
    except Exception:
        pass
    return JSONResponse(runtime.set_operating_mode(chosen))


@app.api_route("/api/overlay", methods=["GET", "POST"])
async def overlay_endpoint(request: Request) -> JSONResponse:
    if request.method == "GET":
        running, pid = is_overlay_running()
        return JSONResponse({"ok": True, "running": running, "pid": pid, "url": f"{UI_URL}/?overlay=1"})
    action = "toggle"
    corner = "bottom-right"
    try:
        body = await request.json()
        if isinstance(body, dict):
            action = str(body.get("action") or action).lower()
            corner = str(body.get("corner") or corner).lower()
    except Exception:
        pass
    running, pid = is_overlay_running()
    if action == "close":
        runtime.broadcast({"type": "overlay_close"})
        stopped = stop_overlay_process()
        return JSONResponse({"ok": True, "running": False, "stopped": stopped})
    if action == "open":
        if running:
            try:
                import ctypes

                user32 = ctypes.windll.user32
                hwnd = user32.FindWindowW(None, "SPRITE OVERLAY")
                if hwnd:
                    user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)
                    user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
            return JSONResponse({"ok": True, "running": True, "pid": pid, "already_running": True, "url": f"{UI_URL}/?overlay=1"})
        return JSONResponse(launch_overlay_background(corner=corner))
    if action == "toggle" and running:
        stopped = stop_overlay_process()
        return JSONResponse({"ok": True, "running": False, "stopped": stopped})
    return JSONResponse(launch_overlay_background(corner=corner))


@app.api_route("/api/what_i_see", methods=["GET", "POST"])
async def what_i_see_endpoint(request: Request) -> JSONResponse:
    prompt = "Explain clearly what I am looking at right now."
    mode = str(request.query_params.get("mode") or "auto")
    speak = True
    qp = request.query_params.get("prompt")
    if qp:
        prompt = qp
    qs = request.query_params.get("speak")
    if qs is not None:
        speak = qs.lower() not in ("0", "false", "no")
    if request.method == "POST":
        try:
            body = await request.json()
            if isinstance(body, dict):
                prompt = str(body.get("prompt") or prompt)
                mode = str(body.get("mode") or mode)
                if "speak" in body:
                    speak = bool(body["speak"])
        except Exception:
            pass
    res = await asyncio.to_thread(runtime.run_what_i_see, prompt, mode, speak)
    return JSONResponse(res)


@app.post("/api/confirm")
async def confirm_endpoint(payload: ConfirmPayload) -> JSONResponse:
    return JSONResponse(runtime.confirm_action(payload.decision))


@app.api_route("/api/camera", methods=["GET", "POST"])
async def camera_vision_endpoint(request: Request) -> JSONResponse:
    from sprite_camera import DEFAULT_CAMERA_PROMPT

    prompt = DEFAULT_CAMERA_PROMPT
    speak = True
    qp = request.query_params.get("prompt")
    if qp:
        prompt = qp
    qs = request.query_params.get("speak")
    if qs is not None:
        speak = qs.lower() not in ("0", "false", "no")
    if request.method == "POST":
        try:
            body = await request.json()
            if isinstance(body, dict):
                prompt = str(body.get("prompt") or prompt)
                if "speak" in body:
                    speak = bool(body["speak"])
        except Exception:
            pass
    res = await asyncio.to_thread(runtime.run_camera, prompt, speak)
    return JSONResponse(res)


@app.get("/api/memory")
async def get_memory() -> JSONResponse:
    return JSONResponse({"ok": True, "memory": read_memory(), "skills": list_skills()})


@app.post("/api/memory")
async def post_memory(payload: MemoryPayload) -> JSONResponse:
    msg = remember_fact(payload.note, section=payload.section)
    return JSONResponse({"ok": True, "message": msg, "memory": read_memory()})


@app.api_route("/api/cloud_sync", methods=["GET", "POST"])
async def cloud_sync_endpoint(request: Request) -> JSONResponse:
    if request.method == "POST":
        try:
            body = await request.json()
            if isinstance(body, dict) and (body.get("supabase_url") or body.get("supabase_key")):
                configure_supabase_env(
                    supabase_url=str(body.get("supabase_url") or ""),
                    supabase_key=str(body.get("supabase_key") or ""),
                    key_name=str(body.get("key_name") or "SUPABASE_ANON_KEY"),
                )
        except Exception:
            pass
        pull_res = await asyncio.to_thread(ENTITY_MEMORY.hydrate_from_cloud)
        return JSONResponse({**is_cloud_sync_configured(), "pull": pull_res, "entity_count": ENTITY_MEMORY.count_entities()})
    return JSONResponse({**is_cloud_sync_configured(), "entity_count": ENTITY_MEMORY.count_entities()})


@app.get("/api/keys")
async def get_keys_status() -> JSONResponse:
    reload_env()
    return JSONResponse({k: bool(os.environ.get(k)) for k in KEY_NAMES})


@app.get("/api/voice/presets")
async def voice_presets() -> JSONResponse:
    return JSONResponse(VOICE_PRESETS)


@app.post("/api/voice/preview")
async def voice_preview(payload: VoicePreviewPayload) -> JSONResponse:
    try:
        return JSONResponse(
            runtime.mouth.preview_voice(
                preset_id=payload.preset_id,
                text=payload.text or None,
                speed=payload.speed,
                pause_scale=payload.pause_scale,
            )
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/csv")
async def analyze_csv_endpoint(payload: CsvAnalyzePayload) -> JSONResponse:
    from sprite_ml_tools import inspect_csv, quick_baseline_model

    try:
        info = inspect_csv(payload.file_path)
        if payload.target_col.strip():
            info["baseline_model"] = quick_baseline_model(payload.file_path, payload.target_col.strip())
        return JSONResponse(info)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.post("/api/stop")
async def emergency_stop() -> JSONResponse:
    runtime.stop_flag = True
    runtime.hands_free = False
    runtime.mouth.stop_speaking()
    runtime.set_orb("ALERT", "Emergency stop triggered")
    runtime.push_reasoning("Stopped active execution.", "emergency_stop", "Stopped.")
    return JSONResponse({"stopped": True})


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    runtime.clients.add(ws)
    await ws.send_text(json.dumps(runtime.status_snapshot()))
    try:
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "chat":
                threading.Thread(target=runtime.process_message, args=(str(msg.get("text", "")),), daemon=True).start()
            elif kind == "ptt":
                threading.Thread(target=runtime.push_to_talk_once, daemon=True).start()
            elif kind == "wake":
                runtime.toggle_hands_free(bool(msg.get("enabled", False)))
            elif kind == "auto_act":
                runtime.auto_act = bool(msg.get("enabled", True))
                await ws.send_text(json.dumps(runtime.status_snapshot()))
            elif kind == "speak_toggle":
                runtime.speak_enabled = bool(msg.get("enabled", True))
                await ws.send_text(json.dumps(runtime.status_snapshot()))
            elif kind == "voice_lang":
                val = str(msg.get("lang", "auto"))
                runtime.voice_lang = val
                if val == "auto":
                    runtime.mouth.set_language("en")
                    runtime.ears.language = "auto"
                    runtime.brain.set_language("en")
                else:
                    code = normalize_lang_code(val)
                    runtime.mouth.set_language(code)
                    runtime.ears.set_language(code)
                    runtime.brain.set_language(code)
                await ws.send_text(json.dumps(runtime.status_snapshot()))
            elif kind == "capture_only":
                threading.Thread(target=runtime.snap_preview, daemon=True).start()
            elif kind == "refresh_status":
                await ws.send_text(json.dumps(runtime.status_snapshot()))
    except WebSocketDisconnect:
        runtime.clients.discard(ws)


def _find_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge.exe"),
        shutil.which("chrome.exe"),
    ]
    for cand in candidates:
        if cand and Path(cand).exists():
            return str(cand)
    return None


def _is_server_live() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.15):
            return True
    except OSError:
        return False


def launch_desktop_hud(server_only: bool = False, no_overlay: bool = False) -> None:
    if server_only:
        uvicorn.run(app, host=HOST, port=PORT, log_level="warning", log_config=None)
        return

    spawn_overlay = (not no_overlay) and os.environ.get("SPRITE_NO_OVERLAY", "0") != "1"

    if _is_server_live():
        browser = _find_app_browser()
        if browser:
            subprocess.Popen([browser, f"--app={UI_URL}"], shell=False)
        else:
            webbrowser.open(UI_URL)
        if spawn_overlay:
            launch_overlay_background()
        return

    def _open_window_when_ready() -> None:
        for _ in range(50):
            if _is_server_live():
                break
            time.sleep(0.15)
        browser = _find_app_browser()
        if browser:
            subprocess.Popen([browser, f"--app={UI_URL}"], shell=False)
        else:
            webbrowser.open(UI_URL)
        if spawn_overlay:
            launch_overlay_background()

    threading.Thread(target=_open_window_when_ready, daemon=True).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning", log_config=None)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sprite Holographic HUD")
    parser.add_argument("--server-only", action="store_true", help="Serve FastAPI HUD without opening browser window")
    parser.add_argument("--no-overlay", action="store_true", help="Do not spawn floating sprite_overlay.py widget")
    args = parser.parse_args()
    launch_desktop_hud(server_only=args.server_only, no_overlay=args.no_overlay)


if __name__ == "__main__":
    main()
