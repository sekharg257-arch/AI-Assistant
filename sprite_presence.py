"""Real-Time Device Presence Sync & Meeting Call Automation for Project Sprite."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import socket
import threading
from typing import Any

from sprite_cloud_sync import sync_entity_to_supabase
from sprite_entity_memory import ENTITY_MEMORY
from sprite_tasks import log_gsd_progress


BASE_DIR = Path(__file__).resolve().parent
MEETINGS_DIR = BASE_DIR / "vault" / "meetings"
MEETINGS_MD = BASE_DIR / "vault" / "meetings.md"

CALL_WINDOW_PATTERNS = re.compile(
    r"(zoom\s+meeting|google\s+meet|meet\.google\.com|microsoft\s+teams|\|\s*microsoft\s+teams|webex|jitsi|huddle\s*-|discord.*voice)",
    re.IGNORECASE,
)

_MEETING_LOCK = threading.Lock()
_ACTIVE_MEETING: dict[str, Any] | None = None


def detect_active_video_call(window_title: str = "") -> dict[str, Any]:
    """Inspect active desktop windows to detect live Zoom / Meet / Teams calls safely."""
    titles: list[str] = []
    if window_title.strip():
        titles.append(window_title.strip())
    else:
        try:
            import pygetwindow as gw

            titles = [str(w.title).strip() for w in gw.getAllWindows() if getattr(w, "title", "").strip()]
        except Exception:
            titles = []

    for title in titles:
        m = CALL_WINDOW_PATTERNS.search(title)
        if m:
            low = title.lower()
            platform = (
                "Zoom" if "zoom" in low else (
                    "Microsoft Teams" if "teams" in low else (
                        "Google Meet" if ("google meet" in low or "meet.google" in low) else (
                            "Webex" if "webex" in low else (
                                "Discord" if "discord" in low else "Video Call"
                            )
                        )
                    )
                )
            )
            return {"in_call": True, "platform": platform, "window_title": title}
    return {"in_call": False, "platform": "", "window_title": titles[0] if titles else ""}


def sync_presence_state(status_label: str = "active", window_title: str = "", background: bool = True) -> dict[str, Any]:
    """Record live PC presence (available | in_meeting | focus) into SQLite FTS5 & encrypted Supabase."""
    call_info = detect_active_video_call(window_title=window_title)
    resolved_state = "in_meeting" if call_info["in_call"] else status_label
    host = socket.gethostname()
    now_iso = datetime.now(timezone.utc).isoformat()
    desc = (
        f"{host} is currently in a {call_info['platform']} call ({call_info['window_title'][:80]})."
        if call_info["in_call"]
        else f"{host} status is '{resolved_state}'."
    )
    res = ENTITY_MEMORY.enroll_entity(
        name=f"Presence {host}",
        category="presence",
        description=desc,
        notes=f"Updated {now_iso}",
        sync_cloud=background,
    )
    if not background:
        sync_entity_to_supabase(res, background=False)
    return {
        "ok": True,
        "host": host,
        "status": resolved_state,
        "in_call": call_info["in_call"],
        "platform": call_info["platform"],
        "window_title": call_info["window_title"],
        "updated_at": now_iso,
        "summary": desc,
    }


def start_meeting_session(title: str = "Sync Call", platform: str = "", dry_run: bool = False) -> dict[str, Any]:
    """Start structured meeting tracking & sync presence state."""
    global _ACTIVE_MEETING
    detected = detect_active_video_call()
    plat = platform or detected.get("platform") or "Call"
    now = datetime.now().astimezone()
    with _MEETING_LOCK:
        _ACTIVE_MEETING = {
            "title": (title or "Meeting").strip(),
            "platform": plat,
            "started_at": now.isoformat(),
            "started_human": now.strftime("%I:%M %p").lstrip("0"),
            "notes": [],
        }
    if not dry_run:
        sync_presence_state("in_meeting", window_title=detected.get("window_title") or plat, background=True)
    return {
        "ok": True,
        "active": True,
        "title": _ACTIVE_MEETING["title"],
        "platform": plat,
        "summary": f"Meeting mode started for '{_ACTIVE_MEETING['title']}' ({plat}) at {_ACTIVE_MEETING['started_human']}. Say 'log meeting note ...' or 'summarize meeting' anytime.",
    }


def add_meeting_note(note: str) -> dict[str, Any]:
    """Append a live action item or call point to the active meeting session."""
    clean = (note or "").strip()
    if not clean:
        return {"ok": False, "summary": "No meeting note provided."}
    with _MEETING_LOCK:
        if _ACTIVE_MEETING is None:
            now = datetime.now().astimezone()
            globals()["_ACTIVE_MEETING"] = {
                "title": "Quick Call Notes",
                "platform": "Call",
                "started_at": now.isoformat(),
                "started_human": now.strftime("%I:%M %p").lstrip("0"),
                "notes": [],
            }
        _ACTIVE_MEETING["notes"].append(clean)
        count = len(_ACTIVE_MEETING["notes"])
    return {"ok": True, "notes_count": count, "summary": f"Logged meeting action item #{count}: {clean}."}


def summarize_and_close_meeting(extra_notes: str = "", save_dir: Path | None = None) -> dict[str, Any]:
    """Summarize meeting details and action items to vault/meetings/*.md + GSD Tasks + cloud."""
    global _ACTIVE_MEETING
    with _MEETING_LOCK:
        active = dict(_ACTIVE_MEETING) if _ACTIVE_MEETING else None
        _ACTIVE_MEETING = None

    title = str((active or {}).get("title") or "Meeting Summary")
    plat = str((active or {}).get("platform") or "Call")
    notes = list((active or {}).get("notes") or [])
    if extra_notes.strip():
        notes.append(extra_notes.strip())

    action_items = notes or ["Follow up on discussed project deliverables and schedule next check-in."]
    mdir = save_dir or MEETINGS_DIR
    mdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_file = mdir / f"meeting_{stamp}.md"
    lines = [
        f"# {title} ({plat})",
        "",
        f"- Started: {(active or {}).get('started_human', datetime.now().strftime('%I:%M %p').lstrip('0'))}",
        f"- Logged: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}",
        "",
        "## Action Items & Notes",
    ]
    lines.extend(f"- [ ] {it}" for it in action_items)
    content = "\n".join(lines) + "\n"
    out_file.write_text(content, encoding="utf-8")

    # Also append summary cleanly to C:\SpriteAssistant\vault\meetings.md
    try:
        master_md = (save_dir.parent / "meetings.md") if save_dir else MEETINGS_MD
        master_md.parent.mkdir(parents=True, exist_ok=True)
        existing = master_md.read_text(encoding="utf-8", errors="ignore") if master_md.exists() else "# Sprite Meeting & Call Log\n"
        master_md.write_text(existing.rstrip() + "\n\n" + content, encoding="utf-8")
    except Exception:
        pass

    try:
        log_gsd_progress(f"Meeting: {title}", done=True, detail=f"{len(action_items)} action item(s) saved to {out_file.name}")
        ENTITY_MEMORY.enroll_entity(
            name=title,
            category="meeting",
            description="; ".join(action_items[:3]),
            notes=f"Saved {out_file}",
            sync_cloud=True,
        )
    except Exception:
        pass

    spoken = (
        f"Meeting '{title}' summarized with {len(action_items)} action item(s): "
        + "; ".join(action_items[:3])
        + f". Saved to {out_file.name}."
    )
    return {
        "ok": True,
        "title": title,
        "platform": plat,
        "action_items": action_items,
        "path": str(out_file),
        "meetings_md": str((save_dir.parent / "meetings.md") if save_dir else MEETINGS_MD),
        "summary": spoken,
    }


class BackgroundPresenceWorker:
    """Headless daemon thread monitoring active meetings & running 10-minute SQLite/Supabase backup sync."""

    def __init__(
        self,
        check_interval_sec: float = 60.0,
        sync_interval_sec: float = 600.0,
        auto_save_consent: bool = False,
    ) -> None:
        self.check_interval_sec = float(check_interval_sec)
        self.sync_interval_sec = float(sync_interval_sec)
        self.auto_save_consent = bool(auto_save_consent)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_sync_mono = 0.0
        self._in_auto_call = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="SpriteBgPresence")
        self._thread.start()

    def stop(self, timeout: float = 1.5) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def step_once(self) -> dict[str, Any]:
        call = detect_active_video_call()
        if call["in_call"] and not self._in_auto_call:
            self._in_auto_call = True
            start_meeting_session(title=f"{call['platform']} Auto-Call", platform=call["platform"], dry_run=False)
        elif (not call["in_call"]) and self._in_auto_call:
            self._in_auto_call = False
            if self.auto_save_consent:
                summarize_and_close_meeting(extra_notes="Auto-closed when call window ended.")
            else:
                from sprite_safety import SAFETY_GATE

                SAFETY_GATE.request_confirmation(
                    description=f"save {call.get('platform') or 'meeting'} summary to vault/meetings.md",
                    category="presence_meeting",
                    command_payload={"kind": "meeting_save", "command": "summarize_and_close_meeting"},
                    executor=lambda: str(summarize_and_close_meeting(extra_notes="Saved after user consent.")["summary"]),
                )

        now_m = __import__("time").monotonic()
        did_backup = False
        if (now_m - self._last_sync_mono) >= self.sync_interval_sec:
            self._last_sync_mono = now_m
            try:
                from sprite_cloud_sync import run_background_maintenance

                run_background_maintenance()
                did_backup = True
            except Exception:
                pass
        return {"in_call": call["in_call"], "platform": call["platform"], "did_backup": did_backup}

    def _run(self) -> None:
        if self._stop.wait(3.0):
            return
        while not self._stop.is_set():
            try:
                self.step_once()
            except Exception:
                pass
            if self._stop.wait(self.check_interval_sec):
                break
