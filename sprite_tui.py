"""High-Efficiency Animated Cyber-Terminal UI (15-20 FPS Rich Live HUD) for Project Sprite."""

from __future__ import annotations

from collections import deque
import ctypes
from datetime import datetime
import math
import os
import threading
import time
from typing import Any

from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from sprite_network import get_network_status
from sprite_pro_tools import get_system_vitals, optimize_memory_and_gpu
from sprite_safety import SAFETY_GATE, format_last_action_report
from sprite_voice import check_or_setup_whisper_cpp, is_tts_speaking


THERMAL_ORANGE = "#ff5500"
AMBER_GOLD = "#ff9933"
OBSIDIAN_BG = "#0a0b0e"
WAVE_BARS = "▁▂▃▄▅▆▇█"


def is_terminal_window_active(check_focus: bool = True) -> bool:
    """Pause heavy animation redraws cleanly if Windows Terminal is minimized or unfocused."""
    try:
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return True
        if u32.IsIconic(hwnd):
            return False
        if not check_focus:
            return True
        fg = u32.GetForegroundWindow()
        if not fg:
            return True
        if fg == hwnd:
            return True
        # Also allow when Windows Terminal host owns foreground focus
        buf = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(fg, buf, 256)
        title = (buf.value or "").lower()
        return ("sprite" in title) or ("windows terminal" in title) or ("powershell" in title)
    except Exception:
        return True


def _build_waveform(state: str, tick: int, amplitude: float, width: int = 28) -> str:
    st = (state or "IDLE").upper()
    out: list[str] = []
    for i in range(width):
        if st == "SPEAKING":
            val = 0.25 + 0.72 * abs(math.sin((tick * 0.45) + i * 0.48)) * max(0.35, min(1.0, amplitude or 0.75))
        elif st == "LISTENING":
            val = 0.18 + 0.75 * abs(math.cos((tick * 0.38) - i * 0.42)) * max(0.28, min(1.0, amplitude or 0.6))
        elif st == "THINKING":
            sweep = (tick * 2) % width
            dist = min(abs(i - sweep), width - abs(i - sweep))
            val = max(0.12, 1.0 - (dist * 0.22))
        elif st == "ALERT":
            val = 0.85 if (tick // 4) % 2 == 0 else 0.25
        else:
            val = 0.12 + 0.18 * (0.5 + 0.5 * math.sin((tick * 0.16) + i * 0.35))
        idx = min(len(WAVE_BARS) - 1, max(0, int(round(val * (len(WAVE_BARS) - 1)))))
        out.append(WAVE_BARS[idx])
    return "".join(out)


def render_status_banner(state: str, tick: int, amplitude: float = 0.3, pending: dict[str, Any] | None = None) -> Text:
    """Render clean text-first live state & reactive waveform indicator (no Cyber-Cat ASCII box)."""
    st = "ALERT" if pending is not None else (state or "IDLE").upper()
    wave = _build_waveform(st, tick, amplitude, width=32)
    t = Text()
    t.append(" State: ", style="bold white")
    t.append(f"[{st}] ", style="bold red" if st == "ALERT" else f"bold {THERMAL_ORANGE}")
    t.append(f" {wave}", style=f"bold {THERMAL_ORANGE}" if st != "ALERT" else "bold red")
    if pending is not None:
        secs = pending.get("seconds_left", 0)
        desc = str(pending.get("description") or "")[:64]
        t.append("\n [ CONFIRM / CANCEL ] ", style="bold black on #ff5500")
        t.append(f" {secs}s | {desc}", style="bold yellow")
    return t


class SpriteCyberTUI:
    """15-20 FPS Animated Cyber-Terminal Dashboard driving two-way voice + keyboard CLI."""

    def __init__(self, target_fps: float = 16.0, enable_tts: bool = True) -> None:
        self.target_fps = max(15.0, min(20.0, float(target_fps)))
        self.enable_tts = bool(enable_tts)
        self.console = Console()
        self.state = "IDLE"
        self.status_detail = "Initializing Sprite terminal core..."
        self.amplitude = 0.25
        self.tick = 0
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self.logs: deque[tuple[str, str, str]] = deque(maxlen=14)
        self._cached_vitals: dict[str, Any] = {}
        self._last_vitals_at = 0.0
        self._stt_info = check_or_setup_whisper_cpp()
        self.add_log("SYSTEM", "Sprite Cyber-Terminal initialized (RTX 3050 GPU 0 lock).")

    def set_state(self, state: str, detail: str = "") -> None:
        with self._lock:
            self.state = (state or "IDLE").upper()
            if detail:
                self.status_detail = detail

    def set_amplitude(self, amp: float) -> None:
        with self._lock:
            self.amplitude = max(0.0, min(1.0, float(amp)))

    def add_log(self, speaker: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        clean = " ".join((message or "").splitlines()).strip()
        if not clean:
            return
        with self._lock:
            self.logs.append((ts, speaker.upper(), clean[:140]))

    def _get_vitals_cached(self) -> dict[str, Any]:
        now = time.monotonic()
        if not self._cached_vitals or (now - self._last_vitals_at) >= 2.0:
            try:
                self._cached_vitals = get_system_vitals()
                if float(self._cached_vitals.get("ram_percent", 0.0) or 0.0) > 80.0:
                    optimize_memory_and_gpu(force=False, threshold_pct=80.0, unload_models=True)
            except Exception:
                self._cached_vitals = {}
            self._last_vitals_at = now
        return self._cached_vitals

    def render_dashboard(self) -> Layout:
        with self._lock:
            st = "SPEAKING" if is_tts_speaking() else self.state
            detail = self.status_detail
            amp = self.amplitude
            tick = self.tick
            logs_snap = list(self.logs)
            self.tick += 1

        pend = SAFETY_GATE.pending()
        vit = self._get_vitals_cached()

        layout = Layout()
        layout.split_column(
            Layout(name="header", size=3),
            Layout(name="metrics", size=11),
            Layout(name="log_panel", ratio=1),
            Layout(name="footer", size=3),
        )

        net = get_network_status()
        net_badge = str(net.get("badge", "HYBRID ONLINE"))
        net_style = "bold green" if net_badge == "HYBRID ONLINE" else ("bold yellow" if net_badge == "OFFLINE FALLBACK" else "bold magenta")

        # Top status bar (clean text-first, zero cyber-cat ASCII art)
        hdr = Text.assemble(
            (" SPRITE // TEXT TERMINAL HUD ", f"bold black on {THERMAL_ORANGE}"),
            (f"  [{net_badge}]  ", net_style),
            (f"  STT: {self._stt_info.get('backend', 'local')}  ", "cyan"),
            (f"  TTS: {'ON' if self.enable_tts else 'OFF'} ", "green" if self.enable_tts else "dim"),
        )
        layout["header"].update(Panel(hdr, border_style=THERMAL_ORANGE))

        metrics_tbl = Table.grid(padding=(0, 1))
        metrics_tbl.add_column(style=f"bold {AMBER_GOLD}", width=16)
        metrics_tbl.add_column(style="white")
        vram_used = vit.get("vram_used_mb")
        vram_tot = vit.get("vram_total_mb")
        gpu_vram = f"{int(vram_used)}/{int(vram_tot)} MiB" if vram_used is not None and vram_tot else "0/6144 MiB"
        g_temp = vit.get("gpu_temp_c")
        g_pct = vit.get("gpu_percent")
        gpu_temp = f"{int(g_temp) if g_temp is not None else '?'}C | {int(g_pct) if g_pct is not None else 0}%"
        ram_txt = f"{vit.get('ram_percent', '?')}% ({vit.get('ram_used_gb', '?')}/{vit.get('ram_total_gb', 16)} GB)"
        msg_stat = format_last_action_report()[:85]
        metrics_tbl.add_row("Activity", render_status_banner(st, tick=tick, amplitude=amp, pending=pend))
        metrics_tbl.add_row("GPU 0 RTX 3050", f"{gpu_vram} ({gpu_temp})")
        metrics_tbl.add_row("RAM / CPU", f"{ram_txt} | CPU {vit.get('cpu_percent', '?')}%")
        metrics_tbl.add_row("Network Mode", f"{net_badge}")
        metrics_tbl.add_row("Voice Pipeline", f"{self._stt_info.get('backend')} | EchoGuard=ON")
        metrics_tbl.add_row("Status", detail[:72])
        metrics_tbl.add_row("Last Msg Action", msg_stat)
        if pend is not None:
            metrics_tbl.add_row("[bold red]Pending Hold[/]", f"[bold yellow]{pend.get('description')} ({pend.get('seconds_left')}s)[/]")

        layout["metrics"].update(
            Panel(metrics_tbl, title=f"[bold {THERMAL_ORANGE}]SYSTEM TELEMETRY ({int(self.target_fps)} FPS CAP)[/]", border_style="bold red" if pend is not None else THERMAL_ORANGE)
        )

        log_text = Text()
        for ts, spk, msg in logs_snap[-8:]:
            spk_style = "bold cyan" if spk == "YOU" else (f"bold {THERMAL_ORANGE}" if spk == "SPRITE" else "dim yellow")
            log_text.append(f"[{ts}] ", style="dim")
            log_text.append(f"{spk}: ", style=spk_style)
            log_text.append(f"{msg}\n", style="white")
        layout["log_panel"].update(
            Panel(log_text, title=f"[bold {THERMAL_ORANGE}]TRANSCRIPT & ACTION LOG[/]", border_style=THERMAL_ORANGE)
        )

        # Footer
        ftr = Text(
            " Hands-free voice active | Type command + Enter or say 'exit sprite' / 'stop listening' / Ctrl+C | Hotkey Barge-in: Ctrl+Alt+J",
            style="dim white",
        )
        layout["footer"].update(Panel(ftr, border_style="dim"))
        return layout


def run_cyber_tui(
    voice_model: str = "base",
    enable_tts: bool | None = None,
    max_frames: int = 0,
    dry_run: bool = False,
) -> tuple[int, str]:
    """Run Sprite's 15-20 FPS Animated Cyber-Terminal UI cleanly inside Windows Terminal."""
    tts_on = bool(enable_tts if enable_tts is not None else (os.environ.get("SPRITE_ENABLE_TTS", "1") == "1"))
    tui = SpriteCyberTUI(target_fps=16.0, enable_tts=tts_on)
    stop_evt = tui._stop_event

    voice_thread: threading.Thread | None = None
    kbd_thread: threading.Thread | None = None

    if not dry_run and max_frames == 0:
        from sprite_listen import run_hands_free_listener

        def _voice_worker() -> None:
            try:
                run_hands_free_listener(
                    voice_model=voice_model,
                    enable_tts=tts_on,
                    on_state=tui.set_state,
                    on_log=tui.add_log,
                    on_amp=tui.set_amplitude,
                    stop_event=stop_evt,
                )
            finally:
                stop_evt.set()

        voice_thread = threading.Thread(target=_voice_worker, daemon=True, name="SpriteTUIVoice")
        voice_thread.start()

        def _kbd_worker() -> None:
            try:
                import msvcrt

                from sprite_cli import run_cli
                from sprite_voice_router import parse_voice_to_cli_argv

                buf = ""
                while not stop_evt.is_set():
                    if msvcrt.kbhit():
                        ch = msvcrt.getwch()
                        if ch in ("\x03",):  # Ctrl+C
                            stop_evt.set()
                            break
                        if ch in ("\r", "\n"):
                            line = buf.strip()
                            buf = ""
                            if line:
                                tui.add_log("YOU", line)
                                argv = parse_voice_to_cli_argv(line)
                                if argv and argv[0] == "exit":
                                    stop_evt.set()
                                    break
                                if argv:
                                    tui.set_state("THINKING", f"Running {' '.join(argv[:2])}...")
                                    _rc, out = run_cli(argv, dry_run=False, emit=False)
                                    tui.add_log("SPRITE", out)
                                    tui.set_state("IDLE", "Ready")
                        elif ch == "\b":
                            buf = buf[:-1]
                        else:
                            buf += ch
                            tui.set_state("LISTENING", f"Typing: {buf[-36:]}")
                    else:
                        time.sleep(0.05)
            except Exception:
                pass

        kbd_thread = threading.Thread(target=_kbd_worker, daemon=True, name="SpriteTUIKbd")
        kbd_thread.start()

    frame_sleep = 1.0 / tui.target_fps
    rendered = 0
    try:
        with Live(tui.render_dashboard(), console=tui.console, refresh_per_second=int(tui.target_fps), screen=(max_frames == 0)) as live:
            while not stop_evt.is_set():
                if max_frames > 0:
                    live.update(tui.render_dashboard())
                    rendered += 1
                    if rendered >= max_frames:
                        break
                    time.sleep(0.02)
                else:
                    if is_terminal_window_active():
                        live.update(tui.render_dashboard())
                        time.sleep(frame_sleep)
                    else:
                        time.sleep(0.35)
    except KeyboardInterrupt:
        pass
    finally:
        stop_evt.set()
        if voice_thread is not None and voice_thread.is_alive():
            voice_thread.join(timeout=1.5)
        if kbd_thread is not None and kbd_thread.is_alive():
            kbd_thread.join(timeout=0.5)
    return 0, f"Sprite Cyber-Terminal closed cleanly (frames={rendered or tui.tick})."
