"""Selective Destructive-Action Confirmation Gate for Project Sprite.

All regular desktop actions remain 100% automatic (auto_act=True).
Only high-risk destructive file deletions and system power-state changes
require explicit confirmation ('confirm Sprite' or clicking Confirm within 30s).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable
import uuid


VAULT_DIR = Path(__file__).resolve().parent / "vault"
SAFETY_AUDIT_LOG = VAULT_DIR / "safety_audit.jsonl"
UNDO_JOURNAL_LOG = VAULT_DIR / "undo_journal.jsonl"


DELETE_PATTERNS = re.compile(
    r"(?:\b(?:del|erase|rm|rmdir|rd|remove-item|shutil\.rmtree|os\.remove|os\.unlink)\b"
    r"|\bempty\s+(?:the\s+)?recycle\s+bin\b"
    r"|\bclear\s+(?:the\s+)?recycle\s+bin\b"
    r"|\bdelete\s+(?:the\s+|this\s+|all\s+)?(?:file|folder|dir|directory|[^\s,;]+)"
    r"|\bremove\s+(?:the\s+|this\s+)?(?:file|folder|dir|directory)\b"
    r"|\bwipe\s+(?:the\s+)?(?:disk|drive|folder|files?|[^\s,;]+)"
    r"|\bformat\s+(?:drive\b|[a-zA-Z]:))",
    re.IGNORECASE,
)

POWER_PATTERNS = re.compile(
    r"(?:\b(?:shutdown|shut\s+down|reboot|hibernate|logoff|log\s+off|stop-computer|restart-computer)\b"
    r"|\brestart(?:\s+(?:the\s+)?(?:pc|laptop|computer|system|windows|machine|now))?\b"
    r"|\bput\s+(?:the\s+)?(?:pc|laptop|computer|system|windows)\s+to\s+sleep\b"
    r"|\bsleep\s+(?:the\s+)?(?:pc|laptop|computer|system|windows|now)\b"
    r"|^(?:sleep|sign\s+out)$)",
    re.IGNORECASE,
)

CONFIRM_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:sprite[\s,!?:.-]*)?"
    r"(?:confirm(?:\s+sprite)?|confirmed|yes(?:\s+sprite)?|yeah|yep|yup|"
    r"send\s+it|proceed|okay|ok|do\s+it|go\s+ahead|approve|approved|firm|come\s+firm)"
    r"(?:[\s,!?.]*)$",
    re.IGNORECASE,
)

CANCEL_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:sprite[\s,!?:.-]*)?"
    r"(?:cancel(?:\s+it)?|no|nope|nah|stop|abort|never\s*mind|don'?t|do\s+not)"
    r"(?:[\s,!?.]*)$",
    re.IGNORECASE,
)


def is_confirm_phrase(text: str) -> bool:
    low = (text or "").strip().lower()
    if CONFIRM_RE.match(low):
        return True
    tokens = set(re.findall(r"[a-z]+", low))
    if not tokens.intersection({"no", "not", "cancel", "stop", "abort", "never", "don"}):
        if any(p in low for p in ("confirm sprite", "yes confirm", "send it", "go ahead", "come firm")):
            return True
    return False


def is_cancel_phrase(text: str) -> bool:
    return bool(CANCEL_RE.match((text or "").strip()))


def is_destructive_command(text: str) -> tuple[bool, str, str]:
    """Return (is_destructive, category, concise_description)."""
    cleaned = text.strip()
    if not cleaned:
        return False, "", ""
    if DELETE_PATTERNS.search(cleaned):
        return True, "deletion", cleaned
    if POWER_PATTERNS.search(cleaned):
        return True, "power", cleaned
    return False, "", ""


@dataclass
class PendingAction:
    action_id: str
    category: str
    description: str
    command_payload: dict[str, Any]
    created_at: float
    expires_at: float
    action_hash: str = ""
    token: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        remaining = max(0, int(round(self.expires_at - time.time())))
        return {
            "action_id": self.action_id,
            "action_hash": self.action_hash,
            "token": self.token,
            "category": self.category,
            "description": self.description,
            "command": str(self.command_payload.get("command", "")),
            "seconds_left": remaining,
            "expires_in_s": remaining,
            "expires_at": self.expires_at,
        }


class SpriteSafetyGate:
    """Thread-safe 45-second selective confirmation store & action-status memory."""

    def __init__(self, default_ttl: float = 45.0) -> None:
        self._lock = threading.Lock()
        self._pending: PendingAction | None = None
        self._last_action: dict[str, Any] | None = None
        self.default_ttl = float(default_ttl)

    def _record_status_locked(
        self,
        *,
        action_id: str,
        category: str,
        channel: str,
        recipient: str,
        text: str,
        description: str,
        status: str,
        detail: str = "",
    ) -> dict[str, Any]:
        entry = {
            "action_id": action_id,
            "category": category,
            "channel": channel,
            "recipient": recipient,
            "text": text,
            "description": description,
            "status": status,
            "detail": detail,
            "timestamp": time.time(),
            "time_str": datetime.now().astimezone().strftime("%I:%M %p").lstrip("0"),
        }
        self._last_action = entry
        return dict(entry)

    def record_action(
        self,
        *,
        category: str,
        channel: str = "",
        recipient: str = "",
        text: str = "",
        description: str = "",
        status: str = "sent",
        detail: str = "",
        action_id: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            return self._record_status_locked(
                action_id=action_id or uuid.uuid4().hex[:8],
                category=category,
                channel=channel or category,
                recipient=recipient,
                text=text,
                description=description,
                status=status,
                detail=detail,
            )

    def last_action(self) -> dict[str, Any] | None:
        with self._lock:
            self._prune_expired_locked()
            return dict(self._last_action) if self._last_action is not None else None

    def _write_audit(self, event: str, item: PendingAction | None = None, **extra: Any) -> None:
        """Append structured safety gate telemetry to vault/safety_audit.jsonl."""
        try:
            SAFETY_AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                "event": event,
                "action_id": item.action_id if item else str(extra.pop("action_id", "")),
                "action_hash": item.action_hash if item else str(extra.pop("action_hash", "")),
                "token": item.token if item else str(extra.pop("token", "")),
                "category": item.category if item else str(extra.pop("category", "")),
                "description": item.description if item else str(extra.pop("description", "")),
                **extra,
            }
            with open(SAFETY_AUDIT_LOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _prune_expired_locked(self) -> bool:
        if self._pending is not None and time.time() > self._pending.expires_at:
            expired_item = self._pending
            self._pending = None
            if (
                self._last_action is not None
                and self._last_action.get("action_id") == expired_item.action_id
                and self._last_action.get("status") == "pending"
            ):
                self._last_action["status"] = "expired"
                self._last_action["detail"] = "Confirmation window timed out before confirmation."
                self._last_action["timestamp"] = time.time()
            self._write_audit("expired", expired_item)
            return True
        return False

    def pending(self) -> dict[str, Any] | None:
        with self._lock:
            self._prune_expired_locked()
            return self._pending.to_public_dict() if self._pending is not None else None

    def has_pending(self) -> bool:
        return self.pending() is not None

    def clear(self, reset_history: bool = False) -> None:
        with self._lock:
            if (
                not reset_history
                and self._pending is not None
                and self._last_action is not None
                and self._last_action.get("action_id") == self._pending.action_id
                and self._last_action.get("status") == "pending"
            ):
                self._last_action["status"] = "cancelled"
                self._last_action["detail"] = "Cleared pending action."
            self._pending = None
            if reset_history:
                self._last_action = None

    @staticmethod
    def _compute_action_hash(description: str, category: str, command_payload: dict[str, Any]) -> str:
        safe_payload = {k: str(v) for k, v in command_payload.items() if k not in ("fn", "action_hash", "token")}
        raw = json.dumps(
            {"category": category, "description": description.strip(), "payload": safe_payload},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def request_confirmation(
        self,
        description: str,
        category: str,
        command_payload: dict[str, Any],
        executor: Callable[[], str],
        ttl_seconds: float | None = None,
    ) -> tuple[PendingAction, str]:
        """Store an action-bound confirmation (action_hash + token + 45s expiry) and return the spoken prompt."""
        ttl = float(ttl_seconds if ttl_seconds is not None else self.default_ttl)
        now = time.time()
        payload = dict(command_payload)
        action_hash = self._compute_action_hash(description, category, payload)
        token = uuid.uuid4().hex[:12]
        payload["fn"] = executor
        payload["action_hash"] = action_hash
        payload["token"] = token
        item = PendingAction(
            action_id=uuid.uuid4().hex[:8],
            category=category,
            description=description.strip(),
            command_payload=payload,
            created_at=now,
            expires_at=now + ttl,
            action_hash=action_hash,
            token=token,
        )
        prompt = (
            f"Confirm: do you want me to {item.description}? "
            f"Say 'confirm Sprite', 'yes', or click Confirm within {int(ttl)} seconds."
        )
        channel = "whatsapp" if "whatsapp" in category.lower() or "whatsapp" in str(payload.get("kind", "")).lower() else (
            "gmail" if category.lower() in ("email", "gmail") or "gmail" in str(payload.get("kind", "")).lower() else category
        )
        recipient = str(payload.get("recipient") or payload.get("to") or "").strip()
        msg_text = str(payload.get("text") or payload.get("subject") or payload.get("command") or item.description).strip()
        with self._lock:
            self._pending = item
            self._record_status_locked(
                action_id=item.action_id,
                category=category,
                channel=channel,
                recipient=recipient,
                text=msg_text,
                description=item.description,
                status="pending",
                detail=prompt,
            )
            self._write_audit("pending_requested", item, decision="hold", detail=prompt)
        return item, prompt

    def resolve(self, decision: str, expected_token: str | None = None) -> tuple[bool, str]:
        """Confirm, cancel, or preserve action-bound pending item cleanly within the 45s TTL."""
        dec = (decision or "").strip()
        with self._lock:
            expired = self._prune_expired_locked()
            item = self._pending
            if expired or item is None:
                self._write_audit("no_pending_or_expired", None, decision=dec)
                return False, "Cancelled."

            if expected_token and item.token and expected_token != item.token:
                self._write_audit("token_mismatch_blocked", item, decision=dec, detail="Action-bound token mismatch.")
                return False, "Blocked: confirmation token mismatch."

            expected_hash = self._compute_action_hash(item.description, item.category, item.command_payload)
            if item.action_hash and expected_hash != item.action_hash:
                self._pending = None
                self._write_audit("hash_mismatch_blocked", item, decision=dec, detail="Action integrity hash mismatch.")
                return False, "Blocked: pending action hash mismatch."

            if is_confirm_phrase(dec) or dec.lower() == "confirm":
                self._pending = None
                chosen_action = "confirm"
            elif is_cancel_phrase(dec) or dec.lower() == "cancel":
                self._pending = None
                chosen_action = "cancel"
                if self._last_action is not None and self._last_action.get("action_id") == item.action_id:
                    self._last_action["status"] = "cancelled"
                    self._last_action["detail"] = "Cancelled by user."
                    self._last_action["timestamp"] = time.time()
                    self._last_action["time_str"] = datetime.now().astimezone().strftime("%I:%M %p").lstrip("0")
                self._write_audit("cancelled", item, decision=dec, detail="Cancelled by user.")
            else:
                # Ignore garbled STT/noise: preserve pending action intact and re-prompt politely
                rem = max(1, int(round(item.expires_at - time.time())))
                chosen_action = "keep"
                self._write_audit("noise_preserved", item, decision=dec, detail=f"{rem}s remaining")

        if chosen_action == "confirm":
            fn = item.command_payload.get("fn")
            if callable(fn):
                try:
                    result_str = str(fn())
                except Exception as exc:
                    result_str = f"Failed: {exc}"
                    with self._lock:
                        if self._last_action is not None and self._last_action.get("action_id") == item.action_id:
                            self._last_action["status"] = "failed"
                            self._last_action["detail"] = result_str
                            self._last_action["timestamp"] = time.time()
                    self._write_audit("execution_failed", item, decision=dec, detail=result_str)
                    return False, result_str
            else:
                result_str = f"Executed: {item.description}."

            low_res = result_str.lower()
            if any(k in low_res for k in ("not signed in", "login required", "sign in", "scan qr", "credentials.json")):
                new_status = "login_required"
            elif any(k in low_res for k in ("failed:", "error:", "could not send")):
                new_status = "failed"
            elif item.category in ("whatsapp", "email", "gmail"):
                new_status = "sent"
            else:
                new_status = "confirmed"

            with self._lock:
                if self._last_action is not None and self._last_action.get("action_id") == item.action_id:
                    self._last_action["status"] = new_status
                    self._last_action["detail"] = result_str
                    self._last_action["timestamp"] = time.time()
                    self._last_action["time_str"] = datetime.now().astimezone().strftime("%I:%M %p").lstrip("0")
            self._write_audit(f"confirmed_{new_status}", item, decision=dec, detail=result_str)
            return True, result_str

        if chosen_action == "cancel":
            return False, "Cancelled."

        return False, f"Still waiting ({rem}s left) to {item.description} — say 'confirm', 'yes', or 'cancel'."


SAFETY_GATE = SpriteSafetyGate(default_ttl=45.0)


def resolve_confirmation(decision: str) -> tuple[bool, str]:
    """Resolve a pending action directly via SafetyGate without routing through STT/LLM."""
    return SAFETY_GATE.resolve(decision)


def get_last_action_status() -> dict[str, Any] | None:
    """Return structured telemetry of the latest message/destructive action."""
    return SAFETY_GATE.last_action()


def format_last_action_report() -> str:
    """Return a concise, accurate Tier-1 reply for 'did you send it or not?' queries."""
    pend = SAFETY_GATE.pending()
    last = SAFETY_GATE.last_action()
    if pend is not None:
        ch = (last or {}).get("channel") or pend.get("category") or "action"
        rec = (last or {}).get("recipient") or ""
        txt = (last or {}).get("text") or pend.get("description") or ""
        secs = pend.get("seconds_left", 0)
        target_part = f" to {rec}" if rec else ""
        return (
            f"Not sent yet. Your {ch} action{target_part} ('{txt[:90]}') is still waiting for your confirmation "
            f"({secs}s left) — say 'confirm Sprite', 'yes', or click Confirm."
        )
    if not last:
        return "I have not queued or sent any message or action yet in this session."

    status = str(last.get("status") or "unknown")
    ch = str(last.get("channel") or last.get("category") or "action")
    rec = str(last.get("recipient") or "").strip()
    txt = str(last.get("text") or last.get("description") or "").strip()[:90]
    tstr = str(last.get("time_str") or "").strip()
    detail = str(last.get("detail") or "").strip()
    who = f" to {rec}" if rec else ""

    if status == "sent":
        return f"Yes, your {ch} message{who} ('{txt}') was sent at {tstr}. {detail}"
    if status == "confirmed":
        return f"Yes, that {ch} action ({last.get('description', txt)}) was confirmed and executed at {tstr}. {detail}"
    if status == "cancelled":
        return f"No, it was not sent — the {ch} message{who} ('{txt}') was cancelled."
    if status == "expired":
        return f"No, it was not sent — the confirmation window for {rec or ch} timed out before confirmation."
    if status == "login_required":
        return f"Not sent yet — {ch} needs you to sign in or finish login first. {detail}"
    if status == "failed":
        return f"No, sending the {ch} message{who} failed: {detail}"
    return f"Latest {ch} status ({status}): {detail or txt}"


_UNDO_LOCK = threading.Lock()


def record_undo_entry(
    op: str,
    src: str,
    dst: str = "",
    backup_path: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Record a reversible file action in C:\\SpriteAssistant\\vault\\undo_journal.jsonl."""
    entry = {
        "undo_id": uuid.uuid4().hex[:8],
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "op": op,
        "src": str(src),
        "dst": str(dst),
        "backup_path": str(backup_path),
        "note": note,
        "undone": False,
    }
    with _UNDO_LOCK:
        UNDO_JOURNAL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(UNDO_JOURNAL_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def undo_last_file_action(dry_run: bool = False) -> dict[str, Any]:
    """Reverse the latest non-undone file move, rename, or Recycle Bin deletion from undo_journal.jsonl."""
    with _UNDO_LOCK:
        if not UNDO_JOURNAL_LOG.exists():
            return {"ok": False, "message": "Nothing in the undo journal to reverse."}
        lines = [ln.strip() for ln in UNDO_JOURNAL_LOG.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        entries: list[dict[str, Any]] = []
        for ln in lines:
            try:
                entries.append(json.loads(ln))
            except Exception:
                continue
        target_idx = -1
        for idx in range(len(entries) - 1, -1, -1):
            if not entries[idx].get("undone"):
                target_idx = idx
                break
        if target_idx < 0:
            return {"ok": False, "message": "All recorded file operations have already been undone."}

        entry = dict(entries[target_idx])
        op = str(entry.get("op") or "").lower()
        src = Path(str(entry.get("src") or ""))
        dst = Path(str(entry.get("dst") or "")) if entry.get("dst") else None
        backup = Path(str(entry.get("backup_path") or "")) if entry.get("backup_path") else None

        if dry_run:
            return {"ok": True, "dry_run": True, "op": op, "message": f"[dry-run] Would undo {op}: {src}"}

        restored_msg = ""
        if op in ("move", "rename") and dst is not None and dst.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            restored_msg = f"Restored {dst.name} back to {src}."
        elif op == "delete":
            if backup is not None and backup.exists():
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(backup), str(src))
                restored_msg = f"Restored deleted file from shadow backup to {src}."
            else:
                # Try restoring from Windows Shell Recycle Bin (NameSpace 10)
                ps = (
                    "$sh = New-Object -ComObject Shell.Application; "
                    "$bin = $sh.NameSpace(10); "
                    "$item = $bin.Items() | Where-Object { $_.Name -eq '" + src.name.replace("'", "''") + "' } | Select-Object -First 1; "
                    "if ($item) { $item.InvokeVerb('Restore'); 'RESTORED' } else { 'NOT_IN_BIN' }"
                )
                proc = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=8)
                if "RESTORED" in (proc.stdout or "") and src.exists():
                    restored_msg = f"Restored {src.name} from Recycle Bin to {src}."
                else:
                    return {
                        "ok": False,
                        "message": f"Sent {src.name} to Recycle Bin earlier, please restore it manually if Shell verb was unavailable.",
                    }
        else:
            return {"ok": False, "message": f"Cannot undo operation '{op}' (target missing)."}

        entries[target_idx]["undone"] = True
        entries[target_idx]["undone_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        UNDO_JOURNAL_LOG.write_text(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries),
            encoding="utf-8",
        )
        return {"ok": True, "op": op, "path": str(src), "message": restored_msg}


def dry_run_preview(command_text: str) -> dict[str, Any]:
    """Preview safety classification & action-hash without executing side effects."""
    destructive, category, desc = is_destructive_command(command_text)
    h = SpriteSafetyGate._compute_action_hash(desc or command_text, category or "general", {"command": command_text})
    return {
        "ok": True,
        "dry_run": True,
        "destructive": destructive,
        "category": category or "safe",
        "description": desc or command_text.strip(),
        "action_hash": h,
        "preview": f"[dry-run preview] {'SAFETY_HOLD' if destructive else 'AUTO_OK'} ({category or 'safe'}, hash={h}): {command_text.strip()}",
    }
