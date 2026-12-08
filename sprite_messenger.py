"""Tone-Aware Message Composer & Multi-Channel Dispatcher (Gmail & WhatsApp + SpriteSafetyGate)."""

from __future__ import annotations

import json
import re
import threading
from typing import Any

from sprite_brain import call_ollama_fast, probe_ollama
from sprite_contacts import CONTACTS, SpriteContactBook, strip_relationship_prefix
from sprite_google_bridge import send_gmail_message
from sprite_safety import format_last_action_report, get_last_action_status
from sprite_whatsapp_bridge import send_whatsapp_message


_DRAFT_LOCK = threading.Lock()
_LAST_DRAFT: dict[str, Any] | None = None

_OFFICIAL_CUES = (
    "officially",
    "official mail",
    "official email",
    "official message",
    "official",
    "formally",
    "formal",
    "professional mail",
    "professional email",
    "professional",
    "business",
)
_FRIENDLY_CUES = (
    "friendly",
    "casually",
    "casual",
    "informal",
    "to my friend",
    "my friend",
    "close friend",
    "best friend",
    "friend",
    "bro",
    "anna",
    "sis",
    "in tenglish",
    "tenglish",
    "warmly",
)


def detect_tone(text: str, channel: str = "auto") -> tuple[str, bool]:
    """Return (tone, is_tenglish) across official | friendly | neutral."""
    low = (text or "").lower()
    is_tenglish = "tenglish" in low
    if any(k in low for k in _OFFICIAL_CUES):
        return "official", is_tenglish
    if any(k in low for k in _FRIENDLY_CUES):
        return "friendly", is_tenglish
    if "neutral" in low:
        return "neutral", is_tenglish
    if channel == "gmail":
        return "official", is_tenglish
    return "friendly", is_tenglish


def _fallback_draft(recipient_name: str, topic: str, channel: str, tone: str, is_tenglish: bool = False) -> tuple[str, str]:
    clean_name = (recipient_name or "there").strip()
    clean_topic = (topic or "checking in").strip().rstrip(".")
    low_topic = clean_topic.lower()

    if tone == "official":
        subj_core = clean_topic[:55].capitalize() if clean_topic else "Follow-up"
        subject = f"Regarding {subj_core}" if len(subj_core) < 42 else subj_core
        if channel == "gmail":
            body = (
                f"Dear {clean_name},\n\n"
                f"I hope you are doing well. I am writing to share an update regarding {clean_topic}. "
                f"Please let me know if you need any further details or have questions.\n\n"
                f"Best regards,\nSekhar"
            )
        else:
            body = (
                f"Hello {clean_name}, I wanted to reach out regarding {clean_topic}. "
                f"Please let me know when it would be convenient to connect."
            )
        return subject, body

    if tone == "neutral":
        subject = clean_topic[:55].capitalize() or "Message from Sprite"
        body = f"Hi {clean_name}, {clean_topic}."
        return subject, body

    # Friendly tone
    subject = f"Quick note: {clean_topic[:42]}"
    if is_tenglish:
        body = f"Hey {clean_name}! {clean_topic}, free ayinappudu ping cheyyi!"
    elif low_topic in ("hi", "hello", "hey", "hii", "helo"):
        body = f"Hey {clean_name}, hello! How is it going?"
    else:
        body = f"Hey {clean_name}, {clean_topic}!"
    return subject, body


def draft_message(
    recipient_name: str,
    topic: str,
    channel: str = "whatsapp",
    tone: str = "friendly",
    is_tenglish: bool = False,
    subject_hint: str = "",
    use_llm: bool = True,
) -> tuple[str, str]:
    """Draft tone-aligned email subject + body via sprite-fast (GPU 0), falling back deterministically if offline."""
    fb_subject, fb_body = _fallback_draft(recipient_name, topic, channel, tone, is_tenglish=is_tenglish)
    final_subj_fb = subject_hint.strip() or fb_subject

    if not use_llm:
        return final_subj_fb, fb_body

    # Short greetings on WhatsApp are crisp and natural without needing full LLM round-trip unless Tenglish/complex
    if channel == "whatsapp" and len(topic.split()) <= 2 and tone == "friendly" and not is_tenglish:
        return final_subj_fb, fb_body

    try:
        st = probe_ollama(timeout=0.5)
        if st.live and st.selected_model:
            tone_guide = {
                "official": "formal, polite, clear business-appropriate wording with proper greeting and closing",
                "friendly": "warm, casual, natural everyday wording" + (" in conversational Tenglish" if is_tenglish else ""),
                "neutral": "clear, polite, concise neutral wording",
            }.get(tone, "warm, clear wording")
            prompt = (
                f"/no_think\n"
                f"Draft a concise {tone} message for {channel} to '{recipient_name}' about: {topic}.\n"
                f"Style: {tone_guide}. Return ONLY raw JSON: {{\"subject\": \"...\", \"body\": \"...\"}}."
            )
            raw = call_ollama_fast(
                [
                    {"role": "system", "content": "/no_think\nYou are Sprite's message composer. Return valid JSON only."},
                    {"role": "user", "content": prompt},
                ],
                model=st.selected_model,
                temperature=0.25,
                timeout=8.0,
            )
            m = re.search(r"\{[\s\S]*\}", raw)
            if m:
                parsed = json.loads(m.group(0))
                body = str(parsed.get("body") or "").strip()
                subj = subject_hint.strip() or str(parsed.get("subject") or final_subj_fb).strip()
                if body:
                    return subj, body
    except Exception:
        pass
    return final_subj_fb, fb_body


def _clean_topic_words(topic: str) -> str:
    val = re.sub(r"^(?:saying|that|about|send|message|msg|txt|text|regarding)\s+", "", (topic or "").strip(), flags=re.IGNORECASE)
    return val.strip(" .:")


def parse_message_intent(raw_text: str, contact_book: SpriteContactBook = CONTACTS) -> dict[str, Any] | None:
    """Parse both formal and casual/natural WhatsApp & Gmail compose commands deterministically."""
    text = re.sub(r"\s+", " ", (raw_text or "").strip())
    if not text:
        return None

    # Strip optional conversational preambles ("please", "can you", "could you", "kindly")
    text = re.sub(
        r"^(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|kindly\s+)+",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()

    # Upfront confirmation cues ("confirm send a message to ...", "immediately send ...")
    upfront_confirmed = False
    m_up = re.match(
        r"^(?:confirm(?:ed)?(?:\s+and)?|go\s+ahead(?:\s+and)?|immediately|yes\s+confirm(?:\s+and)?)\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if m_up:
        upfront_confirmed = True
        text = m_up.group(1).strip()

    low = text.lower()
    if not text or re.match(r"^(?:tell\s+me\s+(?:a\s+story|about|the\s+|why|how|what)|tell\s+a\s+story)", low):
        return None

    # Check redraft requests on pending composition
    if any(k in low for k in ("make it more official", "make it formal", "more official", "more formal", "sound official")):
        return {"redraft_tone": "official"}
    if any(k in low for k in ("make it friendlier", "make it more friendly", "make it casual", "more friendly", "more casual")):
        return {"redraft_tone": "friendly"}

    channel = "auto"
    if any(w in low for w in ("whatsapp", "what's app", "whats app", "on wa", "in wa")):
        channel = "whatsapp"
    elif re.search(r"\b(?:gmail|email|e-mail|mail)\b", low):
        channel = "gmail"

    tone, is_tenglish = detect_tone(text, channel="gmail" if channel == "gmail" else "whatsapp")

    # Remove mid/end channel phrases ("on whatsapp", "in whatsapp", "via gmail") & inline tone adverbs
    cleaned = re.sub(
        r"\s*\b(?:on|in|via|through)\s+(?:whats\s*app|whatsapp|gmail|e-mail|email|mail)\b",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()

    lead_match = re.match(
        r"^(?:"
        r"(?:send|write|draft|compose|shoot|drop)\s+(?:an?\s+)?(?:(?:official|formal|professional|friendly|casual|neutral)\s+)?"
        r"(?:(?:whats\s*app|whatsapp|gmail|e-mail|email|mail|message|msg|text)\s+)?(?:to\s+)?"
        r"|reply\s+to\s+|tell\s+|message\s+(?:to\s+)?|msg\s+(?:to\s+)?|whatsapp\s+(?:to\s+)?|text\s+(?:to\s+)?|ping\s+(?:to\s+)?|email\s+(?:to\s+)?|mail\s+(?:to\s+)?|gmail\s+(?:to\s+)?"
        r")(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if not lead_match:
        return None

    rest = lead_match.group(1).strip()
    rest = strip_relationship_prefix(rest)
    rest = re.sub(r"\b(?:officially|formally|casually|friendly|informally)\b\s*", "", rest, flags=re.IGNORECASE).strip()

    recipient = ""
    topic = ""

    # Pass 1: Explicit delimiter ("about", "saying", "that", "regarding", "send", "with subject", "subject", ":", "->")
    m_delim = re.match(
        r"^(.+?)\s+(?:with\s+subject|subject|saying|that|about|regarding|send)\s+(.+)$",
        rest,
        flags=re.IGNORECASE,
    )
    if not m_delim:
        m_delim = re.match(r"^(.+?)\s*(?::|->)\s*(.+)$", rest)

    if m_delim:
        recipient = strip_relationship_prefix(m_delim.group(1).strip())
        topic = _clean_topic_words(m_delim.group(2))
    else:
        # Pass 2: Handle reversed "draft <msg> to <name>" if "to <name>" sits at the end
        m_rev = re.match(r"^(.+?)\s+to\s+(.+)$", rest, flags=re.IGNORECASE)
        if m_rev and len(m_rev.group(2).split()) <= 3:
            recipient = strip_relationship_prefix(m_rev.group(2).strip())
            topic = _clean_topic_words(m_rev.group(1))
        else:
            # Pass 3: No delimiter ("whatsapp manju hello", "text karthik hi")
            tokens = rest.split()
            if len(tokens) < 2:
                return None
            if len(tokens) >= 3 and contact_book.resolve_contact(f"{tokens[0]} {tokens[1]}"):
                recipient = strip_relationship_prefix(f"{tokens[0]} {tokens[1]}")
                topic = _clean_topic_words(" ".join(tokens[2:]))
            else:
                recipient = strip_relationship_prefix(tokens[0])
                topic = _clean_topic_words(" ".join(tokens[1:]))

    if not recipient or not topic:
        return None

    if channel == "auto":
        channel = "gmail" if "@" in recipient else "whatsapp"

    return {
        "recipient": recipient,
        "topic": topic,
        "channel": channel,
        "tone": tone,
        "is_tenglish": is_tenglish,
        "upfront_confirmed": upfront_confirmed,
    }


def compose_and_send_message(
    recipient: str,
    topic: str,
    channel: str = "auto",
    tone: str = "auto",
    subject: str = "",
    confirmed: bool = False,
    contact_book: SpriteContactBook = CONTACTS,
    dry_run: bool = False,
    use_llm: bool = True,
    is_tenglish: bool = False,
) -> dict[str, Any]:
    """Compose tone-aware Gmail or WhatsApp message, hold in SpriteSafetyGate unless confirmed."""
    global _LAST_DRAFT
    clean_rec = strip_relationship_prefix(recipient or "") or (recipient or "").strip()
    resolved = contact_book.resolve_contact(clean_rec)
    display_name = str(resolved.get("name") or clean_rec) if resolved else clean_rec

    chosen_channel = (channel or "auto").strip().lower()
    if chosen_channel == "auto":
        if "@" in clean_rec or (resolved and resolved.get("email") and not resolved.get("phone")):
            chosen_channel = "gmail"
        else:
            chosen_channel = "whatsapp"

    chosen_tone = (tone or "auto").strip().lower()
    if chosen_tone == "auto":
        chosen_tone = "official" if chosen_channel == "gmail" else "friendly"

    draft_subject, draft_body = draft_message(
        recipient_name=display_name,
        topic=topic,
        channel=chosen_channel,
        tone=chosen_tone,
        is_tenglish=is_tenglish,
        subject_hint=subject,
        use_llm=use_llm,
    )

    with _DRAFT_LOCK:
        _LAST_DRAFT = {
            "recipient": display_name,
            "raw_recipient": clean_rec,
            "topic": topic,
            "channel": chosen_channel,
            "tone": chosen_tone,
            "subject": draft_subject,
            "body": draft_body,
            "is_tenglish": is_tenglish,
            "dry_run": dry_run,
        }

    if chosen_channel == "gmail":
        target_to = str(resolved.get("email") or clean_rec) if (resolved and "@" not in clean_rec) else clean_rec
        send_res = send_gmail_message(
            to=target_to,
            subject=draft_subject,
            body=draft_body,
            confirmed=confirmed,
            dry_run=dry_run,
        )
        preview = (
            f"Drafted {chosen_tone} Gmail to {target_to} | Subject: '{draft_subject}' | Body: \"{draft_body}\". "
            f"{send_res.get('message', '')}"
        )
    else:
        send_res = send_whatsapp_message(
            recipient=display_name,
            text=draft_body,
            confirmed=confirmed,
            contact_book=contact_book,
            dry_run=dry_run,
        )
        preview = (
            f"Drafted {chosen_tone} WhatsApp message to {display_name}: \"{draft_body}\". "
            f"{send_res.get('message', '')}"
        )

    return {
        "ok": True,
        "recipient": display_name,
        "phone": str(resolved.get("phone", "")) if resolved else "",
        "email": str(resolved.get("email", "")) if resolved else "",
        "channel": chosen_channel,
        "tone": chosen_tone,
        "subject": draft_subject,
        "body": draft_body,
        "pending_confirmation": bool(send_res.get("pending_confirmation", False)),
        "action_id": send_res.get("action_id", ""),
        "message": preview,
    }


def redraft_last_message(new_tone: str, contact_book: SpriteContactBook = CONTACTS, use_llm: bool = True) -> dict[str, Any] | None:
    """Re-draft the most recently composed pending message in a new tone ('official' | 'friendly')."""
    with _DRAFT_LOCK:
        last = dict(_LAST_DRAFT) if _LAST_DRAFT else None
    if not last:
        return None
    return compose_and_send_message(
        recipient=last["raw_recipient"],
        topic=last["topic"],
        channel=last["channel"],
        tone=new_tone,
        subject="",
        confirmed=False,
        contact_book=contact_book,
        dry_run=bool(last.get("dry_run", False)),
        use_llm=use_llm,
        is_tenglish=bool(last.get("is_tenglish", False)),
    )


def get_messenger_last_action() -> dict[str, Any] | None:
    """Expose latest messaging/send status tracked via SpriteSafetyGate."""
    return get_last_action_status()


def describe_last_message_status() -> str:
    """Human-friendly spoken report for 'did you send it or not?' queries."""
    return format_last_action_report()
