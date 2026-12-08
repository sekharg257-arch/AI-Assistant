"""Hybrid Local + Supabase Cloud Memory Sync for Project Sprite (zero-bloat stdlib HTTP)."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import threading
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from cryptography.fernet import Fernet, InvalidToken
from dotenv import dotenv_values, load_dotenv, set_key


BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
SYNC_KEY_FILE = BASE_DIR / "knowledge_cache" / ".sprite_sync.key"
BACKUP_DIR = BASE_DIR / "vault" / "backups"

_SYNC_LOCK = threading.Lock()
_SYNC_STATE: dict[str, Any] = {
    "mode": "local-only",
    "last_sync": None,
    "synced_count": 0,
    "encrypted": True,
    "last_backup": None,
    "last_message": "Local-only memory mode",
}


from sprite_network import allow_outbound_cloud, is_local_only_mode
from sprite_secrets import get_secret


OFFLINE_QUEUE_PATH = BASE_DIR / "vault" / "offline_queue.jsonl"
_QUEUE_LOCK = threading.Lock()


def enqueue_offline_sync(
    payload: dict[str, Any],
    table: str = "sprite_memories",
    reason: str = "offline",
    queue_path: Path | None = None,
) -> dict[str, Any]:
    """Queue an encrypted sync payload cleanly to vault/offline_queue.jsonl when disconnected or LOCAL-ONLY."""
    qpath = queue_path or OFFLINE_QUEUE_PATH
    row = {
        "queued_at": datetime.now(timezone.utc).isoformat(),
        "table": table,
        "reason": reason,
        "payload": payload,
    }
    with _QUEUE_LOCK:
        qpath.parent.mkdir(parents=True, exist_ok=True)
        with open(qpath, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        count = sum(1 for ln in qpath.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip())
    return {"ok": True, "queued_offline": True, "queue_count": count, "path": str(qpath)}


def get_offline_queue_count(queue_path: Path | None = None) -> int:
    qpath = queue_path or OFFLINE_QUEUE_PATH
    if not qpath.exists():
        return 0
    return sum(1 for ln in qpath.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip())


def flush_offline_queue(queue_path: Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Flush queued offline records to Supabase once is_online() is True and LOCAL_ONLY_MODE is off."""
    qpath = queue_path or OFFLINE_QUEUE_PATH
    if not qpath.exists():
        return {"ok": True, "flushed": 0, "remaining": 0, "message": "Offline sync queue is empty."}
    if not allow_outbound_cloud():
        rem = get_offline_queue_count(qpath)
        return {
            "ok": False,
            "flushed": 0,
            "remaining": rem,
            "blocked": True,
            "message": f"Sync paused ({'LOCAL-ONLY LOCKED' if is_local_only_mode() else 'OFFLINE'}): {rem} item(s) waiting in queue.",
        }

    url, key = _read_supabase_creds()
    if not url or not key:
        rem = get_offline_queue_count(qpath)
        return {"ok": False, "flushed": 0, "remaining": rem, "message": f"Supabase credentials not configured ({rem} queued)."}

    with _QUEUE_LOCK:
        lines = [ln.strip() for ln in qpath.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        entries: list[dict[str, Any]] = []
        for ln in lines:
            try:
                entries.append(json.loads(ln))
            except Exception:
                continue

        flushed = 0
        kept: list[dict[str, Any]] = []
        for entry in entries:
            payload = entry.get("payload")
            table = str(entry.get("table") or "sprite_memories")
            if not isinstance(payload, dict):
                continue
            if dry_run:
                flushed += 1
                continue
            if table == "sprite_memories":
                res = _sync_worker(payload, url, key)
                if res.get("ok"):
                    flushed += 1
                else:
                    kept.append(entry)
            else:
                kept.append(entry)

        if kept:
            qpath.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in kept), encoding="utf-8")
        else:
            qpath.unlink(missing_ok=True)
    return {
        "ok": True,
        "flushed": flushed,
        "remaining": len(kept),
        "message": f"Synced {flushed} queued item(s) to Supabase ({len(kept)} remaining).",
    }


def _get_fernet() -> Fernet:
    """Derive or load persistent 32-byte Fernet AES-128-CBC+HMAC key for zero-leak Supabase sync."""
    load_dotenv(ENV_PATH, override=False)
    secret = get_secret("SPRITE_SYNC_SECRET", "")
    if secret:
        digest = hashlib.sha256(f"sprite-vault:{secret}".encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))
    SYNC_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    if SYNC_KEY_FILE.exists():
        raw_key = SYNC_KEY_FILE.read_bytes().strip()
        try:
            return Fernet(raw_key)
        except Exception:
            pass
    new_key = Fernet.generate_key()
    SYNC_KEY_FILE.write_bytes(new_key)
    return Fernet(new_key)


def encrypt_sync_blob(data: dict[str, Any]) -> str:
    """Encrypt a JSON dictionary cleanly via Fernet."""
    f = _get_fernet()
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return f.encrypt(raw).decode("ascii")


def decrypt_sync_blob(token_str: str) -> dict[str, Any] | None:
    """Decrypt a Fernet token string back into its original dictionary."""
    if not token_str:
        return None
    try:
        f = _get_fernet()
        plain = f.decrypt(token_str.encode("ascii"))
        parsed = json.loads(plain.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (InvalidToken, Exception):
        return None


def _read_supabase_creds() -> tuple[str, str]:
    """Read SUPABASE_URL and SUPABASE_KEY (Windows Credential Manager -> .env/env)."""
    load_dotenv(ENV_PATH, override=False)
    url = get_secret("SUPABASE_URL", "").rstrip("/")
    key = (
        get_secret("SUPABASE_SERVICE_ROLE_KEY", "")
        or get_secret("SUPABASE_ANON_KEY", "")
        or get_secret("SUPABASE_KEY", "")
    )
    return url, key


def _set_state(mode: str, message: str, inc_synced: int = 0) -> None:
    with _SYNC_LOCK:
        _SYNC_STATE["mode"] = mode
        _SYNC_STATE["last_message"] = message
        if inc_synced:
            _SYNC_STATE["synced_count"] = int(_SYNC_STATE.get("synced_count", 0)) + inc_synced
            _SYNC_STATE["last_sync"] = datetime.now(timezone.utc).isoformat()


def is_cloud_sync_configured() -> dict[str, Any]:
    """Return Supabase configuration and sync status without leaking secrets."""
    url, key = _read_supabase_creds()
    configured = bool(url and key)
    with _SYNC_LOCK:
        snap = dict(_SYNC_STATE)
    if not configured:
        snap["mode"] = "local-only"
        snap["last_message"] = "Local-only memory mode"
    return {
        **snap,
        "configured": configured,
        "url_set": bool(url),
        "key_set": bool(key),
        "mode": "supabase" if configured and snap.get("mode") != "local-only" else ("supabase-ready" if configured else "local-only"),
    }


def configure_supabase_env(supabase_url: str = "", supabase_key: str = "", key_name: str = "SUPABASE_ANON_KEY") -> dict[str, Any]:
    """Persist Supabase URL/Key cleanly into C:\\SpriteAssistant\\.env."""
    target_key_name = key_name if key_name in ("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY", "SUPABASE_KEY") else "SUPABASE_ANON_KEY"
    if not ENV_PATH.exists():
        ENV_PATH.write_text("", encoding="utf-8")
    if supabase_url.strip():
        clean_url = supabase_url.strip().rstrip("/")
        set_key(str(ENV_PATH), "SUPABASE_URL", clean_url)
        os.environ["SUPABASE_URL"] = clean_url
    if supabase_key.strip():
        clean_key = supabase_key.strip()
        set_key(str(ENV_PATH), target_key_name, clean_key)
        os.environ[target_key_name] = clean_key
    return is_cloud_sync_configured()


def _auth_headers(key: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers: dict[str, str] = {"apikey": key}
    if key.count(".") == 2:
        headers["Authorization"] = f"Bearer {key}"
    if extra:
        headers.update(extra)
    return headers


def format_entity_payload(entity_record: dict[str, Any], encrypt: bool = True) -> dict[str, Any]:
    """Normalize and Fernet-encrypt an entity record for Supabase PostgREST upsert (`sprite_memories`)."""
    name = str(entity_record.get("name") or "Unknown").strip()
    category = str(entity_record.get("category") or "fact").strip().lower()
    raw_key = str(entity_record.get("id") or entity_record.get("entity_key") or f"{category}:{name.lower()}").strip()
    updated = str(entity_record.get("updated_at") or datetime.now(timezone.utc).isoformat())
    desc = str(entity_record.get("details") or entity_record.get("description") or "").strip()
    meta = dict(entity_record.get("metadata")) if isinstance(entity_record.get("metadata"), dict) else {}
    if entity_record.get("notes"):
        meta["notes"] = str(entity_record["notes"]).strip()
    if entity_record.get("thumbnail_path"):
        meta["thumbnail_path"] = str(entity_record["thumbnail_path"])
    if entity_record.get("signature_path"):
        meta["signature_path"] = str(entity_record["signature_path"])

    if encrypt:
        secret_bundle = {
            "details": desc,
            "notes": str(meta.pop("notes", "") or ""),
            "thumbnail_path": str(meta.get("thumbnail_path") or ""),
            "signature_path": str(meta.get("signature_path") or ""),
        }
        token = encrypt_sync_blob(secret_bundle)
        meta["enc_v1"] = token
        wire_details = f"enc:v1:{token[:18]}..." if desc else ""
    else:
        wire_details = desc

    return {
        "id": raw_key,
        "name": name,
        "category": category,
        "details": wire_details,
        "metadata": meta,
        "updated_at": updated,
    }


def decrypt_cloud_record(row: dict[str, Any]) -> dict[str, Any]:
    """Transparently decrypt Fernet-protected Supabase records back to local plaintext parity."""
    out = dict(row)
    meta = dict(row.get("metadata")) if isinstance(row.get("metadata"), dict) else {}
    token = str(meta.get("enc_v1") or "").strip()
    if token:
        dec = decrypt_sync_blob(token)
        if dec:
            out["details"] = str(dec.get("details") or "")
            out["description"] = out["details"]
            if dec.get("notes"):
                meta["notes"] = str(dec["notes"])
                out["notes"] = str(dec["notes"])
            if dec.get("thumbnail_path"):
                meta["thumbnail_path"] = str(dec["thumbnail_path"])
            if dec.get("signature_path"):
                meta["signature_path"] = str(dec["signature_path"])
    out["metadata"] = meta
    return out


def _upload_thumbnail_if_present(url: str, key: str, entity_key: str, thumbnail_path: str) -> None:
    if not thumbnail_path:
        return
    p = Path(thumbnail_path)
    if not p.exists() or not p.is_file():
        return
    try:
        safe_name = urllib.parse.quote(f"{entity_key.replace(':', '_')}_{p.name}")
        req = urllib.request.Request(
            f"{url}/storage/v1/object/sprite-vault/{safe_name}",
            data=p.read_bytes(),
            method="POST",
            headers=_auth_headers(key, {"Content-Type": "image/jpeg", "x-upsert": "true"}),
        )
        with urllib.request.urlopen(req, timeout=6.0):
            pass
    except Exception:
        pass


def _sync_worker(payload: dict[str, Any], url: str, key: str) -> dict[str, Any]:
    endpoint = f"{url}/rest/v1/sprite_memories?on_conflict=id"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers=_auth_headers(
            key,
            {
                "Content-Type": "application/json",
                "Prefer": "resolution=merge-duplicates,return=minimal",
            },
        ),
    )
    try:
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            status = getattr(resp, "status", 200)
        thumb = str((payload.get("metadata") or {}).get("thumbnail_path") or "")
        _upload_thumbnail_if_present(url, key, payload["id"], thumb)
        _set_state("supabase", f"Synced {payload['id']} (HTTP {status})", inc_synced=1)
        return {"ok": True, "mode": "supabase", "status": status, "entity_key": payload["id"]}
    except Exception as exc:
        _set_state("local-only", f"Local-only memory mode ({exc})")
        return {"ok": False, "mode": "local-only", "message": "Local-only memory mode", "detail": str(exc)}


def sync_entity_to_supabase(
    entity_record: dict[str, Any],
    background: bool = True,
    queue_path: Path | None = None,
) -> dict[str, Any]:
    """Mirror an entity record to Supabase PostgREST or queue offline in vault/offline_queue.jsonl."""
    payload = format_entity_payload(entity_record)
    if not allow_outbound_cloud():
        reason = "local_only" if is_local_only_mode() else "offline"
        qinfo = enqueue_offline_sync(payload, table="sprite_memories", reason=reason, queue_path=queue_path)
        _set_state("local-only", f"Queued {payload['id']} ({reason})")
        return {
            "ok": False,
            "mode": "local-only",
            "queued_offline": True,
            "queue_count": qinfo["queue_count"],
            "reason": reason,
            "message": f"Queued {payload['id']} offline ({reason}).",
            "payload": payload,
        }

    url, key = _read_supabase_creds()
    if not url or not key:
        _set_state("local-only", "Local-only memory mode")
        return {"ok": False, "mode": "local-only", "message": "Local-only memory mode", "payload": payload}

    if background:
        threading.Thread(target=_sync_worker, args=(payload, url, key), daemon=True, name="SpriteCloudSync").start()
        return {"ok": True, "mode": "supabase", "queued": True, "payload": payload}
    res = _sync_worker(payload, url, key)
    if not res.get("ok"):
        qinfo = enqueue_offline_sync(payload, table="sprite_memories", reason="http_error", queue_path=queue_path)
        res["queued_offline"] = True
        res["queue_count"] = qinfo["queue_count"]
    return res


def pull_memories_from_supabase(limit: int = 200) -> dict[str, Any]:
    """Pull remote memories from Supabase PostgREST; skip cleanly when offline or LOCAL-ONLY."""
    if not allow_outbound_cloud():
        reason = "local_only" if is_local_only_mode() else "offline"
        _set_state("local-only", f"Local-only memory mode ({reason})")
        return {"ok": False, "mode": "local-only", "records": [], "pulled": 0, "reason": reason, "message": "Local-only memory mode"}

    url, key = _read_supabase_creds()
    if not url or not key:
        _set_state("local-only", "Local-only memory mode")
        return {"ok": False, "mode": "local-only", "records": [], "pulled": 0, "message": "Local-only memory mode"}

    endpoint = f"{url}/rest/v1/sprite_memories?select=*&order=updated_at.desc&limit={max(1, int(limit))}"
    req = urllib.request.Request(
        endpoint,
        method="GET",
        headers=_auth_headers(key, {"Accept": "application/json"}),
    )
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        raw_records = json.loads(raw) if raw.strip() else []
        if not isinstance(raw_records, list):
            raw_records = []
        records = [decrypt_cloud_record(r) for r in raw_records if isinstance(r, dict)]
        _set_state("supabase", f"Pulled {len(records)} memories from Supabase", inc_synced=0)
        with _SYNC_LOCK:
            _SYNC_STATE["last_sync"] = datetime.now(timezone.utc).isoformat()
        return {"ok": True, "mode": "supabase", "records": records, "pulled": len(records)}
    except Exception as exc:
        _set_state("local-only", f"Local-only memory mode ({exc})")
        return {"ok": False, "mode": "local-only", "records": [], "pulled": 0, "message": "Local-only memory mode", "detail": str(exc)}


def run_background_maintenance(backup_dir: Path | None = None, keep_backups: int = 5) -> dict[str, Any]:
    """Back up local SQLite FTS5 databases & MEMORY.md cleanly, sync device presence, and keep disk lean."""
    bdir = backup_dir or BACKUP_DIR
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    snap_dir = bdir / f"backup_{stamp}"
    snap_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for rel in (
        Path("knowledge_cache/sprite_entities.db"),
        Path("knowledge_cache/sprite_docs.db"),
        Path("knowledge_cache/sprite_tasks.db"),
        Path("MEMORY.md"),
        Path("SPRITE_TASKS.md"),
        Path("vault/lists.md"),
        Path("vault/contacts.json"),
    ):
        src = BASE_DIR / rel
        if src.exists() and src.is_file():
            try:
                shutil.copy2(src, snap_dir / src.name)
                copied.append(src.name)
            except Exception:
                pass

    # Prune old backup snapshots beyond keep_backups
    snaps = sorted([p for p in bdir.glob("backup_*") if p.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
    for old in snaps[keep_backups:]:
        shutil.rmtree(old, ignore_errors=True)

    host = socket.gethostname()
    with _SYNC_LOCK:
        _SYNC_STATE["last_backup"] = datetime.now(timezone.utc).isoformat()
    if allow_outbound_cloud():
        flush_offline_queue()
    sync_entity_to_supabase(
        {
            "entity_key": f"presence:{host.lower()}",
            "name": f"Device {host}",
            "category": "presence",
            "description": f"Sprite active on {host} with {len(copied)} backed-up stores.",
            "notes": f"Backup snapshot: {snap_dir.name}",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        background=True,
    )
    return {"ok": True, "backup_dir": str(snap_dir), "files": copied}
