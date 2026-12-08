"""Sprite Smart Clipboard History & Secret-Safe SQLite FTS5 Memory.

Polls Windows clipboard every 1.5s in a background thread, automatically skips
secrets/API keys/passwords (`AIza...`, `sk_...`, `sk-...`, `gsk_...`, `ghp_...`,
`Bearer ...`, etc.), and stores clean text + active window title in FTS5.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

try:
    import pyperclip
except Exception:  # pragma: no cover
    pyperclip = None

try:
    import pygetwindow as gw
except Exception:  # pragma: no cover
    gw = None


BASE_DIR = Path(__file__).resolve().parent
CLIPBOARD_DB = BASE_DIR / "knowledge_cache" / "sprite_clipboard.db"

SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"\bsk_[0-9A-Za-z_\-]{16,}"),
    re.compile(r"\bsk-[0-9A-Za-z_\-]{16,}"),
    re.compile(r"\bgsk_[0-9A-Za-z_\-]{16,}"),
    re.compile(r"\bghp_[0-9A-Za-z]{20,}"),
    re.compile(r"\bgithub_pat_[0-9A-Za-z_]{20,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"(?:api[_-]?key|secret|password|token)\s*[:=]\s*\S{8,}", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def is_sensitive_text(text: str) -> bool:
    """Return True if text looks like an API key, token, private key, or password."""
    return any(pat.search(text) for pat in SECRET_PATTERNS)


def _active_window_title() -> str:
    if gw is None:
        return ""
    try:
        win = gw.getActiveWindow()
        return (win.title or "").strip() if win else ""
    except Exception:
        return ""


class SpriteClipboardMonitor:
    """Secret-safe SQLite FTS5 clipboard history store & background monitor."""

    def __init__(self, db_path: Path | str = CLIPBOARD_DB, poll_interval: float = 1.5):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.poll_interval = poll_interval
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_hash = ""
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clipboard_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content_hash TEXT UNIQUE,
                    content TEXT NOT NULL,
                    window_title TEXT,
                    copied_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS clipboard_fts
                USING fts5(content, window_title, content='clipboard_items', content_rowid='id')
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS clipboard_ai AFTER INSERT ON clipboard_items BEGIN
                    INSERT INTO clipboard_fts(rowid, content, window_title)
                    VALUES (new.id, new.content, new.window_title);
                END
                """
            )
            conn.commit()

    def record_clip(self, text: str, window_title: str | None = None) -> dict[str, Any]:
        """Store a clipboard entry unless empty or detected as a secret."""
        clean = (text or "").strip()
        if not clean:
            return {"stored": False, "reason": "empty"}
        if is_sensitive_text(clean):
            return {"stored": False, "reason": "secret_skipped"}
        if len(clean) > 20000:
            clean = clean[:20000]

        digest = hashlib.sha256(clean.encode("utf-8", errors="ignore")).hexdigest()
        title = window_title if window_title is not None else _active_window_title()
        now = datetime.now(timezone.utc).isoformat()

        with self._lock, sqlite3.connect(self.db_path) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO clipboard_items (content_hash, content, window_title, copied_at)
                VALUES (?, ?, ?, ?)
                """,
                (digest, clean, title, now),
            )
            conn.commit()
            return {"stored": cur.rowcount > 0, "reason": "ok" if cur.rowcount > 0 else "duplicate"}

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Full-text FTS5 search over stored clipboard history (with LIKE fallback)."""
        q = (query or "").strip()
        if not q:
            return self.recent(limit=limit)

        tokens = [re.sub(r"[^a-zA-Z0-9_\u0C00-\u0CFF\u0B80-\u0BFF\u0D00-\u0D7F]+", "", t) for t in q.split()]
        fts_query = " OR ".join(f'"{t}"' for t in tokens if t)
        with sqlite3.connect(self.db_path) as conn:
            if fts_query:
                try:
                    rows = conn.execute(
                        """
                        SELECT c.id, c.content, c.window_title, c.copied_at
                        FROM clipboard_fts f
                        JOIN clipboard_items c ON c.id = f.rowid
                        WHERE clipboard_fts MATCH ?
                        ORDER BY c.id DESC
                        LIMIT ?
                        """,
                        (fts_query, limit),
                    ).fetchall()
                    if rows:
                        return [
                            {"id": r[0], "content": r[1], "window_title": r[2] or "", "copied_at": r[3]}
                            for r in rows
                        ]
                except Exception:
                    pass

            rows = conn.execute(
                """
                SELECT id, content, window_title, copied_at
                FROM clipboard_items
                WHERE lower(content) LIKE ? OR lower(window_title) LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (f"%{q.lower()}%", f"%{q.lower()}%", limit),
            ).fetchall()
            return [{"id": r[0], "content": r[1], "window_title": r[2] or "", "copied_at": r[3]} for r in rows]

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, content, window_title, copied_at FROM clipboard_items ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [{"id": r[0], "content": r[1], "window_title": r[2] or "", "copied_at": r[3]} for r in rows]

    def _poll_loop(self) -> None:
        while self._running:
            if pyperclip is not None:
                try:
                    current = pyperclip.paste()
                    if isinstance(current, str) and current.strip():
                        digest = hashlib.sha256(current.encode("utf-8", errors="ignore")).hexdigest()
                        if digest != self._last_hash:
                            self._last_hash = digest
                            self.record_clip(current)
                except Exception:
                    pass
            time.sleep(self.poll_interval)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="SpriteClipboardMonitor")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
