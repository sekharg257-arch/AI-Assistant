"""Sprite Persistent Soul, Memory & Self-Learning Skills Manager."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re


BASE_DIR = Path(__file__).resolve().parent
SOUL_PATH = BASE_DIR / "SOUL.md"
MEMORY_PATH = BASE_DIR / "MEMORY.md"
SKILLS_DIR = BASE_DIR / "skills"


def read_soul() -> str:
    """Return Sprite's SOUL.md contents if present."""
    return SOUL_PATH.read_text(encoding="utf-8") if SOUL_PATH.exists() else ""


def read_memory() -> str:
    """Return Sprite's MEMORY.md contents if present."""
    return MEMORY_PATH.read_text(encoding="utf-8") if MEMORY_PATH.exists() else ""


def remember_fact(note: str, section: str = "Learned Notes") -> str:
    """Append a persistent fact or preference into C:\\SpriteAssistant\\MEMORY.md."""
    clean = note.strip()
    if not clean:
        return "Nothing to remember."
    MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    current = read_memory() or "# Sprite Persistent Memory (`MEMORY.md`)\n"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    line = f"- [{stamp}] {clean}"

    header = f"## {section}"
    if header in current:
        updated = current.rstrip() + f"\n{line}\n"
    else:
        updated = current.rstrip() + f"\n\n{header}\n{line}\n"
    MEMORY_PATH.write_text(updated, encoding="utf-8")
    return f"Remembered in MEMORY.md: {clean}"


def save_skill(name: str, description: str, steps: list[str]) -> str:
    """Save a repeatable multi-step workflow into C:\\SpriteAssistant\\skills\\<slug>.md."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9_-]+", "_", name.strip().lower()).strip("_") or "custom_skill"
    skill_file = SKILLS_DIR / f"{slug}.md"
    numbered = "\n".join(f"  {idx + 1}. {step}" for idx, step in enumerate(steps))
    body = (
        f"# Skill: {name.strip()}\n\n"
        f"- **Description:** {description.strip()}\n"
        f"- **Created:** {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"- **Steps:**\n{numbered}\n"
    )
    skill_file.write_text(body, encoding="utf-8")
    return str(skill_file)


def list_skills() -> list[dict[str, str]]:
    """List saved markdown skills under C:\\SpriteAssistant\\skills\\."""
    if not SKILLS_DIR.exists():
        return []
    out: list[dict[str, str]] = []
    for path in sorted(SKILLS_DIR.glob("*.md")):
        first_line = path.read_text(encoding="utf-8", errors="ignore").splitlines()[0] if path.stat().st_size else path.stem
        out.append({"name": path.stem, "title": first_line.lstrip("# ").strip(), "path": str(path)})
    return out
