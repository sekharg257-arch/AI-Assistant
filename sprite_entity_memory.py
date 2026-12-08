"""Sprite Visual Recognition ('Find Me') & Universal FTS5 Entity Memory."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

import cv2
import numpy as np

from sprite_cloud_sync import pull_memories_from_supabase, sync_entity_to_supabase
from sprite_memory import read_memory, remember_fact


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "knowledge_cache" / "sprite_entities.db"
VAULT_ENTITIES_DIR = BASE_DIR / "vault" / "entities"
FACES_DIR = VAULT_ENTITIES_DIR / "faces"

DEFAULT_OWNER_NAME = "Gurusekhar"
_FACE_CASCADE_PATH = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", value.strip().lower()).strip("_")
    return slug or "entity"


class SpriteEntityMemory:
    """Fast local SQLite FTS5 + OpenCV Haar/histogram face & entity memory (< 80 ms recognition)."""

    def __init__(self, db_path: Path | None = None, vault_dir: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DB_PATH
        self.vault_dir = Path(vault_dir) if vault_dir else VAULT_ENTITIES_DIR
        self.faces_dir = self.vault_dir / "faces"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.faces_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._cascade: cv2.CascadeClassifier | None = None
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_key TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    thumbnail_path TEXT DEFAULT '',
                    signature_path TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(
                    entity_key UNINDEXED,
                    name,
                    category,
                    description,
                    notes,
                    content='entities',
                    content_rowid='id'
                );
                """
            )
            conn.commit()

    def _get_cascade(self) -> cv2.CascadeClassifier | None:
        if self._cascade is None and _FACE_CASCADE_PATH.exists():
            clf = cv2.CascadeClassifier(str(_FACE_CASCADE_PATH))
            if not clf.empty():
                self._cascade = clf
        return self._cascade

    def detect_faces(self, bgr_img: np.ndarray) -> list[tuple[int, int, int, int]]:
        """Detect frontal faces quickly (< 50 ms) using Haar cascade on downscaled grayscale."""
        clf = self._get_cascade()
        if clf is None or bgr_img is None or bgr_img.size == 0:
            return []
        h, w = bgr_img.shape[:2]
        scale = 1.0
        target = bgr_img
        if w > 480:
            scale = 480.0 / float(w)
            target = cv2.resize(bgr_img, (480, max(1, int(h * scale))))
        gray = cv2.cvtColor(target, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        rects = clf.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(36, 36))
        inv = 1.0 / scale
        return [(int(x * inv), int(y * inv), int(rw * inv), int(rh * inv)) for (x, y, rw, rh) in rects]

    @staticmethod
    def compute_visual_signature(bgr_img: np.ndarray, box: tuple[int, int, int, int] | None = None) -> np.ndarray:
        """Compute an L2-normalized HSV + spatial grayscale histogram vector for fast local matching."""
        h, w = bgr_img.shape[:2]
        if box is not None:
            x, y, bw, bh = box
            x0, y0 = max(0, x), max(0, y)
            x1, y1 = min(w, x + bw), min(h, y + bh)
            roi = bgr_img[y0:y1, x0:x1] if (x1 > x0 and y1 > y0) else bgr_img
        else:
            # Focus on central 70% frame for general objects/animals
            x0, y0 = int(w * 0.15), int(h * 0.15)
            x1, y1 = max(x0 + 1, int(w * 0.85)), max(y0 + 1, int(h * 0.85))
            roi = bgr_img[y0:y1, x0:x1]

        resized = cv2.resize(roi, (96, 96))
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        hist_hs = cv2.calcHist([hsv], [0, 1], None, [12, 8], [0, 180, 0, 256]).flatten()
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        # Split into 2x2 grid so structural face layout contributes to similarity
        quads = [
            gray[:48, :48],
            gray[:48, 48:],
            gray[48:, :48],
            gray[48:, 48:],
        ]
        hist_spatial = np.concatenate([cv2.calcHist([q], [0], None, [16], [0, 256]).flatten() for q in quads])
        vec = np.concatenate([hist_hs.astype(np.float32), hist_spatial.astype(np.float32)])
        norm = float(np.linalg.norm(vec))
        return (vec / norm) if norm > 1e-8 else vec

    def _upsert_sqlite(self, rec: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            cur = conn.cursor()
            existing = cur.execute("SELECT id, entity_key, name, category, description, notes FROM entities WHERE entity_key = ?", (rec["entity_key"],)).fetchone()
            if existing:
                cur.execute(
                    "DELETE FROM entities_fts WHERE rowid = ?",
                    (existing["id"],),
                )
                cur.execute(
                    """
                    UPDATE entities
                    SET name = ?, category = ?, description = ?, notes = ?, thumbnail_path = ?, signature_path = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        rec["name"],
                        rec["category"],
                        rec["description"],
                        rec["notes"],
                        rec["thumbnail_path"],
                        rec["signature_path"],
                        rec["updated_at"],
                        existing["id"],
                    ),
                )
                rowid = existing["id"]
            else:
                cur.execute(
                    """
                    INSERT INTO entities (entity_key, name, category, description, notes, thumbnail_path, signature_path, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec["entity_key"],
                        rec["name"],
                        rec["category"],
                        rec["description"],
                        rec["notes"],
                        rec["thumbnail_path"],
                        rec["signature_path"],
                        rec["updated_at"],
                    ),
                )
                rowid = cur.lastrowid
            cur.execute(
                "INSERT INTO entities_fts (rowid, entity_key, name, category, description, notes) VALUES (?, ?, ?, ?, ?, ?)",
                (rowid, rec["entity_key"], rec["name"], rec["category"], rec["description"], rec["notes"]),
            )
            conn.commit()

    def _write_markdown_card(self, rec: dict[str, Any]) -> Path:
        slug = _slugify(rec["entity_key"])
        md_path = self.vault_dir / f"{slug}.md"
        lines = [
            f"# {rec['name']} ({rec['category']})",
            "",
            f"- **Entity Key:** `{rec['entity_key']}`",
            f"- **Updated:** {rec['updated_at']}",
        ]
        if rec.get("thumbnail_path"):
            lines.append(f"- **Thumbnail:** `{rec['thumbnail_path']}`")
        if rec.get("signature_path"):
            lines.append(f"- **Signature:** `{rec['signature_path']}`")
        lines.extend(["", "## Description", rec.get("description") or "No visual description yet."])
        if rec.get("notes"):
            lines.extend(["", "## Notes", rec["notes"]])
        md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return md_path

    def enroll_entity(
        self,
        name: str,
        category: str = "person",
        description: str = "",
        image_bgr: np.ndarray | None = None,
        notes: str = "",
        sync_cloud: bool = True,
    ) -> dict[str, Any]:
        """Store an owner, person, animal, thing, or fact in SQLite FTS5, vault Markdown, face signature, and Supabase."""
        clean_name = name.strip() or DEFAULT_OWNER_NAME
        clean_cat = category.strip().lower() or "fact"
        entity_key = f"{clean_cat}:{_slugify(clean_name)}"
        updated_at = datetime.now(timezone.utc).isoformat()
        thumb_path = ""
        sig_path = ""

        if image_bgr is not None and getattr(image_bgr, "size", 0) > 0:
            slug = _slugify(entity_key)
            faces = self.detect_faces(image_bgr) if clean_cat in ("owner", "person") else []
            box = faces[0] if faces else None
            sig = self.compute_visual_signature(image_bgr, box=box)
            sig_file = self.faces_dir / f"{slug}.npy"
            np.save(str(sig_file), sig)
            sig_path = str(sig_file)

            thumb_file = self.vault_dir / f"{slug}.jpg"
            cv2.imwrite(str(thumb_file), image_bgr)
            thumb_path = str(thumb_file)

        rec = {
            "entity_key": entity_key,
            "name": clean_name,
            "category": clean_cat,
            "description": description.strip(),
            "notes": notes.strip(),
            "thumbnail_path": thumb_path,
            "signature_path": sig_path,
            "updated_at": updated_at,
        }
        self._upsert_sqlite(rec)
        md_path = self._write_markdown_card(rec)
        cloud_res = sync_entity_to_supabase(rec, background=True) if sync_cloud else {"ok": False, "mode": "skipped"}
        return {**rec, "markdown_path": str(md_path), "cloud_sync": cloud_res}

    def match_visual_entities(self, image_bgr: np.ndarray, threshold: float = 0.78) -> dict[str, Any]:
        """Match enrolled faces and objects locally in < 80 ms without cloud calls."""
        started = time.perf_counter()
        if image_bgr is None or getattr(image_bgr, "size", 0) == 0:
            return {"faces_detected": 0, "matches": [], "latency_ms": 0.0}

        faces = self.detect_faces(image_bgr)
        probe_sigs: list[np.ndarray] = [self.compute_visual_signature(image_bgr, box=box) for box in faces]
        global_sig = self.compute_visual_signature(image_bgr, box=None)

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT entity_key, name, category, description, signature_path FROM entities WHERE signature_path != ''"
            ).fetchall()

        matches: list[dict[str, Any]] = []
        for row in rows:
            sp = Path(row["signature_path"])
            if not sp.exists():
                continue
            try:
                stored = np.load(str(sp))
            except Exception:
                continue
            candidates = probe_sigs if (row["category"] in ("owner", "person") and probe_sigs) else [global_sig]
            best = max((float(np.dot(stored, c)) for c in candidates), default=0.0)
            if best >= threshold:
                matches.append(
                    {
                        "entity_key": row["entity_key"],
                        "name": row["name"],
                        "category": row["category"],
                        "description": row["description"],
                        "score": round(best, 3),
                    }
                )
        matches.sort(key=lambda m: m["score"], reverse=True)
        return {
            "faces_detected": len(faces),
            "matches": matches,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }

    def search_entities(self, query: str = "", category: str | None = None, limit: int = 6) -> list[dict[str, Any]]:
        """Query enrolled and auto-memorized entities via SQLite FTS5 with safe LIKE fallback."""
        q = query.strip()
        with self._lock, self._connect() as conn:
            if not q:
                sql = "SELECT entity_key, name, category, description, notes, thumbnail_path, signature_path, updated_at FROM entities"
                params: tuple[Any, ...] = ()
                if category:
                    sql += " WHERE category = ?"
                    params = (category.strip().lower(),)
                sql += " ORDER BY updated_at DESC LIMIT ?"
                params = (*params, int(limit))
                rows = conn.execute(sql, params).fetchall()
                return [dict(r) for r in rows]

            tokens = re.findall(r"[A-Za-z0-9_]+", q)
            fts_query = " OR ".join(f"{tok}*" for tok in tokens[:8])
            if fts_query:
                try:
                    if category:
                        rows = conn.execute(
                            """
                            SELECT e.entity_key, e.name, e.category, e.description, e.notes, e.thumbnail_path, e.signature_path, e.updated_at
                            FROM entities_fts f JOIN entities e ON e.id = f.rowid
                            WHERE entities_fts MATCH ? AND e.category = ?
                            ORDER BY bm25(entities_fts) LIMIT ?
                            """,
                            (fts_query, category.strip().lower(), int(limit)),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            """
                            SELECT e.entity_key, e.name, e.category, e.description, e.notes, e.thumbnail_path, e.signature_path, e.updated_at
                            FROM entities_fts f JOIN entities e ON e.id = f.rowid
                            WHERE entities_fts MATCH ?
                            ORDER BY bm25(entities_fts) LIMIT ?
                            """,
                            (fts_query, int(limit)),
                        ).fetchall()
                    if rows:
                        return [dict(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

            like = f"%{q}%"
            rows = conn.execute(
                """
                SELECT entity_key, name, category, description, notes, thumbnail_path, signature_path, updated_at
                FROM entities
                WHERE name LIKE ? OR description LIKE ? OR notes LIKE ?
                ORDER BY updated_at DESC LIMIT ?
                """,
                (like, like, like, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_entities(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM entities").fetchone()
            return int(row[0]) if row else 0

    def build_memory_context(self, query: str, limit: int = 5) -> str:
        """Assemble relevant entity memory + MEMORY.md highlights for SpriteBrain prompts."""
        hits = self.search_entities(query, limit=limit)
        if not hits:
            hits = self.search_entities("", limit=min(3, limit))
        lines: list[str] = []
        for h in hits:
            desc = h.get("description") or h.get("notes") or ""
            lines.append(f"- [{h['category']}] {h['name']}: {desc[:180]}")

        mem_tail = "\n".join(read_memory().splitlines()[-6:]).strip()
        parts: list[str] = []
        if lines:
            parts.append("Known Sprite Entity Memory:\n" + "\n".join(lines))
        if mem_tail:
            parts.append("Recent MEMORY.md Notes:\n" + mem_tail)
        return "\n\n".join(parts)

    def auto_memorize_turn(
        self,
        user_text: str,
        assistant_reply: str = "",
        visual_context: str = "",
        write_memory_md: bool = True,
    ) -> list[dict[str, Any]]:
        """Automatically extract people, animals, things, places, and preferences from every turn."""
        saved: list[dict[str, Any]] = []
        text = user_text.strip()
        if not text and not visual_context.strip():
            return saved

        patterns: list[tuple[str, re.Pattern[str], str]] = [
            ("owner", re.compile(r"\bmy\s+name\s+is\s+([A-Za-z][A-Za-z0-9 ._-]{1,30})", re.I), "Owner identity"),
            (
                "person",
                re.compile(r"\bmy\s+(?:friend|brother|sister|mom|mother|dad|father|colleague|boss|wife|husband|partner|cousin)\s+(?:is\s+|named\s+)?([A-Z][A-Za-z0-9_-]{1,28})\b"),
                "Personal contact",
            ),
            (
                "animal",
                re.compile(r"\bmy\s+(?:dog|cat|pet|puppy|kitten|bird|parrot|fish)\s+(?:is\s+|named\s+)?([A-Za-z][A-Za-z0-9_-]{1,28})\b", re.I),
                "User's pet/animal",
            ),
            (
                "thing",
                re.compile(r"\bmy\s+(?:laptop|phone|desk|camera|bike|car|watch|headphones|keyboard)\s+(?:is|named|model)\s+([^.!?\n]{2,50})", re.I),
                "Personal device/object",
            ),
            ("place", re.compile(r"\bi\s+(?:live|stay|am\s+based)\s+in\s+([A-Za-z][A-Za-z ,.-]{2,40})", re.I), "User location"),
            ("preference", re.compile(r"\bi\s+(?:really\s+)?(?:like|love|prefer|enjoy|favorite\s+is)\s+([^.!?\n]{2,60})", re.I), "User preference"),
            ("event", re.compile(r"\bremember\s+(?:that\s+)?([^.!?\n]{4,80})", re.I), "Mentioned fact/event"),
        ]

        for cat, pat, label in patterns:
            for m in pat.finditer(text):
                extracted = m.group(1).strip(" .,!?")
                if len(extracted) < 2:
                    continue
                rec = self.enroll_entity(
                    name=extracted[:48],
                    category=cat,
                    description=f"{label}: {text[:160]}",
                    notes=f"Auto-captured from turn; reply: {assistant_reply[:120]}" if assistant_reply else "",
                    sync_cloud=True,
                )
                saved.append(rec)
                if write_memory_md and cat in ("owner", "person", "animal", "place", "preference"):
                    remember_fact(f"[{cat}] {extracted} — {text[:100]}", section="Auto Memory")

        if visual_context.strip():
            rec = self.enroll_entity(
                name=f"Scene {datetime.now().strftime('%H%M')}",
                category="thing",
                description=visual_context.strip()[:260],
                notes=f"Prompt: {text[:100]}",
                sync_cloud=True,
            )
            saved.append(rec)
        return saved

    def hydrate_from_cloud(self) -> dict[str, Any]:
        """Pull remote Supabase memories on startup cleanly and merge into local sprite_entities.db."""
        pulled = pull_memories_from_supabase(limit=200)
        if not pulled.get("ok"):
            return pulled
        merged = 0
        for row in pulled.get("records") or []:
            if not isinstance(row, dict):
                continue
            ekey = str(row.get("entity_key") or row.get("id") or "").strip()
            if not ekey:
                continue
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            self._upsert_sqlite(
                {
                    "entity_key": ekey,
                    "name": str(row.get("name") or "Unknown"),
                    "category": str(row.get("category") or "fact"),
                    "description": str(row.get("description") or row.get("details") or ""),
                    "notes": str(row.get("notes") or meta.get("notes") or ""),
                    "thumbnail_path": str(row.get("thumbnail_path") or meta.get("thumbnail_path") or ""),
                    "signature_path": str(row.get("signature_path") or meta.get("signature_path") or ""),
                    "updated_at": str(row.get("updated_at") or datetime.now(timezone.utc).isoformat()),
                }
            )
            merged += 1
        return {**pulled, "merged": merged}


ENTITY_MEMORY = SpriteEntityMemory()
