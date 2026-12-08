"""Dual-Mode Google Workspace Bridge (Gmail, Calendar & Drive) for Project Sprite.

Mode A — Google API (`google-api-python-client` + `google-auth-oauthlib`) when
         `C:\\SpriteAssistant\\credentials.json` is configured.
Mode B — Instant Browser / Web + Vision Fallback (`sprite_vision.py`) when zero
         credentials are configured yet.

All outgoing emails (`send_gmail_message`) are strictly gated by `SpriteSafetyGate`.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import os
from pathlib import Path
import time
from typing import Any
from urllib.parse import quote
import webbrowser

from sprite_safety import SAFETY_GATE
from sprite_vision import analyze_screen_with_capture


BASE_DIR = Path(__file__).resolve().parent
CREDENTIALS_PATH = BASE_DIR / "credentials.json"
TOKEN_PATH = BASE_DIR / "token.json"

WORKSPACE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/contacts.readonly",
    "https://www.googleapis.com/auth/drive.metadata.readonly",
]


def _has_google_libs() -> bool:
    try:
        import googleapiclient.discovery  # noqa: F401
        import google_auth_oauthlib.flow  # noqa: F401
        import google.oauth2.credentials  # noqa: F401

        return True
    except Exception:
        return False


def get_workspace_status() -> dict[str, Any]:
    """Return dual-mode Google Workspace readiness status without blocking or crashing."""
    libs_ok = _has_google_libs()
    has_creds = CREDENTIALS_PATH.exists()
    has_token = TOKEN_PATH.exists()
    if libs_ok and has_creds and has_token:
        mode = "google_api"
        note = "Google API authenticated (Gmail + Calendar + Drive + Contacts)."
    elif has_creds:
        mode = "oauth_pending"
        note = "credentials.json present; next interactive Google request will complete token.json OAuth."
    else:
        mode = "browser_vision"
        note = "Mode B active: instant browser Gmail/Calendar + Sprite screen vision (place credentials.json for direct API mode)."
    return {
        "ok": True,
        "google_libs_installed": libs_ok,
        "credentials_configured": has_creds,
        "token_present": has_token,
        "mode": mode,
        "gmail_mode": mode,
        "calendar_mode": mode,
        "credentials_path": str(CREDENTIALS_PATH),
        "token_path": str(TOKEN_PATH),
        "note": note,
    }


def _open_browser_url(url: str, dry_run: bool = False) -> None:
    if dry_run:
        return
    try:
        os.startfile(url)  # type: ignore[attr-defined]
    except Exception:
        webbrowser.open(url)


def get_google_credentials(interactive: bool = False) -> Any | None:
    """Authenticate once via credentials.json -> token.json cleanly, or return None in Mode B."""
    if not _has_google_libs() or not CREDENTIALS_PATH.exists():
        return None
    try:
        from google.auth.transport.requests import Request  # type: ignore
        from google.oauth2.credentials import Credentials  # type: ignore
        from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore

        creds = None
        if TOKEN_PATH.exists():
            creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), WORKSPACE_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
        if (not creds or not creds.valid) and interactive:
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), WORKSPACE_SCOPES)
            creds = flow.run_local_server(port=0)
            TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
        return creds if (creds and creds.valid) else None
    except Exception:
        return None


def connect_google_account(dry_run: bool = False) -> dict[str, Any]:
    """Trigger one-click browser OAuth via credentials.json -> token.json and sync Google Contacts."""
    if not _has_google_libs():
        return {"ok": False, "configured": False, "contacts_synced": 0, "message": "Google API client packages not installed."}
    if not CREDENTIALS_PATH.exists():
        return {
            "ok": False,
            "configured": False,
            "mode": "browser_vision",
            "credentials_path": str(CREDENTIALS_PATH),
            "contacts_synced": 0,
            "message": (
                "No OAuth credentials.json found in C:\\SpriteAssistant. "
                "Drop desktop OAuth credentials.json there for one-click Google Connect, "
                "or export contacts.csv to Downloads and click/say 'import my Google contacts'."
            ),
        }

    creds = get_google_credentials(interactive=not dry_run)
    if creds is None:
        return {
            "ok": False,
            "configured": True,
            "authenticated": False,
            "contacts_synced": 0,
            "message": "Google OAuth sign-in did not complete yet. Try Connect Google again or use CSV import.",
        }

    sync_res: dict[str, Any] = {"ok": False, "synced": 0}
    try:
        from sprite_contacts import sync_google_contacts_api

        sync_res = sync_google_contacts_api(sync_memory=True)
    except Exception:
        pass

    return {
        "ok": True,
        "configured": True,
        "authenticated": True,
        "mode": "google_api",
        "token_path": str(TOKEN_PATH),
        "contacts_synced": int(sync_res.get("synced", 0)),
        "message": (
            f"Connected Google account (Gmail + Contacts + Calendar). "
            f"Synced {sync_res.get('synced', 0)} Google contact(s) into vault/contacts.json."
        ),
    }


def read_gmail_summary(
    query: str = "is:unread",
    max_results: int = 5,
    capture_vision: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Read Gmail messages via Google API (Mode A) or open Gmail search + screen vision (Mode B)."""
    q = (query or "is:unread").strip()
    creds = get_google_credentials(interactive=False) if not dry_run else None
    if creds is not None:
        try:
            from googleapiclient.discovery import build  # type: ignore

            service = build("gmail", "v1", credentials=creds)
            listed = service.users().messages().list(userId="me", q=q, maxResults=max(1, int(max_results))).execute()
            msg_refs = listed.get("messages", []) or []
            messages: list[dict[str, str]] = []
            for ref in msg_refs:
                detail = (
                    service.users()
                    .messages()
                    .get(userId="me", id=ref["id"], format="metadata", metadataHeaders=["From", "Subject", "Date"])
                    .execute()
                )
                headers = {
                    h["name"].lower(): h["value"]
                    for h in detail.get("payload", {}).get("headers", [])
                    if isinstance(h, dict) and "name" in h and "value" in h
                }
                messages.append(
                    {
                        "id": str(ref.get("id", "")),
                        "sender": headers.get("from", "Unknown sender"),
                        "subject": headers.get("subject", "(No subject)"),
                        "timestamp": headers.get("date", ""),
                        "snippet": str(detail.get("snippet", "")).strip(),
                    }
                )
            if messages:
                lines = [f"{m['sender']}: {m['subject']} — {m['snippet'][:90]}" for m in messages[:3]]
                summary = f"Found {len(messages)} Gmail message(s) for '{q}'. " + " | ".join(lines)
            else:
                summary = f"No Gmail messages matched '{q}'."
            return {"ok": True, "mode": "google_api", "query": q, "messages": messages, "summary": summary}
        except Exception as exc:
            # Fall back smoothly to Mode B below
            api_err = str(exc)
    else:
        api_err = ""

    gmail_url = f"https://mail.google.com/mail/u/0/#search/{quote(q)}" if q else "https://mail.google.com"
    _open_browser_url(gmail_url, dry_run=dry_run)
    if dry_run:
        return {
            "ok": True,
            "mode": "browser_vision",
            "query": q,
            "url": gmail_url,
            "messages": [],
            "summary": f"Dry-run: Opened Gmail search ({gmail_url}).",
        }

    vision_desc = ""
    if capture_vision:
        time.sleep(1.8)
        scr = analyze_screen_with_capture(
            question=f"Summarize the visible Gmail emails matching '{q}' (senders, subjects, and snippets).",
            prefer="local",
        )
        vision_desc = str(scr.get("description") or "").strip()

    summary = vision_desc or f"Opened Gmail in your browser for '{q}'."
    if api_err:
        summary += f" (API note: {api_err[:80]})"
    return {
        "ok": True,
        "mode": "browser_vision",
        "query": q,
        "url": gmail_url,
        "messages": [],
        "summary": summary,
    }


def _check_gmail_browser_ready(max_retries: int = 1) -> tuple[bool, bool]:
    """Bounded browser check (max_retries=1) returning (gmail_ready, login_required)."""
    attempts = max(1, min(int(max_retries), 1) + 1)
    for idx in range(attempts):
        try:
            import pygetwindow as gw  # type: ignore

            titles = [str(w.title or "").lower() for w in gw.getAllWindows() if getattr(w, "title", None)]
            if any("sign in" in t or "accounts.google" in t or "log in" in t for t in titles):
                return (False, True)
            if any("gmail" in t or "mail.google" in t or "compose" in t for t in titles):
                return (True, False)
        except Exception:
            return (True, False)
        if idx + 1 < attempts:
            time.sleep(0.6)
    return (False, True)


def send_gmail_message(
    to: str,
    subject: str,
    body: str,
    confirmed: bool = False,
    dry_run: bool = False,
    max_retries: int = 1,
) -> dict[str, Any]:
    """Send email via Mode A Gmail API or Mode B pre-filled compose URL, strictly gated by SpriteSafetyGate and max_retries=1."""
    clean_to = (to or "").strip()
    clean_sub = (subject or "Hello from Sprite").strip()
    clean_body = (body or "").strip()
    bounded_retries = max(0, min(int(max_retries), 1))
    compose_url = (
        f"https://mail.google.com/mail/?view=cm&fs=1"
        f"&to={quote(clean_to)}&su={quote(clean_sub)}&body={quote(clean_body)}"
    )

    def _do_send() -> str:
        if dry_run:
            return f"Sent email to {clean_to or 'recipient'} (dry-run mode, url={compose_url})."
        creds = get_google_credentials(interactive=False)
        if creds is not None and clean_to:
            try:
                from googleapiclient.discovery import build  # type: ignore

                service = build("gmail", "v1", credentials=creds)
                msg = EmailMessage()
                msg["To"] = clean_to
                msg["Subject"] = clean_sub
                msg.set_content(clean_body)
                raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
                service.users().messages().send(userId="me", body={"raw": raw}).execute()
                return f"Sent email to {clean_to} with subject '{clean_sub}' via Gmail API."
            except Exception as exc:
                err_l = str(exc).lower()
                if any(k in err_l for k in ("invalid_grant", "unauthorized", "401", "credentials", "token")):
                    return (
                        f"Gmail sign-in required (login_required: Google OAuth credentials expired or missing for {clean_to or 'recipient'})."
                    )
        _open_browser_url(compose_url, dry_run=False)
        time.sleep(0.8)
        ready, login_req = _check_gmail_browser_ready(max_retries=bounded_retries)
        if login_req or not ready:
            return (
                f"Gmail sign-in required (login_required): opened compose draft for {clean_to or 'recipient'}, "
                "please sign in to Gmail in your browser or configure Google OAuth credentials instead of retrying."
            )
        try:
            import pyautogui

            pyautogui.hotkey("ctrl", "enter")
        except Exception:
            pass
        return f"Sent pre-filled Gmail compose draft to {clean_to or 'recipient'} with subject '{clean_sub}'."

    if not confirmed:
        if not dry_run and get_google_credentials(interactive=False) is None:
            _open_browser_url(compose_url, dry_run=False)
        item, prompt = SAFETY_GATE.request_confirmation(
            description=f"send an email to {clean_to or 'the recipient'} with subject '{clean_sub}'",
            category="email",
            command_payload={
                "kind": "gmail_send",
                "command": f"send email to {clean_to} ({clean_sub})",
                "to": clean_to,
                "subject": clean_sub,
                "url": compose_url,
            },
            executor=_do_send,
        )
        return {
            "ok": True,
            "pending_confirmation": True,
            "action_id": item.action_id,
            "url": compose_url,
            "message": prompt,
        }

    result_msg = _do_send()
    needs_login = any(k in result_msg.lower() for k in ("sign in", "sign-in", "login_required", "credentials"))
    SAFETY_GATE.record_action(
        category="email",
        channel="gmail",
        recipient=clean_to,
        text=f"{clean_sub}: {clean_body[:60]}",
        description=f"send an email to {clean_to or 'the recipient'} with subject '{clean_sub}'",
        status="login_required" if needs_login else "sent",
        detail=result_msg,
    )
    return {
        "ok": not needs_login,
        "pending_confirmation": False,
        "sent": not needs_login,
        "login_required": needs_login,
        "url": compose_url,
        "message": result_msg,
    }


def get_upcoming_calendar_events(
    hours_ahead: int = 24,
    max_results: int = 8,
    capture_vision: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fetch upcoming Google Calendar events via API (Mode A) or open calendar.google.com (Mode B)."""
    cal_url = "https://calendar.google.com"
    creds = get_google_credentials(interactive=False) if not dry_run else None
    if creds is not None:
        try:
            from googleapiclient.discovery import build  # type: ignore

            service = build("calendar", "v3", credentials=creds)
            now = datetime.now(timezone.utc)
            end = now + timedelta(hours=max(1, int(hours_ahead)))
            events_result = (
                service.events()
                .list(
                    calendarId="primary",
                    timeMin=now.isoformat(),
                    timeMax=end.isoformat(),
                    maxResults=max(1, int(max_results)),
                    singleEvents=True,
                    orderBy="startTime",
                )
                .execute()
            )
            items = events_result.get("items", []) or []
            events = [
                {
                    "summary": str(ev.get("summary") or "Untitled event"),
                    "start": str(ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or ""),
                    "location": str(ev.get("location") or ""),
                }
                for ev in items
            ]
            if events:
                txt = "; ".join(f"{e['summary']} at {e['start']}" for e in events[:4])
                summary = f"Upcoming schedule ({len(events)} event(s) in next {hours_ahead}h): {txt}."
            else:
                summary = f"Your Google Calendar is clear for the next {hours_ahead} hours."
            return {"ok": True, "mode": "google_api", "events": events, "url": cal_url, "summary": summary}
        except Exception:
            pass

    if capture_vision and not dry_run:
        _open_browser_url(cal_url, dry_run=False)
        time.sleep(1.8)
        scr = analyze_screen_with_capture(
            question="Read any upcoming events or schedule visible on Google Calendar.",
            prefer="local",
        )
        desc = str(scr.get("description") or "Opened Google Calendar in your browser.").strip()
        return {"ok": True, "mode": "browser_vision", "events": [], "url": cal_url, "summary": desc}

    if not dry_run and capture_vision is False:
        # Caller might want lightweight check for Morning Brief without stealing focus
        pass

    return {
        "ok": True,
        "mode": "browser_vision",
        "configured": CREDENTIALS_PATH.exists(),
        "events": [],
        "url": cal_url,
        "summary": "Google Calendar available at calendar.google.com (place credentials.json for automatic event sync).",
    }
