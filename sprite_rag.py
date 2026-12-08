"""Project-Focused Local Document & Code RAG Engine (SQLite FTS5, Excluding ECE Textbooks)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
from typing import Any


BASE_DIR = Path(__file__).resolve().parent
DOCS_DB = BASE_DIR / "knowledge_cache" / "sprite_docs.db"

INDEXABLE_EXTS = {".md", ".py", ".txt", ".json", ".csv", ".yaml", ".yml", ".ts", ".js", ".cpp", ".ino"}
SKIP_DIRS = {".venv", "__pycache__", ".git", "node_modules", "knowledge_cache", "backups", "dist", "build"}

# Explicitly bypass ECE textbooks / coursework notes so project RAG strictly focuses on engineering builds & repos
ECE_TEXTBOOK_PATTERNS = re.compile(
    r"(?:textbook|ece[_\-\s]|vlsi|analog[_\-\s]circuits?|digital[_\-\s]electronics?|signals?[_\-\s](?:and[_\-\s])?systems?|"
    r"electromagnetic|antenna|microwave|control[_\-\s]systems?|microprocessor|8085|8086|dsp[_\-\s]notes|"
    r"communication[_\-\s]systems?|semiconductor|solid[_\-\s]state|network[_\-\s]theory|sedra|razavi|oppenheim|"
    r"boylestad|haykin|proakis|syllabus|question[_\-\s]?bank|unit[_\-\s]?[1-5][_\-\s]notes)",
    re.IGNORECASE,
)


def is_excluded_ece_doc(path: Path) -> bool:
    """Return True if a path belongs to ECE textbooks/course PDFs/notes that Sprite must skip."""
    full_str = str(path).replace("\\", "/")
    if path.suffix.lower() in (".pdf", ".epub", ".djvu", ".ppt", ".pptx"):
        return True
    return bool(ECE_TEXTBOOK_PATTERNS.search(full_str))


class SpriteLocalRAG:
    """Indexes project documentation & open-source repos into SQLite FTS5 for instant 0-VRAM search."""

    def __init__(self, db_path: Path | str = DOCS_DB):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS local_docs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT UNIQUE NOT NULL,
                    filename TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    content TEXT NOT NULL,
                    indexed_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS local_docs_fts
                USING fts5(path, filename, content, content='local_docs', content_rowid='id')
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS local_docs_ai AFTER INSERT ON local_docs BEGIN
                    INSERT INTO local_docs_fts(rowid, path, filename, content)
                    VALUES (new.id, new.path, new.filename, new.content);
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS local_docs_ad AFTER DELETE ON local_docs BEGIN
                    INSERT INTO local_docs_fts(local_docs_fts, rowid, path, filename, content)
                    VALUES ('delete', old.id, old.path, old.filename, old.content);
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS local_docs_au AFTER UPDATE ON local_docs BEGIN
                    INSERT INTO local_docs_fts(local_docs_fts, rowid, path, filename, content)
                    VALUES ('delete', old.id, old.path, old.filename, old.content);
                    INSERT INTO local_docs_fts(rowid, path, filename, content)
                    VALUES (new.id, new.path, new.filename, new.content);
                END
                """
            )
            conn.commit()

    def index_directory(self, root_dir: Path | str = BASE_DIR, max_file_bytes: int = 250_000) -> dict[str, Any]:
        root = Path(root_dir).resolve()
        indexed = 0
        skipped_ece = 0
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path) as conn:
            # Remove any previously indexed excluded paths cleanly
            existing = conn.execute("SELECT id, path FROM local_docs").fetchall()
            for row_id, row_path in existing:
                if is_excluded_ece_doc(Path(row_path)):
                    conn.execute("DELETE FROM local_docs WHERE id = ?", (row_id,))

            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                if any(part in SKIP_DIRS for part in path.parts):
                    continue
                if is_excluded_ece_doc(path):
                    skipped_ece += 1
                    continue
                if path.suffix.lower() not in INDEXABLE_EXTS:
                    continue
                if path.stat().st_size > max_file_bytes:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                if not text.strip():
                    continue
                conn.execute(
                    """
                    INSERT INTO local_docs (path, filename, ext, content, indexed_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        content=excluded.content,
                        indexed_at=excluded.indexed_at
                    """,
                    (str(path), path.name, path.suffix.lower(), text, now),
                )
                indexed += 1
                if indexed <= 60:
                    try:
                        from sprite_vec import VEC_STORE

                        VEC_STORE.upsert_memory(f"doc_{path.name.lower()}", f"{path.name}: {text[:500]}", category="project_doc", source=str(path.name))
                    except Exception:
                        pass
            conn.commit()
            total = conn.execute("SELECT COUNT(*) FROM local_docs").fetchone()[0]
        return {
            "root": str(root),
            "indexed_this_run": indexed,
            "skipped_ece_textbooks": skipped_ece,
            "total_docs": total,
        }

    def search(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return []

        tokens = [re.sub(r"[^a-zA-Z0-9_\u0C00-\u0CFF\u0B80-\u0BFF]+", "", t) for t in q.split()]
        fts_query = " OR ".join(f'"{t}"' for t in tokens if t)
        with sqlite3.connect(self.db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM local_docs").fetchone()[0]
            if count == 0:
                self.index_directory(BASE_DIR)

            if fts_query:
                try:
                    rows = conn.execute(
                        """
                        SELECT d.path, d.filename, snippet(local_docs_fts, 2, '[', ']', '...', 24)
                        FROM local_docs_fts f
                        JOIN local_docs d ON d.id = f.rowid
                        WHERE local_docs_fts MATCH ?
                        ORDER BY bm25(local_docs_fts)
                        LIMIT ?
                        """,
                        (fts_query, limit),
                    ).fetchall()
                    if rows:
                        return [
                            {"path": r[0], "filename": r[1], "snippet": r[2]}
                            for r in rows
                            if not is_excluded_ece_doc(Path(r[0]))
                        ]
                except Exception:
                    pass

            rows = conn.execute(
                """
                SELECT path, filename, substr(content, 1, 240)
                FROM local_docs
                WHERE lower(content) LIKE ? OR lower(filename) LIKE ?
                LIMIT ?
                """,
                (f"%{q.lower()}%", f"%{q.lower()}%", limit),
            ).fetchall()
            return [
                {"path": r[0], "filename": r[1], "snippet": r[2]}
                for r in rows
                if not is_excluded_ece_doc(Path(r[0]))
            ]

    def sample_project_snippets(self, topic: str = "", limit: int = 4) -> list[dict[str, Any]]:
        """Pull representative robotics/full-stack project snippets for quiz generation."""
        if topic.strip():
            hits = self.search(topic, limit=limit)
            if hits:
                return hits
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT path, filename, substr(content, 1, 320)
                FROM local_docs
                WHERE ext IN ('.py', '.md', '.ts', '.js', '.ino')
                ORDER BY length(content) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {"path": r[0], "filename": r[1], "snippet": r[2]}
            for r in rows
            if not is_excluded_ece_doc(Path(r[0]))
        ]
