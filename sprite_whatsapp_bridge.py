"""WhatsApp Desktop & Web Bridge with SpriteSafetyGate Confirmation & Screen Vision."""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any
from urllib.parse import quote
import webbrowser
import winreg

from sprite_contacts import CONTACTS, SpriteContactBook, normalize_phone, strip_relationship_prefix
from sprite_navigator import SpriteNavigator
from sprite_pro_tools import write_clipboard_text
from sprite_safety import SAFETY_GATE
from sprite_vision import analyze_screen_with_capture


WHATSAPP_WEB_URL = "https://web.whatsapp.com"
_NAV = SpriteNavigator()
_WA_LOCK = threading.Lock()
_WA_DRAFT_STATE: dict[str, Any] = {}
_WA_SENT_GUARD: dict[str, float] = {}


def _has_whatsapp_desktop() -> bool:
    """Detect whether WhatsApp Desktop Windows app (whatsapp: URI or Start Menu) is registered."""
    for hive, subkey in (
        (winreg.HKEY_CLASSES_ROOT, r"whatsapp\shell\open\command"),
        (winreg.HKEY_CURRENT_USER, r"Software\Classes\whatsapp\shell\open\command"),
    ):
        try:
            with winreg.OpenKey(hive, subkey):
                return True
        except OSError:
            continue
    try:
        idx = _NAV._get_start_menu_index()
        return any("whatsapp" in k for k in idx)
    except Exception:
        return False


def whatsapp_status(contact_book: SpriteContactBook = CONTACTS) -> dict[str, Any]:
    desktop = _has_whatsapp_desktop()
    return {
        "ok": True,
        "desktop_installed": desktop,
        "mode": "desktop" if desktop else "web",
        "web_url": WHATSAPP_WEB_URL,
        "contacts_count": len(contact_book.list_contacts()),
        "note": (
            "WhatsApp Desktop + WhatsApp Web + SpriteSafetyGate ready."
            if desktop
            else "WhatsApp Web + SpriteSafetyGate ready."
        ),
    }


def open_whatsapp(dry_run: bool = False) -> dict[str, Any]:
    """Launch/focus WhatsApp Desktop if installed, else open WhatsApp Web (< 150 ms)."""
    desktop = _has_whatsapp_desktop()
    if dry_run:
        target = "whatsapp:" if desktop else WHATSAPP_WEB_URL
        return {"ok": True, "mode": "desktop" if desktop else "web", "target": target, "message": f"Dry-run: Opening WhatsApp ({target})."}

    if desktop:
        focused = _NAV.focus_window("WhatsApp", allow_uia=False)
        if focused:
            return {"ok": True, "mode": "desktop", "target": "WhatsApp", "message": focused}
        try:
            os.startfile("whatsapp:")  # type: ignore[attr-defined]
            return {"ok": True, "mode": "desktop", "target": "whatsapp:", "message": "Opened WhatsApp Desktop."}
        except Exception:
            pass

    try:
        os.startfile(WHATSAPP_WEB_URL)  # type: ignore[attr-defined]
    except Exception:
        webbrowser.open(WHATSAPP_WEB_URL)
    return {"ok": True, "mode": "web", "target": WHATSAPP_WEB_URL, "message": "Opened WhatsApp Web."}


def build_whatsapp_url(phone: str = "", text: str = "", prefer_desktop: bool | None = None) -> str:
    """Build whatsapp://send or https://web.whatsapp.com/send URL cleanly."""
    digits = re.sub(r"\D", "", phone or "")
    use_desktop = _has_whatsapp_desktop() if prefer_desktop is None else prefer_desktop
    params = []
    if digits:
        params.append(f"phone={digits}")
    if text:
        params.append(f"text={quote(text)}")
    qs = "&".join(params)
    if use_desktop:
        return f"whatsapp://send?{qs}" if qs else "whatsapp:"
    return f"{WHATSAPP_WEB_URL}/send?{qs}" if qs else WHATSAPP_WEB_URL


def send_whatsapp_message(
    recipient: str,
    text: str,
    confirmed: bool = False,
    prefer_desktop: bool | None = None,
    contact_book: SpriteContactBook = CONTACTS,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Resolve recipient name/phone and send WhatsApp message behind SpriteSafetyGate."""
    raw_rec = strip_relationship_prefix(recipient or "") or (recipient or "").strip()
    clean_text = (text or "").strip()
    resolved = contact_book.resolve_contact(raw_rec)
    phone = ""
    display_name = raw_rec or "contact"
    if resolved:
        display_name = str(resolved.get("name") or display_name)
        phone = str(resolved.get("phone") or "")
    elif re.search(r"\d{7,}", raw_rec):
        phone = normalize_phone(raw_rec)

    target_url = build_whatsapp_url(phone=phone, text=clean_text, prefer_desktop=prefer_desktop)
    sig_key = f"{display_name.lower()}::{clean_text}"

    def _window_looks_logged_out() -> bool:
        try:
            import pygetwindow as gw

            win = gw.getActiveWindow()
            title = str(win.title).lower() if win and win.title else ""
            return any(k in title for k in ("qr", "link a device", "sign in", "log in"))
        except Exception:
            return False

    def _focus_whatsapp_once(max_retries: int = 1) -> bool:
        for _attempt in range(max_retries + 1):
            focused = _NAV.focus_window("WhatsApp", allow_uia=False)
            if focused:
                return True
            if _attempt < max_retries:
                time.sleep(0.25)
        return False

    def _do_send() -> str:
        now_m = time.monotonic()
        with _WA_LOCK:
            last_sent = float(_WA_SENT_GUARD.get(sig_key, 0.0))
            if (now_m - last_sent) < 8.0:
                return f"Already sent '{clean_text}' to {display_name} on WhatsApp (duplicate-loop guard stopped re-open)."
            draft_meta = dict(_WA_DRAFT_STATE)

        if dry_run:
            with _WA_LOCK:
                _WA_SENT_GUARD[sig_key] = time.monotonic()
            if phone:
                return f"Sent WhatsApp message to {display_name} ({phone}): '{clean_text}' (dry-run, url={target_url})."
            return (
                f"Pressed Enter to send '{clean_text}' to {display_name} in WhatsApp (dry-run). "
                f"Say 'Sprite, save {display_name}'s number as +91...' for direct URI sends."
            )

        already_opened = (
            draft_meta.get("sig") == sig_key
            and (now_m - float(draft_meta.get("ts", 0.0))) < 55.0
        )

        # Single bounded send attempt (no infinite reopen loop)
        if not already_opened or not _focus_whatsapp_once():
            if phone:
                try:
                    os.startfile(target_url)  # type: ignore[attr-defined]
                    time.sleep(0.95)
                except Exception:
                    webbrowser.open(build_whatsapp_url(phone=phone, text=clean_text, prefer_desktop=False))
                    time.sleep(1.0)
            else:
                open_whatsapp(dry_run=False)
                time.sleep(0.6)
                _focus_whatsapp_once()

        if _window_looks_logged_out():
            return f"WhatsApp login required (scan QR in WhatsApp) before sending to {display_name}."

        try:
            import pyautogui

            if not already_opened and not phone:
                _NAV.type_text(clean_text, press_enter=False)
                time.sleep(0.15)
            pyautogui.press("enter")
            with _WA_LOCK:
                _WA_SENT_GUARD[sig_key] = time.monotonic()
                _WA_DRAFT_STATE.clear()
            who = f"{display_name} ({phone})" if phone else display_name
            return f"Sent '{clean_text}' to {who} on WhatsApp."
        except Exception as exc:
            res = open_whatsapp(dry_run=False)
            return f"{res['message']} Draft '{clean_text}' copied to clipboard ({exc})."

    if not confirmed:
        # In live mode, focus/open target chat ONCE and paste text cleanly without pressing Enter yet
        if not dry_run:
            with _WA_LOCK:
                same_pending = (
                    _WA_DRAFT_STATE.get("sig") == sig_key
                    and (time.monotonic() - float(_WA_DRAFT_STATE.get("ts", 0.0))) < 45.0
                )
            if not same_pending:
                try:
                    write_clipboard_text(clean_text)
                    if phone:
                        os.startfile(target_url)  # type: ignore[attr-defined]
                    else:
                        open_whatsapp(dry_run=False)
                        time.sleep(0.45)
                        _focus_whatsapp_once()
                        _NAV.type_text(clean_text, press_enter=False)
                    with _WA_LOCK:
                        _WA_DRAFT_STATE.update({"sig": sig_key, "ts": time.monotonic(), "url": target_url})
                except Exception:
                    pass
        item, prompt = SAFETY_GATE.request_confirmation(
            description=f"send '{clean_text}' to {display_name} on WhatsApp",
            category="whatsapp",
            command_payload={
                "kind": "whatsapp_send",
                "command": f"send whatsapp to {display_name}: {clean_text}",
                "recipient": display_name,
                "phone": phone,
                "text": clean_text,
                "url": target_url,
            },
            executor=_do_send,
        )
        return {
            "ok": True,
            "pending_confirmation": True,
            "action_id": item.action_id,
            "recipient": display_name,
            "phone": phone,
            "url": target_url,
            "message": prompt,
        }

    msg = _do_send()
    SAFETY_GATE.record_action(
        category="whatsapp",
        channel="whatsapp",
        recipient=display_name,
        text=clean_text,
        description=f"send '{clean_text}' to {display_name} on WhatsApp",
        status="login_required" if any(k in msg.lower() for k in ("scan qr", "sign in", "login")) else "sent",
        detail=msg,
    )
    return {
        "ok": True,
        "pending_confirmation": False,
        "sent": True,
        "recipient": display_name,
        "phone": phone,
        "url": target_url,
        "message": msg,
    }


def read_whatsapp_unread(capture_vision: bool = True, dry_run: bool = False) -> dict[str, Any]:
    """Bring WhatsApp forward and read unread messages on screen via sprite_vision."""
    open_res = open_whatsapp(dry_run=dry_run)
    if dry_run or not capture_vision:
        return {**open_res, "summary": open_res["message"]}
    time.sleep(1.5)
    scr = analyze_screen_with_capture(
        question="Look at WhatsApp on screen and summarize unread chats, sender names, and latest message snippets clearly.",
        prefer="local",
    )
    summary = str(scr.get("description") or open_res["message"]).strip()
    return {
        "ok": True,
        "mode": open_res.get("mode", "desktop"),
        "screenshot_b64": scr.get("screenshot_b64", ""),
        "summary": summary,
    }
