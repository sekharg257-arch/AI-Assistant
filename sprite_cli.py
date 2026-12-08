"""Project Sprite Deterministic CLI-First Operating Shell (Headless Terminal, GPU 0 RTX 3050)."""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

# Rigid GPU 0 & VRAM envelope enforcement before model/worker imports
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "0")
os.environ.setdefault("OLLAMA_MAX_LOADED_MODELS", "1")
os.environ.setdefault("OLLAMA_NUM_PARALLEL", "1")
os.environ.setdefault("OLLAMA_FLASH_ATTENTION", "1")
os.environ.setdefault("OLLAMA_KEEP_ALIVE", "3m")
os.environ.setdefault("SPRITE_ENABLE_TTS", "0")

import psutil

from sprite_alexa_skills import (
    MUSIC_CHOICE_PROMPT,
    get_live_weather,
    get_news_headlines,
    manage_list_command,
    play_youtube_direct,
    quick_fact_lookup,
    read_aloud_source,
    run_routine,
)
from sprite_brain import SpriteBrain
from sprite_contacts import CONTACTS
from sprite_google_bridge import send_gmail_message
from sprite_messenger import compose_and_send_message
from sprite_navigator import SpriteNavigator
from sprite_presence import (
    BackgroundPresenceWorker,
    add_meeting_note,
    detect_active_video_call,
    start_meeting_session,
    summarize_and_close_meeting,
    sync_presence_state,
)
from sprite_pro_tools import (
    PomodoroTimerManager,
    execute_quick_media_action,
    get_system_vitals,
    optimize_memory_and_gpu,
)
from sprite_rag import SpriteLocalRAG
from sprite_research import find_lightweight_simulations, generate_project_quiz
from sprite_safety import SAFETY_GATE, format_last_action_report, resolve_confirmation


BASE_DIR = Path(__file__).resolve().parent

_TIMERS = PomodoroTimerManager()
_NAV = SpriteNavigator()
_RAG = SpriteLocalRAG()
_BRAIN: SpriteBrain | None = None

_LINUX_BINS = {
    "ls",
    "grep",
    "cat",
    "df",
    "top",
    "ps",
    "chmod",
    "find",
    "tail",
    "head",
    "wc",
    "pwd",
    "uname",
    "du",
    "awk",
    "sed",
}

CHEAT_SHEET = """Sprite Terminal Cheat Sheet (Hands-Free Voice & CLI)
  Messaging:   sprite msg send --to "<name>" --text "<msg>" [--confirm] | sprite msg status
  Voice Map:   "confirm send a message to Manju saying hi" | "did you send the message or not?"
  Media:       sprite play "<song/vibe>" | sprite yt "<query>" | "play music" (asks vibe)
  System:      sprite sys stats | open <app> | kill <proc> | lock | sleep | volume <0-100|mute> | brightness <0-100>
  Linux/Shell: sprite sh "<cmd>" (WSL / PowerShell auto-passthrough: ls, grep, cat, df, ps, tail, git)
  Files/Space: sprite file find "<pattern>" | sprite file read "<path>" | sprite workspace <code|study|clean>
  Daily Suite: sprite weather [Madurai] | sprite news | sprite timer set <min> [label] | timer status
               sprite list add "<item>" | list show | sprite routine <morning|study|night>
  Engineering: sprite rag query "<q>" | sprite quiz [--project "<name>"] | sprite sim find "<topic>"
  ECE/Robotics: sprite ece serial | note "<txt>" | datasheet "<pdf>" | git-summary | build | flash
  Undo/Memory: sprite undo | sprite memory save|search|review | sprite benchmark
  Hybrid Net:  sprite network status | offline | online | flush
  LLM / TUI:   sprite ask "<prompt>" | sprite tui | sprite listen | sprite shell"""


def _get_brain() -> SpriteBrain:
    global _BRAIN
    if _BRAIN is None:
        _BRAIN = SpriteBrain(prefer="local")
    return _BRAIN


def _out(msg: str) -> None:
    print(f"[Sprite] {msg}", flush=True)


def _wsl_fallback_command(cmd: str) -> tuple[int, str, str] | None:
    """Fast native Windows/Python fallback for common Linux utilities if no WSL distro is booted."""
    stripped = (cmd or "").strip()
    parts = stripped.split()
    if not parts:
        return 0, "", ""
    op = parts[0].lower()

    if op == "pwd":
        return 0, str(Path.cwd()), ""
    if op == "uname":
        return 0, f"Windows-11 / Sprite-CLI ({sys.platform})", ""
    if op == "ls":
        target = next((p for p in reversed(parts[1:]) if not p.startswith("-")), ".")
        p = Path(target)
        if not p.exists():
            return 1, "", f"ls: cannot access '{target}': No such file or directory"
        entries = sorted(p.iterdir(), key=lambda x: x.name.lower()) if p.is_dir() else [p]
        long_fmt = any(arg.startswith("-") and "l" in arg for arg in parts[1:])
        if long_fmt:
            lines = [f"{'d' if e.is_dir() else '-'}  {e.stat().st_size:>9}  {e.name}" for e in entries[:80]]
        else:
            lines = [e.name + ("/" if e.is_dir() else "") for e in entries[:80]]
        return 0, "\n".join(lines), ""
    if op == "df":
        lines = ["Filesystem        Size_GB   Free_GB   Used_%  Mount"]
        for part in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(part.mountpoint)
                lines.append(
                    f"{part.device:<16} {u.total / (1024**3):>7.1f}   {u.free / (1024**3):>7.1f}   {u.percent:>5.1f}%  {part.mountpoint}"
                )
            except Exception:
                continue
        return 0, "\n".join(lines), ""
    if op == "ps" or op == "top":
        procs = []
        for pr in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                rss = (pr.info["memory_info"].rss if pr.info.get("memory_info") else 0) / (1024 * 1024)
                procs.append((rss, pr.info["pid"], pr.info["name"]))
            except Exception:
                continue
        procs.sort(reverse=True)
        lines = ["  PID    RAM_MB  NAME"] + [f"{pid:>6}  {rss:>7.1f}  {name}" for rss, pid, name in procs[:20]]
        return 0, "\n".join(lines), ""
    if op == "cat" and len(parts) >= 2:
        fp = Path(parts[-1])
        if not fp.exists():
            return 1, "", f"cat: {fp}: No such file"
        return 0, fp.read_text(encoding="utf-8", errors="ignore")[:8000], ""
    if op == "tail" and len(parts) >= 2:
        fp = Path(parts[-1])
        if not fp.exists():
            return 1, "", f"tail: {fp}: No such file"
        n = 15
        for i, a in enumerate(parts):
            if a == "-n" and i + 1 < len(parts) and parts[i + 1].isdigit():
                n = int(parts[i + 1])
        lines = fp.read_text(encoding="utf-8", errors="ignore").splitlines()
        return 0, "\n".join(lines[-n:]), ""
    if op == "grep" and len(parts) >= 3:
        pat = parts[-2].strip("'\"")
        fp = Path(parts[-1])
        if not fp.exists():
            return 1, "", f"grep: {fp}: No such file"
        rx = re.compile(pat, re.IGNORECASE)
        hits = [f"{idx + 1}: {ln}" for idx, ln in enumerate(fp.read_text(encoding="utf-8", errors="ignore").splitlines()) if rx.search(ln)]
        return (0 if hits else 1), "\n".join(hits[:40]), ""
    return None


def run_shell_command(cmd: str, timeout: float = 15.0) -> dict[str, Any]:
    """Run Linux utilities via wsl.exe (with native fallback) or PowerShell commands cleanly."""
    clean = (cmd or "").strip()
    if not clean:
        return {"ok": False, "backend": "none", "returncode": 1, "stdout": "", "stderr": "Empty command."}

    first = clean.split()[0].lower()
    if first in _LINUX_BINS and first != "git":
        wsl_exe = shutil.which("wsl.exe") or shutil.which("wsl")
        if wsl_exe:
            try:
                proc = subprocess.run(
                    [wsl_exe, "-e", "bash", "-lc", clean],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
                combined_err = (proc.stderr or "") + (proc.stdout or "")
                if proc.returncode == 0 and "WSL_E_" not in combined_err and "no installed distributions" not in combined_err.lower():
                    return {
                        "ok": True,
                        "backend": "wsl",
                        "returncode": 0,
                        "stdout": (proc.stdout or "").strip(),
                        "stderr": (proc.stderr or "").strip(),
                    }
            except Exception:
                pass
        fb = _wsl_fallback_command(clean)
        if fb is not None:
            rc, so, se = fb
            return {"ok": rc == 0, "backend": "native_posix", "returncode": rc, "stdout": so, "stderr": se}

    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", clean],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(Path.cwd()),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        return {
            "ok": proc.returncode == 0,
            "backend": "powershell",
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
        }
    except Exception as exc:
        return {"ok": False, "backend": "powershell", "returncode": 1, "stdout": "", "stderr": str(exc)}


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sprite", description="Sprite Headless Terminal AI Operating Shell")
    p.add_argument("--dry-run", action="store_true", help="Do not launch browsers/apps or modify OS power state")
    sub = p.add_subparsers(dest="cmd")

    # msg
    p_msg = sub.add_parser("msg", help="Send WhatsApp/Gmail messages or query delivery status")
    sub_msg = p_msg.add_subparsers(dest="msg_cmd")
    p_msend = sub_msg.add_parser("send", help="Compose/send message (--confirm sends immediately)")
    p_msend.add_argument("--to", required=True)
    p_msend.add_argument("--text", required=True)
    p_msend.add_argument("--channel", default="auto", choices=["auto", "whatsapp", "gmail"])
    p_msend.add_argument("--subject", default="")
    p_msend.add_argument("--confirm", action="store_true")
    sub_msg.add_parser("confirm", help="Confirm pending action/message")
    sub_msg.add_parser("cancel", help="Cancel pending action/message")
    sub_msg.add_parser("status", help="Show exact delivery status of latest message/action")

    # play / yt
    p_play = sub.add_parser("play", help="Play song or vibe on YouTube (empty asks 1-line genre choice)")
    p_play.add_argument("query", nargs="*")
    p_yt = sub.add_parser("yt", help="Search & play query directly on YouTube")
    p_yt.add_argument("query", nargs="*")

    # weather / news / timer / list / routine
    p_wx = sub.add_parser("weather", help="Live weather briefing (default Madurai)")
    p_wx.add_argument("city", nargs="*")
    p_news = sub.add_parser("news", help="Top RSS news headlines")
    p_news.add_argument("topic", nargs="*")

    p_tim = sub.add_parser("timer", help="Named multi-timers")
    sub_tim = p_tim.add_subparsers(dest="timer_cmd")
    p_tset = sub_tim.add_parser("set")
    p_tset.add_argument("duration")
    p_tset.add_argument("label", nargs="*")
    sub_tim.add_parser("status")
    p_tcan = sub_tim.add_parser("cancel")
    p_tcan.add_argument("name", nargs="*")
    p_tcan.add_argument("--all", action="store_true")

    p_lst = sub.add_parser("list", help="Persistent shopping/to-do list (vault/lists.md)")
    sub_lst = p_lst.add_subparsers(dest="list_cmd")
    p_ladd = sub_lst.add_parser("add")
    p_ladd.add_argument("item", nargs="+")
    sub_lst.add_parser("show")
    p_lrem = sub_lst.add_parser("remove")
    p_lrem.add_argument("item", nargs="+")
    sub_lst.add_parser("clear")

    p_rt = sub.add_parser("routine", help="Run morning | study | night routine")
    p_rt.add_argument("name", choices=["morning", "study", "night"])

    # sim / rag / quiz
    p_sim = sub.add_parser("sim", help="Lightweight browser/cloud simulator finder")
    sub_sim = p_sim.add_subparsers(dest="sim_cmd")
    p_sfind = sub_sim.add_parser("find")
    p_sfind.add_argument("topic", nargs="+")

    p_rag = sub.add_parser("rag", help="Project-only local RAG (excludes ECE textbooks)")
    sub_rag = p_rag.add_subparsers(dest="rag_cmd")
    p_rq = sub_rag.add_parser("query")
    p_rq.add_argument("question", nargs="+")

    p_qz = sub.add_parser("quiz", help="Generate project-based technical quiz questions")
    p_qz.add_argument("--project", default="")

    # sys / sh / file / workspace / presence
    p_sys = sub.add_parser("sys", help="System hardware, apps, process & power control")
    sub_sys = p_sys.add_subparsers(dest="sys_cmd")
    sub_sys.add_parser("stats")
    p_so = sub_sys.add_parser("open")
    p_so.add_argument("app", nargs="+")
    p_sk = sub_sys.add_parser("kill")
    p_sk.add_argument("proc", nargs="+")
    sub_sys.add_parser("lock")
    sub_sys.add_parser("sleep")
    p_sv = sub_sys.add_parser("volume")
    p_sv.add_argument("level")
    p_sb = sub_sys.add_parser("brightness")
    p_sb.add_argument("level", type=int)

    p_sh = sub.add_parser("sh", help="Execute Linux (WSL) or PowerShell command directly")
    p_sh.add_argument("shell_cmd", nargs="+")

    p_file = sub.add_parser("file", help="Find or read workspace files")
    sub_file = p_file.add_subparsers(dest="file_cmd")
    p_ff = sub_file.add_parser("find")
    p_ff.add_argument("pattern")
    p_fr = sub_file.add_parser("read")
    p_fr.add_argument("path")

    p_ws = sub.add_parser("workspace", help="Switch workspace profile: code | study | clean")
    p_ws.add_argument("mode", choices=["code", "study", "clean"])

    p_pr = sub.add_parser("presence", help="Device presence sync & meeting automation")
    p_pr.add_argument("action", nargs="?", default="sync", choices=["sync", "call", "meeting-start", "meeting-end", "note"])
    p_pr.add_argument("note_text", nargs="*")

    p_ask = sub.add_parser("ask", help="Explicit local Hermes 3 LLM query (GPU 0)")
    p_ask.add_argument("prompt", nargs="+")

    p_lis = sub.add_parser("listen", help="Start hands-free continuous two-way voice terminal")
    p_lis.add_argument("--voice-model", default="base", choices=["small.en", "base"])
    p_lis.add_argument("--once", action="store_true")
    p_lis.add_argument("--no-speak", action="store_true")

    p_tui = sub.add_parser("tui", help="Launch 15-20 FPS Animated Cyber-Terminal UI")
    p_tui.add_argument("--voice-model", default="base", choices=["small.en", "base"])
    p_tui.add_argument("--smoke-frames", type=int, default=0)
    p_tui.add_argument("--no-speak", action="store_true")

    sub.add_parser("undo", help="Undo last file move, rename, or Recycle Bin delete")

    p_ece = sub.add_parser("ece", help="ECE/Robotics tools: serial | note | datasheet | git-summary | build | flash | ros2-status | safety-stop")
    p_ece.add_argument("action", choices=["serial", "note", "datasheet", "git-summary", "build", "flash", "ros2-status", "safety-stop"])
    p_ece.add_argument("--confirm", action="store_true")
    p_ece.add_argument("arg", nargs="*")

    p_mem = sub.add_parser("memory", help="Hybrid sqlite-vec memory: save | search | review")
    p_mem.add_argument("action", choices=["save", "search", "review"])
    p_mem.add_argument("text", nargs="*")

    p_net = sub.add_parser("network", help="Hybrid network/privacy mode: status | offline | online | flush")
    p_net.add_argument("action", nargs="?", default="status", choices=["status", "offline", "online", "flush"])

    sub.add_parser("benchmark", help="Run 100-phrase multilingual routing benchmark")
    sub.add_parser("shell", help="Interactive text CLI shell")
    sub.add_parser("cheatsheet", help="Print voice & CLI command cheat sheet")
    sub.add_parser("exit", help="Exit Sprite cleanly")
    return p


def _handle_namespace(ns: argparse.Namespace, dry_run: bool = False) -> tuple[int, str]:
    cmd = ns.cmd
    if cmd is None:
        return 0, CHEAT_SHEET
    if cmd == "cheatsheet":
        return 0, CHEAT_SHEET
    if cmd == "exit":
        return 0, "__EXIT__"

    if cmd == "msg":
        sc = ns.msg_cmd
        if sc == "status":
            return 0, format_last_action_report()
        if sc == "confirm":
            ok, msg = resolve_confirmation("confirm")
            return (0 if ok else 1), msg
        if sc == "cancel":
            _ok, msg = resolve_confirmation("cancel")
            return 0, msg
        if sc == "send":
            if ns.channel == "gmail" and ns.subject:
                resolved_c = CONTACTS.resolve_contact(ns.to) if "@" not in ns.to else None
                to_addr = str(resolved_c.get("email") or ns.to) if resolved_c else ns.to
                res = send_gmail_message(to=to_addr, subject=ns.subject, body=ns.text, confirmed=bool(ns.confirm), dry_run=dry_run)
                return 0, str(res.get("message") or "")
            comp = compose_and_send_message(
                recipient=ns.to,
                topic=ns.text,
                channel=ns.channel,
                subject=ns.subject,
                confirmed=bool(ns.confirm),
                contact_book=CONTACTS,
                dry_run=dry_run,
                use_llm=False,
            )
            msg = str(comp.get("message") or "")
            if comp.get("pending_confirmation"):
                msg += f" | Or run: sprite msg send --to \"{ns.to}\" --text \"{ns.text}\" --confirm"
            return 0, msg
        return 1, "Usage: sprite msg [send|confirm|cancel|status]"

    if cmd in ("play", "yt"):
        q = " ".join(ns.query or []).strip()
        if not q:
            return 0, MUSIC_CHOICE_PROMPT
        res = play_youtube_direct(q, dry_run=dry_run)
        return 0, str(res["summary"])

    if cmd == "weather":
        city = " ".join(ns.city or []).strip() or "Madurai"
        res = get_live_weather(city=city, dry_run=dry_run)
        return 0, str(res["summary"])

    if cmd == "news":
        topic = " ".join(ns.topic or []).strip()
        res = get_news_headlines(topic=topic, limit=4, dry_run=dry_run)
        return 0, str(res["summary"])

    if cmd == "timer":
        tc = ns.timer_cmd
        if tc == "status":
            return 0, _TIMERS.summarize_timers()
        if tc == "cancel":
            if getattr(ns, "all", False):
                c = _TIMERS.cancel_all()
                return 0, f"Cancelled all {len(c)} active timer(s)." if c else "No active timers running."
            nm = " ".join(getattr(ns, "name", []) or []).strip()
            stopped = _TIMERS.cancel_by_label(nm) if nm else _TIMERS.cancel_active()
            return 0, (f"Cancelled {stopped['label']}." if stopped else "No matching active timer running.")
        if tc == "set":
            dur_raw = str(ns.duration).strip()
            if dur_raw.isdigit():
                dur_raw = f"{dur_raw}m"
            lbl = " ".join(ns.label or []).strip() or "Focus timer"
            item = _TIMERS.start_timer(dur_raw, label=lbl, kind="pomodoro")
            return 0, f"Set {item['label']} ({item['formatted']} remaining)."
        return 1, "Usage: sprite timer [set <min> [label] | status | cancel]"

    if cmd == "list":
        lc = ns.list_cmd
        if lc == "show" or lc is None:
            r = manage_list_command("show my list", sync_cloud=not dry_run)
            return 0, str((r or {}).get("summary", "List is empty."))
        if lc == "add":
            r = manage_list_command(f"add {' '.join(ns.item)} to my list", sync_cloud=not dry_run)
            return 0, str((r or {}).get("summary", "Updated list."))
        if lc == "remove":
            r = manage_list_command(f"remove {' '.join(ns.item)} from my list", sync_cloud=not dry_run)
            return 0, str((r or {}).get("summary", "Updated list."))
        if lc == "clear":
            r = manage_list_command("clear my list", sync_cloud=not dry_run)
            return 0, str((r or {}).get("summary", "Cleared list."))

    if cmd == "routine":
        rname = {"morning": "good_morning", "study": "study_mode", "night": "good_night"}[ns.name]
        # Build lightweight timer stub object if study_mode
        class _StubRouter:
            timers = _TIMERS

            def set_operating_mode(self, _m: str) -> str:
                return _m

        res = run_routine(rname, router=_StubRouter(), auto_act=not dry_run)
        return 0, str(res["summary"])

    if cmd == "sim":
        if ns.sim_cmd == "find":
            res = find_lightweight_simulations(" ".join(ns.topic))
            return 0, str(res["summary"])
        return 1, "Usage: sprite sim find <topic>"

    if cmd == "rag":
        if ns.rag_cmd == "query":
            q = " ".join(ns.question)
            hits = _RAG.search(q, limit=4)
            if not hits:
                return 0, f"No project docs/repos matched '{q}' (ECE textbooks excluded)."
            lines = [f"{i + 1}. {h['filename']}: {h['snippet'][:140]}" for i, h in enumerate(hits)]
            return 0, "Project RAG matches:\n" + "\n".join(lines)
        return 1, "Usage: sprite rag query <question>"

    if cmd == "quiz":
        res = generate_project_quiz(topic=ns.project, num_questions=2, use_llm=False, rag=_RAG)
        return 0, str(res["summary"])

    if cmd == "sys":
        sc = ns.sys_cmd
        if sc == "stats" or sc is None:
            return 0, str(get_system_vitals()["summary"])
        if sc == "open":
            app = " ".join(ns.app)
            return 0, _NAV.open_app(app, dry_run=dry_run)
        if sc == "kill":
            target = " ".join(ns.proc).lower()
            if dry_run:
                return 0, f"[dry-run] Would terminate processes matching '{target}'."
            killed = 0
            for pr in psutil.process_iter(["pid", "name"]):
                try:
                    nm = str(pr.info.get("name") or "").lower()
                    if target in nm and pr.info["pid"] != os.getpid():
                        pr.terminate()
                        killed += 1
                except Exception:
                    continue
            return 0, f"Terminated {killed} process(es) matching '{target}'."
        if sc == "lock":
            return 0, "Dry-run: Lock PC." if dry_run else _NAV.power_action("lock")
        if sc == "sleep":
            return 0, "Dry-run: Sleep PC." if dry_run else _NAV.power_action("sleep")
        if sc == "volume":
            lvl = str(ns.level).lower()
            if lvl == "mute":
                return 0, execute_quick_media_action("volume_mute", dry_run=dry_run)
            if lvl == "up":
                return 0, execute_quick_media_action("volume_up", dry_run=dry_run)
            if lvl == "down":
                return 0, execute_quick_media_action("volume_down", dry_run=dry_run)
            if lvl.isdigit():
                val = max(0, min(100, int(lvl)))
                return 0, (f"[dry-run] Set volume to {val}%" if dry_run else f"Volume level command queued ({val}%).")
        if sc == "brightness":
            return 0, _NAV.set_brightness(ns.level, dry_run=dry_run)
        return 1, "Usage: sprite sys [stats|open|kill|lock|sleep|volume|brightness]"

    if cmd == "sh":
        res = run_shell_command(" ".join(ns.shell_cmd))
        output = res["stdout"] or res["stderr"] or "(no output)"
        return (0 if res["ok"] else 1), f"[{res['backend']}]\n{output}"

    if cmd == "file":
        fc = ns.file_cmd
        if fc == "find":
            hits = [str(p) for p in BASE_DIR.rglob(f"*{ns.pattern}*") if ".venv" not in p.parts][:15]
            return 0, "\n".join(hits) if hits else f"No workspace files matched '{ns.pattern}'."
        if fc == "read":
            res = read_aloud_source(f"read {ns.path}")
            if res:
                return 0, str(res["summary"])
            fp = Path(ns.path)
            if fp.exists() and fp.is_file():
                return 0, fp.read_text(encoding="utf-8", errors="ignore")[:2500]
            return 1, f"File not found: {ns.path}"

    if cmd == "workspace":
        opt = optimize_memory_and_gpu(force=(ns.mode == "clean"), unload_models=(ns.mode == "clean"))
        return 0, f"Workspace '{ns.mode}' active. {opt['summary']}"

    if cmd == "presence":
        act = ns.action
        if act == "call":
            c = detect_active_video_call()
            return 0, (f"In {c['platform']} call ({c['window_title']})" if c["in_call"] else "No active video call detected.")
        if act == "meeting-start":
            return 0, str(start_meeting_session(dry_run=dry_run)["summary"])
        if act == "note":
            return 0, str(add_meeting_note(" ".join(ns.note_text or []))["summary"])
        if act == "meeting-end":
            return 0, str(summarize_and_close_meeting(extra_notes=" ".join(ns.note_text or []))["summary"])
        return 0, str(sync_presence_state(background=not dry_run)["summary"])

    if cmd == "undo":
        from sprite_safety import undo_last_file_action

        res = undo_last_file_action(dry_run=dry_run)
        return (0 if res.get("ok") else 1), str(res.get("message") or "")

    if cmd == "ece":
        from sprite_ece_tools import (
            build_or_flash_firmware,
            index_component_datasheet,
            log_hardware_note,
            read_uart_sensor,
            ros2_safety_stop,
            ros2_topic_status,
            summarize_git_today,
        )

        act = ns.action
        arg_str = " ".join(ns.arg or []).strip()
        if act == "serial":
            return 0, str(read_uart_sensor(port=arg_str)["message"])
        if act == "note":
            return 0, str(log_hardware_note(arg_str or "Hardware test check")["message"])
        if act == "datasheet":
            return 0, str(index_component_datasheet(arg_str)["message"])
        if act == "git-summary":
            return 0, str(summarize_git_today()["message"])
        if act == "ros2-status":
            return 0, str(ros2_topic_status()["message"])
        if act == "safety-stop":
            return 0, str(ros2_safety_stop(confirmed=bool(getattr(ns, "confirm", False)), dry_run=dry_run)["message"])
        return 0, str(build_or_flash_firmware(project_dir=arg_str or ".", flash=(act == "flash"), dry_run=dry_run)["message"])

    if cmd == "memory":
        from sprite_vec import VEC_STORE

        act = ns.action
        arg_str = " ".join(ns.text or []).strip()
        if act == "save":
            return 0, f"Saved memory via sqlite-vec ({VEC_STORE.upsert_memory('', arg_str)['mem_key']}): {arg_str}"
        if act == "search":
            hits = VEC_STORE.search_memories(arg_str, limit=4)
            if not hits:
                return 0, "No matching notes found in vector memory."
            return 0, " | ".join(f"[{h['category']}] {h['content'][:90]}" for h in hits)
        recent = VEC_STORE.recent_memories(limit=6)
        if not recent:
            return 0, "Memory store is ready; save notes with 'remember that ...'."
        return 0, "Remembered: " + " | ".join(f"[{r['category']}] {r['content'][:80]}" for r in recent)

    if cmd == "benchmark":
        from sprite_benchmark import run_benchmark

        b = run_benchmark()
        return (0 if b.get("ok") else 1), str(b.get("summary") or "")

    if cmd == "network":
        from sprite_cloud_sync import flush_offline_queue, get_offline_queue_count
        from sprite_network import get_network_status, set_local_only_mode

        act = ns.action
        if act == "offline":
            return 0, str(set_local_only_mode(True)["message"])
        if act == "online":
            res = set_local_only_mode(False)
            if res.get("allow_cloud") and not dry_run:
                fl = flush_offline_queue()
                return 0, f"{res['message']} {fl['message']}"
            return 0, str(res["message"])
        if act == "flush":
            return 0, str(flush_offline_queue(dry_run=dry_run)["message"])
        st = get_network_status(force_refresh=True)
        qc = get_offline_queue_count()
        return 0, f"Network mode: {st['badge']} (online={st['online']}, local_only={st['local_only']}, queued_offline={qc})."

    if cmd == "ask":
        from sprite_brain import sanitize_spoken_reply

        q = " ".join(ns.prompt).strip()
        qf = quick_fact_lookup(q, allow_network=not dry_run)
        if qf is not None:
            return 0, str(qf["summary"])
        try:
            reply = sanitize_spoken_reply(_get_brain().think(q))
            return 0, reply
        except Exception as exc:
            return 0, f"Offline fallback (Hermes 3 unreachable): {exc}"

    if cmd == "tui":
        from sprite_tui import run_cyber_tui

        return run_cyber_tui(
            voice_model=ns.voice_model,
            enable_tts=not bool(getattr(ns, "no_speak", False)),
            max_frames=int(getattr(ns, "smoke_frames", 0) or 0),
            dry_run=dry_run or int(getattr(ns, "smoke_frames", 0) or 0) > 0,
        )

    if cmd == "listen":
        from sprite_listen import run_hands_free_listener

        return run_hands_free_listener(
            voice_model=ns.voice_model,
            once=bool(ns.once),
            enable_tts=not bool(getattr(ns, "no_speak", False)),
        )

    if cmd == "shell":
        return run_interactive_shell(dry_run=dry_run)

    return 1, "Unknown Sprite command."


def run_cli(argv: list[str] | None = None, dry_run: bool = False, emit: bool = True) -> tuple[int, str]:
    """Execute a Sprite CLI invocation programmatically or from shell and return (exit_code, output)."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    except SystemExit as exc:
        return (int(exc.code) if isinstance(exc.code, int) else 1), ""
    effective_dry = bool(dry_run or getattr(args, "dry_run", False))
    rc, msg = _handle_namespace(args, dry_run=effective_dry)
    if emit and msg and msg != "__EXIT__":
        _out(msg)
    return rc, msg


def run_interactive_shell(dry_run: bool = False) -> tuple[int, str]:
    """Zero-bloat interactive terminal shell supporting CLI subcommands + natural language + Ctrl+C exit."""
    from sprite_voice_router import parse_voice_to_cli_argv

    _out("Sprite Terminal Shell ready (GPU 0 Hermes 3 + Linux/WSL). Type 'cheatsheet' or 'exit'.")
    bg = BackgroundPresenceWorker()
    bg.start()
    try:
        while True:
            try:
                line = input("YOU > ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            tokens = line.split()
            known = {
                "msg", "play", "yt", "weather", "news", "timer", "list", "routine",
                "sim", "rag", "quiz", "sys", "sh", "file", "workspace", "presence",
                "undo", "ece", "memory", "network", "benchmark", "tui", "ask", "listen", "cheatsheet", "exit",
            }
            argv = tokens if tokens[0].lower() in known else parse_voice_to_cli_argv(line)
            if not argv:
                continue
            if argv[0] == "exit":
                break
            _rc, msg = run_cli(argv, dry_run=dry_run, emit=True)
            if msg == "__EXIT__":
                break
    finally:
        _TIMERS.cancel_all()
        _TIMERS.stop()
        bg.stop()
        _out("Sprite exited cleanly.")
    return 0, "Exited cleanly."


def main() -> int:
    rc, _ = run_cli(sys.argv[1:], emit=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
