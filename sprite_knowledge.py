"""Sprite Zero-Bloat 5-Language Knowledge Engine (EN, TE, TA, ML, KN) + arXiv.

Queries live MediaWiki REST & Action APIs across:
  - en.wikipedia.org (English)
  - te.wikipedia.org (Telugu)
  - ta.wikipedia.org (Tamil)
  - ml.wikipedia.org (Malayalam)
  - kn.wikipedia.org (Kannada)
and caches summaries + links locally in `C:\\SpriteAssistant\\knowledge_cache\\sprite_kb.db`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

import requests


BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "knowledge_cache"
DB_PATH = CACHE_DIR / "sprite_kb.db"

SPRITE_USER_AGENT = "SpriteAssistant/1.0 (https://localhost/sprite-assistant; sprite-local@localhost)"
ARXIV_API = "https://export.arxiv.org/api/query"

SUPPORTED_WIKI_LANGS = ("en", "te", "ta", "ml", "kn")
SCRIPT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("te", re.compile(r"[\u0C00-\u0C7F]")),
    ("ta", re.compile(r"[\u0B80-\u0BFF]")),
    ("ml", re.compile(r"[\u0D00-\u0D7F]")),
    ("kn", re.compile(r"[\u0C80-\u0CFF]")),
]


def _slug(text: str, lang: str = "en") -> str:
    clean = re.sub(r"\s+", "_", text.strip().lower()).strip("_")
    return f"{lang}:{clean or 'entry'}"


def _detect_lang(topic: str, lang: str | None = None) -> str:
    if lang and lang.strip().lower() in SUPPORTED_WIKI_LANGS:
        return lang.strip().lower()
    for code, pat in SCRIPT_PATTERNS:
        if pat.search(topic):
            return code
    return "en"


@dataclass
class SpriteWikiResult:
    title: str
    lang: str
    summary: str
    url: str = ""
    source: str = "live-wikipedia"
    links: list[str] = field(default_factory=list)
    fetched_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SpritePaperResult:
    title: str
    authors: list[str]
    year: str
    abstract: str
    url: str
    pdf_url: str = ""
    source: str = "arxiv"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SpriteKnowledge:
    """On-demand 5-language Wikipedia + arXiv engine with SQLite cache (sprite_kb.db)."""

    def __init__(self, db_path: Path | str = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": SPRITE_USER_AGENT})
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS wiki_entries (
                    cache_key TEXT PRIMARY KEY,
                    lang TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    url TEXT,
                    links_json TEXT,
                    fetched_at TEXT
                )
                """
            )
            conn.commit()

    def _save_cache(self, entry: SpriteWikiResult) -> None:
        key = _slug(entry.title, entry.lang)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO wiki_entries (cache_key, lang, title, summary, url, links_json, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    title=excluded.title,
                    summary=excluded.summary,
                    url=excluded.url,
                    links_json=excluded.links_json,
                    fetched_at=excluded.fetched_at
                """,
                (
                    key,
                    entry.lang,
                    entry.title,
                    entry.summary,
                    entry.url,
                    json.dumps(entry.links, ensure_ascii=False),
                    entry.fetched_at,
                ),
            )
            conn.commit()

    def _lookup_cache(self, topic: str, lang: str) -> SpriteWikiResult | None:
        key = _slug(topic, lang)
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT lang, title, summary, url, links_json, fetched_at "
                "FROM wiki_entries WHERE cache_key = ? OR (lang = ? AND lower(title) LIKE ?) LIMIT 1",
                (key, lang, f"%{topic.strip().lower()}%"),
            ).fetchone()
            if not row:
                return None
            return SpriteWikiResult(
                lang=row[0],
                title=row[1],
                summary=row[2],
                url=row[3] or "",
                source="offline-sqlite",
                links=json.loads(row[4] or "[]"),
                fetched_at=row[5] or "",
            )

    def search_wikipedia_titles(self, query: str, lang: str | None = None, limit: int = 5) -> list[str]:
        resolved_lang = _detect_lang(query, lang)
        api_url = f"https://{resolved_lang}.wikipedia.org/w/api.php"
        try:
            resp = self.session.get(
                api_url,
                params={"action": "opensearch", "search": query, "limit": limit, "namespace": 0, "format": "json"},
                timeout=6.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, list) and len(payload) > 1:
                return [str(t) for t in payload[1]]
        except Exception:
            pass
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT title FROM wiki_entries WHERE lang = ? AND lower(title) LIKE ? LIMIT ?",
                (resolved_lang, f"%{query.strip().lower()}%", limit),
            ).fetchall()
            return [r[0] for r in rows]

    def _fetch_links(self, title: str, lang: str) -> list[str]:
        api_url = f"https://{lang}.wikipedia.org/w/api.php"
        try:
            resp = self.session.get(
                api_url,
                params={
                    "action": "query",
                    "titles": title,
                    "prop": "extlinks|links",
                    "pllimit": 15,
                    "ellimit": 10,
                    "format": "json",
                },
                timeout=6.0,
            )
            resp.raise_for_status()
            pages = resp.json().get("query", {}).get("pages", {})
            links: list[str] = []
            for page in pages.values():
                for ext in page.get("extlinks", []):
                    val = ext.get("*") or ext.get("url")
                    if val:
                        links.append(val)
                for pl in page.get("links", []):
                    if pl.get("title"):
                        links.append(pl["title"])
            return links[:20]
        except Exception:
            return []

    def get_wikipedia(
        self,
        topic: str,
        lang: str | None = None,
        offline_only: bool = False,
    ) -> SpriteWikiResult:
        resolved_lang = _detect_lang(topic, lang)
        if offline_only:
            cached = self._lookup_cache(topic, resolved_lang)
            if cached:
                return cached
            raise LookupError(f"Topic '{topic}' ({resolved_lang}) not found in {self.db_path}.")

        rest_tmpl = f"https://{resolved_lang}.wikipedia.org/api/rest_v1/page/summary/{{title}}"
        try:
            canonical = topic.strip().replace(" ", "_")
            resp = self.session.get(rest_tmpl.format(title=quote(canonical, safe="_()'-")), timeout=8.0)
            if resp.status_code == 404:
                matches = self.search_wikipedia_titles(topic, lang=resolved_lang, limit=1)
                if matches:
                    resp = self.session.get(
                        rest_tmpl.format(title=quote(matches[0].replace(" ", "_"), safe="_()'-")),
                        timeout=8.0,
                    )
            resp.raise_for_status()
            data = resp.json()
            title = data.get("title") or topic
            summary = data.get("extract") or ""
            url = (
                data.get("content_urls", {}).get("desktop", {}).get("page")
                or f"https://{resolved_lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
            )
            links = self._fetch_links(title, resolved_lang)
            entry = SpriteWikiResult(
                title=title,
                lang=resolved_lang,
                summary=summary,
                url=url,
                source=f"live-{resolved_lang}-wikipedia",
                links=links,
            )
            self._save_cache(entry)
            return entry
        except Exception as exc:
            cached = self._lookup_cache(topic, resolved_lang)
            if cached:
                return cached
            raise RuntimeError(f"Wikipedia lookup failed for '{topic}' ({resolved_lang}): {exc}") from exc

    def search_arxiv(self, query: str, max_results: int = 5) -> list[SpritePaperResult]:
        resp = self.session.get(
            ARXIV_API,
            params={"search_query": f"all:{query}", "start": 0, "max_results": max_results},
            timeout=10.0,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        papers: list[SpritePaperResult] = []
        for entry in root.findall("atom:entry", ns):
            title = re.sub(r"\s+", " ", (entry.findtext("atom:title", "", ns) or "")).strip()
            abstract = re.sub(r"\s+", " ", (entry.findtext("atom:summary", "", ns) or "")).strip()
            year = (entry.findtext("atom:published", "", ns) or "")[:4]
            authors = [
                (a.findtext("atom:name", "", ns) or "").strip()
                for a in entry.findall("atom:author", ns)
                if (a.findtext("atom:name", "", ns) or "").strip()
            ]
            url = (entry.findtext("atom:id", "", ns) or "").strip()
            pdf_url = ""
            for link in entry.findall("atom:link", ns):
                if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                    pdf_url = link.attrib.get("href", "")
                    break
            if not pdf_url and url:
                pdf_url = url.replace("/abs/", "/pdf/") + ".pdf"
            papers.append(
                SpritePaperResult(
                    title=title,
                    authors=authors,
                    year=year,
                    abstract=abstract,
                    url=url,
                    pdf_url=pdf_url,
                    source="arxiv",
                )
            )
        return papers

    def search_papers(self, query: str, max_results: int = 5) -> list[SpritePaperResult]:
        return self.search_arxiv(query, max_results=max_results)

    def cache_stats(self) -> dict[str, Any]:
        with sqlite3.connect(self.db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM wiki_entries").fetchone()[0]
            rows = conn.execute("SELECT lang, title FROM wiki_entries ORDER BY fetched_at DESC LIMIT 10").fetchall()
        return {
            "db_path": str(self.db_path),
            "cached_articles": count,
            "recent_entries": [{"lang": r[0], "title": r[1]} for r in rows],
        }
