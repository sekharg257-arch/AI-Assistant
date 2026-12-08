"""Local Codebase & Git Workspace Intelligence for Project Sprite (0 MB VRAM)."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
from typing import Any


SKIP_DIRS = {".venv", "venv", "__pycache__", ".git", "node_modules", "knowledge_cache", "screenshots"}
CODE_EXTS = {".py", ".js", ".html", ".md", ".ps1", ".json"}


def _run_git(args: list[str], repo_path: Path, timeout: float = 4.0) -> tuple[int, str, str]:
    git_exe = shutil.which("git")
    if not git_exe:
        return 127, "", "git executable not installed"
    proc = subprocess.run(
        [git_exe, "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def inspect_git_workspace(repo_path: str = r"C:\SpriteAssistant") -> dict[str, Any]:
    """Summarize git branch, modified/untracked files, recent commits, and diff stats."""
    root = Path(repo_path).resolve()
    if not root.exists():
        return {"ok": False, "is_git_repo": False, "repo_path": str(root), "error": "Directory does not exist."}

    rc, inside, err = _run_git(["rev-parse", "--is-inside-work-tree"], root)
    if rc != 0 or inside.lower() != "true":
        py_files = [p.name for p in root.glob("*.py")]
        return {
            "ok": True,
            "is_git_repo": False,
            "repo_path": str(root),
            "top_level_python_files": py_files[:30],
            "summary": f"{root} is not a git repository yet ({len(py_files)} Python modules present).",
            "detail": err,
        }

    _, branch, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    _, status_raw, _ = _run_git(["status", "--short"], root)
    _, commits_raw, _ = _run_git(["log", "-n", "5", "--oneline"], root)
    _, diff_stat, _ = _run_git(["diff", "--stat"], root)

    modified = [ln for ln in status_raw.splitlines() if ln.strip()]
    commits = [ln for ln in commits_raw.splitlines() if ln.strip()]
    summary = (
        f"Branch '{branch or 'main'}': {len(modified)} modified/untracked file(s), "
        f"{len(commits)} recent commit(s)."
    )
    return {
        "ok": True,
        "is_git_repo": True,
        "repo_path": str(root),
        "branch": branch or "HEAD",
        "modified_files": modified[:40],
        "recent_commits": commits,
        "diff_stat": diff_stat,
        "summary": summary,
    }


def search_local_code(
    query: str,
    root_dir: str = r"C:\SpriteAssistant",
    max_matches: int = 25,
) -> dict[str, Any]:
    """Fast regex search across .py, .js, .html, .md, .ps1, .json files."""
    q = query.strip()
    root = Path(root_dir).resolve()
    if not q or not root.exists():
        return {"ok": False, "query": q, "count": 0, "matches": [], "summary": "Invalid query or directory."}

    try:
        pat = re.compile(q, re.IGNORECASE)
    except re.error:
        pat = re.compile(re.escape(q), re.IGNORECASE)

    matches: list[dict[str, Any]] = []
    files_scanned = 0
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file() or path.suffix.lower() not in CODE_EXTS:
            continue
        try:
            if path.stat().st_size > 1_048_576:
                continue
            files_scanned += 1
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pat.search(line):
                matches.append(
                    {
                        "file": str(path.relative_to(root)),
                        "line": lineno,
                        "snippet": line.strip()[:160],
                    }
                )
                if len(matches) >= max(1, int(max_matches)):
                    return {
                        "ok": True,
                        "query": q,
                        "files_scanned": files_scanned,
                        "count": len(matches),
                        "matches": matches,
                        "summary": f"Found {len(matches)} match(es) for '{q}' across local codebase.",
                    }

    return {
        "ok": True,
        "query": q,
        "files_scanned": files_scanned,
        "count": len(matches),
        "matches": matches,
        "summary": (
            f"Found {len(matches)} match(es) for '{q}' across {files_scanned} files."
            if matches
            else f"No code matches for '{q}' across {files_scanned} files."
        ),
    }
