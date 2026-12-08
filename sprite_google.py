"""Optional Google Workspace OAuth Helper for Project Sprite.

Checks `C:\\SpriteAssistant\\credentials.json` and `token.json` gracefully without
crashing when OAuth credentials have not been added yet.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parent
CREDENTIALS_PATH = BASE_DIR / "credentials.json"
TOKEN_PATH = BASE_DIR / "token.json"

SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
]


def google_oauth_status() -> dict[str, Any]:
    """Return current Google OAuth readiness without raising if files are absent."""
    has_creds = CREDENTIALS_PATH.exists()
    has_token = TOKEN_PATH.exists()
    note = (
        "Google OAuth ready."
        if (has_creds and has_token)
        else "Optional: place OAuth desktop credentials.json in C:\\SpriteAssistant to enable Google Calendar/Gmail sync."
    )
    return {
        "configured": has_creds,
        "authenticated": has_creds and has_token,
        "credentials_path": str(CREDENTIALS_PATH),
        "token_path": str(TOKEN_PATH),
        "note": note,
    }


def fetch_upcoming_events_stub(max_results: int = 5) -> dict[str, Any]:
    """Return upcoming Google Calendar events if OAuth token is configured, else helpful status."""
    status = google_oauth_status()
    if not status["authenticated"]:
        return {"ok": False, "events": [], **status}
    try:
        from google.oauth2.credentials import Credentials  # type: ignore
        from googleapiclient.discovery import build  # type: ignore

        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
        service = build("calendar", "v3", credentials=creds)
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        events_result = (
            service.events()
            .list(calendarId="primary", timeMin=now, maxResults=max_results, singleEvents=True, orderBy="startTime")
            .execute()
        )
        items = events_result.get("items", [])
        return {
            "ok": True,
            "events": [
                {"summary": e.get("summary", "Busy"), "start": e.get("start", {}).get("dateTime") or e.get("start", {}).get("date")}
                for e in items
            ],
        }
    except Exception as exc:
        return {"ok": False, "events": [], "error": str(exc), **status}
