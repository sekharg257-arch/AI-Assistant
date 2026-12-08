"""Sprite GitHub Repository Explorer & Skill Importer."""

from __future__ import annotations

import base64
from pathlib import Path
import re
from typing import Any

import requests


BASE_DIR = Path(__file__).resolve().parent
SKILLS_DIR = BASE_DIR / "skills"
GITHUB_USER_AGENT = "SpriteAssistant"


def search_github_repos(query: str, max_results: int = 5) -> list[dict[str, Any]]:
    """Search public GitHub repositories sorted by stars/relevance."""
    last_exc: Exception | None = None
    resp = None
    for _ in range(2):
        try:
            resp = requests.get(
                "https://api.github.com/search/repositories",
                params={"q": query.strip(), "sort": "stars", "order": "desc", "per_page": max(1, min(10, max_results))},
                headers={"User-Agent": GITHUB_USER_AGENT, "Accept": "application/vnd.github+json", "Connection": "close"},
                timeout=15.0,
            )
            resp.raise_for_status()
            break
        except Exception as exc:
            last_exc = exc
            resp = None
    if resp is None:
        assert last_exc is not None
        raise last_exc
    items = resp.json().get("items", [])
    return [
        {
            "full_name": item.get("full_name", ""),
            "description": (item.get("description") or "").strip(),
            "stars": int(item.get("stargazers_count", 0)),
            "language": item.get("language") or "",
            "url": item.get("html_url") or "",
        }
        for item in items
    ]


def fetch_repo_readme(full_name: str, max_chars: int = 2500) -> str:
    """Fetch and decode a GitHub repository README."""
    resp = requests.get(
        f"https://api.github.com/repos/{full_name.strip()}/readme",
        headers={"User-Agent": GITHUB_USER_AGENT, "Accept": "application/vnd.github+json"},
        timeout=15.0,
    )
    resp.raise_for_status()
    data = resp.json()
    encoded = data.get("content", "")
    if not encoded:
        return ""
    raw = base64.b64decode(encoded).decode("utf-8", errors="ignore")
    return raw[:max_chars]


def save_repo_skill_note(full_name: str, summary: str = "") -> str:
    """Save a GitHub integration skill/note under C:\\SpriteAssistant\\skills\\."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9_-]+", "_", full_name.lower()).strip("_")
    out = SKILLS_DIR / f"github_{slug}.md"
    readme_preview = ""
    try:
        readme_preview = fetch_repo_readme(full_name, max_chars=1200)
    except Exception:
        pass
    content = (
        f"# GitHub Reference: {full_name}\n\n"
        f"- **URL:** https://github.com/{full_name}\n"
        f"- **Summary:** {summary or 'Imported via Sprite GitHub Explorer'}\n\n"
        f"## README Excerpt\n\n{readme_preview}\n"
    )
    out.write_text(content, encoding="utf-8")
    return str(out)
