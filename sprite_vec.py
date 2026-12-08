"""SQLite-Vec Semantic Command Matcher (Layer 2 Routing) & Hybrid Vector Memory for Project Sprite."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import math
from pathlib import Path
import re
import sqlite3
import struct
import threading
from typing import Any

import sqlite_vec


BASE_DIR = Path(__file__).resolve().parent
VEC_DB_PATH = BASE_DIR / "knowledge_cache" / "sprite_vec.db"
EMBED_DIM = 128

_LOCK = threading.Lock()


def embed_text_128(text: str) -> list[float]:
    """Deterministic offline 128-D L2-normalized word + trigram hashing vector (< 0.4 ms, 0 MB VRAM)."""
    clean = re.sub(r"\s+", " ", (text or "").lower()).strip()
    vec = [0.0] * EMBED_DIM
    if not clean:
        return vec

    words = re.findall(r"[a-z0-9\u0c00-\u0c7f\u0b80-\u0bff]+", clean)
    tokens: list[tuple[str, float]] = [(w, 1.8) for w in words]
    padded = f" {clean} "
    for i in range(max(0, len(padded) - 2)):
        tokens.append((padded[i : i + 3], 0.55))

    for tok, weight in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        h1, h2 = struct.unpack("<II", digest)
        idx = h1 % EMBED_DIM
        sign = 1.0 if (h2 & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 1e-9:
        vec = [v / norm for v in vec]
    return vec


def _pack_f32(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


COMMAND_TEMPLATES: list[tuple[str, str, list[str]]] = [
    ("sys_stats", "check laptop cpu ram gpu memory temperature battery vitals performance", ["sys", "stats"]),
    ("msg_status", "did you send the message or email yet status of last whatsapp", ["msg", "status"]),
    ("undo_file", "undo reverse revert last deleted moved renamed file action", ["undo"]),
    ("workspace_clean", "clean free up memory optimize ram unload idle models", ["workspace", "clean"]),
    ("workspace_code", "open coding developer setup workspace mode", ["workspace", "code"]),
    ("workspace_study", "switch to study focus quiet learning mode", ["workspace", "study"]),
    ("weather_now", "weather forecast rain temperature humidity outside today", ["weather"]),
    ("news_top", "latest tech headlines daily news update briefing", ["news"]),
    ("list_show", "show read my todo shopping checklist items list", ["list", "show"]),
    ("timer_status", "how much time left remaining timers status", ["timer", "status"]),
    ("timer_cancel", "stop cancel clear active countdown timer", ["timer", "cancel"]),
    ("routine_morning", "good morning daily brief summary schedule weather tasks", ["routine", "morning"]),
    ("routine_night", "good night wrap up shutdown routine summary", ["routine", "night"]),
    ("presence_sync", "sync memories and notes to supabase cloud backup", ["presence", "sync"]),
    ("presence_call", "detect active zoom teams meet video call status", ["presence", "call"]),
    ("ece_serial", "what is the arduino esp32 sensor serial uart reading port", ["ece", "serial"]),
    ("ece_git", "what code did i change commit in git today summary", ["ece", "git-summary"]),
    ("memory_review", "what do you remember about me saved notes facts review", ["memory", "review"]),
    ("cheatsheet", "help show available commands cheat sheet usage", ["cheatsheet"]),
]


class SpriteVecStore:
    """Thread-safe sqlite-vec command matcher & hybrid vector memory store."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else VEC_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with _LOCK, self._connect() as conn:
            conn.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS cmd_templates (
                    rowid INTEGER PRIMARY KEY,
                    key TEXT UNIQUE NOT NULL,
                    description TEXT NOT NULL,
                    argv_json TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS vec_commands USING vec0(
                    embedding float[{EMBED_DIM}]
                );
                CREATE TABLE IF NOT EXISTS mem_docs (
                    rowid INTEGER PRIMARY KEY,
                    mem_key TEXT UNIQUE NOT NULL,
                    category TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS vec_memories USING vec0(
                    embedding float[{EMBED_DIM}]
                );
                """
            )
            import json as _json

            for key, desc, argv in COMMAND_TEMPLATES:
                cur = conn.execute("SELECT rowid FROM cmd_templates WHERE key = ?", (key,)).fetchone()
                emb_bytes = _pack_f32(embed_text_128(desc))
                if cur is None:
                    ins = conn.execute(
                        "INSERT INTO cmd_templates(key, description, argv_json) VALUES (?, ?, ?)",
                        (key, desc, _json.dumps(argv)),
                    )
                    rid = ins.lastrowid
                    conn.execute("INSERT INTO vec_commands(rowid, embedding) VALUES (?, ?)", (rid, emb_bytes))
                else:
                    rid = cur["rowid"]
                    conn.execute(
                        "UPDATE cmd_templates SET description = ?, argv_json = ? WHERE rowid = ?",
                        (desc, _json.dumps(argv), rid),
                    )
                    conn.execute("DELETE FROM vec_commands WHERE rowid = ?", (rid,))
                    conn.execute("INSERT INTO vec_commands(rowid, embedding) VALUES (?, ?)", (rid, emb_bytes))

    def match_command_template(self, text: str, max_distance: float = 0.92) -> dict[str, Any] | None:
        """Layer 2 semantic vector match for natural commands using sqlite-vec."""
        import json as _json

        q = (text or "").strip()
        if not q or len(q.split()) < 2:
            return None
        q_bytes = _pack_f32(embed_text_128(q))
        with _LOCK, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT v.rowid, v.distance, c.key, c.description, c.argv_json
                FROM vec_commands v
                JOIN cmd_templates c ON c.rowid = v.rowid
                WHERE v.embedding MATCH ? AND k = 1
                ORDER BY v.distance
                """,
                (q_bytes,),
            ).fetchall()
        if not rows:
            return None
        top = rows[0]
        dist = float(top["distance"])
        if dist <= max_distance:
            return {
                "key": str(top["key"]),
                "distance": round(dist, 4),
                "description": str(top["description"]),
                "argv": list(_json.loads(top["argv_json"])),
            }
        return None

    def upsert_memory(self, mem_key: str, content: str, category: str = "note", source: str = "local") -> dict[str, Any]:
        clean = (content or "").strip()
        key = (mem_key or "").strip() or hashlib.sha1(clean.encode("utf-8")).hexdigest()[:12]
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        emb_bytes = _pack_f32(embed_text_128(f"{category} {key} {clean}"))
        with _LOCK, self._connect() as conn:
            cur = conn.execute("SELECT rowid FROM mem_docs WHERE mem_key = ?", (key,)).fetchone()
            if cur is None:
                ins = conn.execute(
                    "INSERT INTO mem_docs(mem_key, category, content, source, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (key, category, clean, source, now),
                )
                rid = ins.lastrowid
            else:
                rid = cur["rowid"]
                conn.execute(
                    "UPDATE mem_docs SET category = ?, content = ?, source = ?, updated_at = ? WHERE rowid = ?",
                    (category, clean, source, now, rid),
                )
                conn.execute("DELETE FROM vec_memories WHERE rowid = ?", (rid,))
            conn.execute("INSERT INTO vec_memories(rowid, embedding) VALUES (?, ?)", (rid, emb_bytes))
        return {"ok": True, "mem_key": key, "category": category, "updated_at": now}

    def search_memories(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return self.recent_memories(limit=limit)
        q_bytes = _pack_f32(embed_text_128(q))
        with _LOCK, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT v.distance, m.mem_key, m.category, m.content, m.source, m.updated_at
                FROM vec_memories v
                JOIN mem_docs m ON m.rowid = v.rowid
                WHERE v.embedding MATCH ? AND k = ?
                ORDER BY v.distance
                """,
                (q_bytes, max(1, int(limit))),
            ).fetchall()
        return [
            {
                "mem_key": str(r["mem_key"]),
                "category": str(r["category"]),
                "content": str(r["content"]),
                "source": str(r["source"]),
                "updated_at": str(r["updated_at"]),
                "distance": round(float(r["distance"]), 4),
            }
            for r in rows
        ]

    def recent_memories(self, limit: int = 8) -> list[dict[str, Any]]:
        with _LOCK, self._connect() as conn:
            rows = conn.execute(
                "SELECT mem_key, category, content, source, updated_at FROM mem_docs ORDER BY rowid DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(r) for r in rows]


VEC_STORE = SpriteVecStore()
