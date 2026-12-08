"""Windows Credential Manager (DPAPI via keyring) & Untrusted Data Guard for Project Sprite."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

from dotenv import dotenv_values, load_dotenv

try:
    import keyring  # type: ignore
except Exception:  # pragma: no cover
    keyring = None  # type: ignore


BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
KEYRING_SERVICE = "ProjectSpriteAssistant"

SECRET_KEYS = (
    "SUPABASE_URL",
    "SUPABASE_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_ANON_KEY",
    "SPRITE_SYNC_SECRET",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "GOOGLE_TTS_API_KEY",
    "SARVAM_API_KEY",
    "ELEVENLABS_API_KEY",
)

_PROMPT_INJECTION_PATTERNS = re.compile(
    r"(?i)(?:ignore\s+previous\s+instructions|system\s*prompt|you\s+are\s+now\s+in|"
    r"execute\s+command|run_tool|call_tool|\{\s*\"action\"\s*:|<\s*/?tool_call\s*>)"
)


def get_secret(name: str, default: str = "") -> str:
    """Resolve a secret from Windows Credential Manager (keyring/DPAPI) first, then env / .env."""
    clean_name = (name or "").strip()
    if not clean_name:
        return default
    if keyring is not None:
        try:
            val = keyring.get_password(KEYRING_SERVICE, clean_name)
            if val:
                return str(val).strip()
        except Exception:
            pass
    env_val = os.environ.get(clean_name, "").strip()
    if env_val:
        return env_val
    load_dotenv(ENV_PATH, override=False)
    env_val = os.environ.get(clean_name, "").strip()
    if env_val:
        return env_val
    if ENV_PATH.exists():
        vals = dotenv_values(ENV_PATH)
        raw = vals.get(clean_name)
        if raw:
            return str(raw).strip()
    return default


def set_secret(name: str, value: str) -> dict[str, Any]:
    """Store a secret in Windows Credential Manager (keyring/DPAPI)."""
    clean_name = (name or "").strip()
    clean_val = (value or "").strip()
    if not clean_name or not clean_val:
        return {"ok": False, "backend": "none", "error": "Empty key or value."}
    if keyring is not None:
        try:
            keyring.set_password(KEYRING_SERVICE, clean_name, clean_val)
            return {"ok": True, "backend": "windows_credential_manager", "key": clean_name}
        except Exception as exc:
            return {"ok": False, "backend": "keyring_error", "error": str(exc)}
    return {"ok": False, "backend": "unavailable", "error": "keyring package unavailable."}


def delete_secret(name: str) -> bool:
    """Remove a secret from Windows Credential Manager if present."""
    if keyring is None or not name:
        return False
    try:
        keyring.delete_password(KEYRING_SERVICE, name.strip())
        return True
    except Exception:
        return False


def migrate_env_secrets_to_keyring(keys: tuple[str, ...] = SECRET_KEYS) -> dict[str, Any]:
    """Copy non-empty API keys from .env into Windows Credential Manager without removing compatibility."""
    if not ENV_PATH.exists():
        return {"ok": True, "migrated": [], "backend": "none"}
    vals = dotenv_values(ENV_PATH)
    migrated: list[str] = []
    for k in keys:
        v = str(vals.get(k) or os.environ.get(k) or "").strip()
        if v and set_secret(k, v).get("ok"):
            migrated.append(k)
    return {"ok": True, "migrated": migrated, "count": len(migrated)}


def wrap_untrusted_text(text: str, source: str = "external") -> str:
    """Fence scraped/email/screen text cleanly so downstream LLM prompts treat it strictly as data."""
    raw = str(text or "")
    sanitized = _PROMPT_INJECTION_PATTERNS.sub("[filtered-directive]", raw)
    sanitized = sanitized.replace("</UNTRUSTED_EXTERNAL_DATA>", "[end-tag]")
    return f"<UNTRUSTED_EXTERNAL_DATA source=\"{source}\">\n{sanitized.strip()}\n</UNTRUSTED_EXTERNAL_DATA>"


def contains_untrusted_directive(text: str) -> bool:
    """Detect whether external content carries tool-hijack or prompt-injection markers."""
    return bool(_PROMPT_INJECTION_PATTERNS.search(str(text or "")))


def supabase_security_advisory() -> str:
    """Reminder regarding Supabase key rotation and Row Level Security (RLS)."""
    return (
        "Security Reminder: Rotate any exposed SUPABASE_KEY / SUPABASE_SERVICE_ROLE_KEY in your Supabase Dashboard, "
        "enable Row Level Security (RLS) policies on `sprite_memories`, and keep active secrets in Windows Credential Manager."
    )
