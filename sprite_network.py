"""Hybrid Connectivity Monitor (15s Cached Non-Blocking Probe) & LOCAL_ONLY Privacy Toggle for Project Sprite."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any, Callable


BASE_DIR = Path(__file__).resolve().parent
PRIVACY_STATE_FILE = BASE_DIR / "vault" / "privacy_mode.json"

_LOCK = threading.Lock()
_CACHE_TTL_SEC = 15.0
_CACHED_ONLINE: bool | None = None
_CACHED_AT_MONO: float = 0.0
_ONLINE_PROBE_OVERRIDE: Callable[[], bool] | None = None
_LOCAL_ONLY_MODE: bool = False


def _load_initial_privacy_flag() -> bool:
    env_flag = os.environ.get("SPRITE_LOCAL_ONLY", "").strip().lower()
    if env_flag in ("1", "true", "yes", "on"):
        return True
    if PRIVACY_STATE_FILE.exists():
        try:
            data = json.loads(PRIVACY_STATE_FILE.read_text(encoding="utf-8", errors="ignore"))
            return bool(data.get("local_only", False))
        except Exception:
            pass
    return False


_LOCAL_ONLY_MODE = _load_initial_privacy_flag()


def _default_socket_probe() -> bool:
    """Fast non-stalling TCP/DNS connectivity check (<= 0.6s timeout)."""
    for host, port in (("1.1.1.1", 53), ("8.8.8.8", 53), ("dns.google", 443)):
        try:
            with socket.create_connection((host, port), timeout=0.6):
                return True
        except OSError:
            continue
    return False


def set_probe_override(fn: Callable[[], bool] | None) -> None:
    """Test hook allowing deterministic online/offline probe simulation without waiting 15s."""
    global _ONLINE_PROBE_OVERRIDE, _CACHED_ONLINE, _CACHED_AT_MONO
    with _LOCK:
        _ONLINE_PROBE_OVERRIDE = fn
        _CACHED_ONLINE = None
        _CACHED_AT_MONO = 0.0


def is_local_only_mode() -> bool:
    """Return True when manual LOCAL_ONLY_MODE privacy lock is enabled."""
    with _LOCK:
        return bool(_LOCAL_ONLY_MODE)


def set_local_only_mode(enabled: bool, persist: bool = True) -> dict[str, Any]:
    """Toggle manual LOCAL_ONLY_MODE privacy lock cleanly."""
    global _LOCAL_ONLY_MODE
    val = bool(enabled)
    with _LOCK:
        _LOCAL_ONLY_MODE = val
    os.environ["SPRITE_LOCAL_ONLY"] = "1" if val else "0"
    if persist:
        try:
            PRIVACY_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            PRIVACY_STATE_FILE.write_text(json.dumps({"local_only": val}, indent=2), encoding="utf-8")
        except Exception:
            pass
    info = get_network_status()
    info["message"] = (
        "LOCAL-ONLY LOCKED enabled: blocking all outbound cloud/API calls and using GPU 0 Ollama + offline voice."
        if val
        else f"Hybrid mode active ({info['badge']})."
    )
    return info


def is_online(force_refresh: bool = False) -> bool:
    """Check internet availability via 15s-cached non-blocking probe (returns False immediately if uncached probe fails)."""
    global _CACHED_ONLINE, _CACHED_AT_MONO
    now = time.monotonic()
    with _LOCK:
        probe_fn = _ONLINE_PROBE_OVERRIDE
        if not force_refresh and _CACHED_ONLINE is not None and (now - _CACHED_AT_MONO) < _CACHE_TTL_SEC:
            return _CACHED_ONLINE

    res = bool(probe_fn()) if probe_fn is not None else _default_socket_probe()
    with _LOCK:
        _CACHED_ONLINE = res
        _CACHED_AT_MONO = time.monotonic()
    return res


def allow_outbound_cloud() -> bool:
    """Return True ONLY when both online AND manual LOCAL_ONLY_MODE is off."""
    return (not is_local_only_mode()) and is_online()


def get_network_status(force_refresh: bool = False) -> dict[str, Any]:
    """Return structured connectivity & privacy state for TUI badge and CLI."""
    local_only = is_local_only_mode()
    online = False if local_only else is_online(force_refresh=force_refresh)
    if local_only:
        badge = "LOCAL-ONLY LOCKED"
    elif online:
        badge = "HYBRID ONLINE"
    else:
        badge = "OFFLINE FALLBACK"
    return {
        "ok": True,
        "local_only": local_only,
        "online": online,
        "allow_cloud": (not local_only) and online,
        "badge": badge,
        "cache_ttl_sec": _CACHE_TTL_SEC,
    }
