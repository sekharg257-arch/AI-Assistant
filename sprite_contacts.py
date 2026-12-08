"""Local Contact Book (`vault/contacts.json`), Google Contacts CSV Importer & People API Sync."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import difflib
import json
import os
from pathlib import Path
import re
import threading
from typing import Any

from sprite_entity_memory import ENTITY_MEMORY


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONTACTS_PATH = BASE_DIR / "vault" / "contacts.json"
DEFAULT_INBOX_DIR = BASE_DIR / "vault" / "inbox"

_REL_PREFIX_RE = re.compile(
    r"^(?:my\s+close\s+friend|my\s+best\s+friend|my\s+friend|friend|bro|anna|sis|mr\.?|mrs\.?|ms\.?|dr\.?)\s+",
    re.IGNORECASE,
)


def strip_relationship_prefix(name_or_query: str) -> str:
    """Strip casual relationship prefixes like 'my friend ', 'bro ', 'anna ', 'sis '."""
    val = re.sub(r"\s+", " ", (name_or_query or "").strip())
    while True:
        nxt = _REL_PREFIX_RE.sub("", val).strip()
        if nxt == val or not nxt:
            break
        val = nxt
    return val


def normalize_phone(raw: str) -> str:
    """Normalize phone number, handling ':::' multi-values and +91 for 10-digit Indian numbers."""
    text = (raw or "").strip()
    if not text:
        return ""
    if ":::" in text:
        candidates = [normalize_phone(part) for part in text.split(":::") if part.strip()]
        for c in candidates:
            if c:
                return c
        return ""

    cleaned = re.sub(r"[^\d+]", "", text)
    if not cleaned:
        return ""
    if cleaned.startswith("+"):
        return cleaned
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    if len(digits) == 10:
        return f"+91{digits}"
    if digits.startswith("91") and len(digits) == 12:
        return f"+{digits}"
    return f"+{digits}" if digits else ""


def _split_first_value(raw: str) -> str:
    if not raw:
        return ""
    for part in str(raw).split(":::"):
        cleaned = part.strip()
        if cleaned:
            return cleaned
    return ""


def _find_latest_contacts_csv() -> Path | None:
    """Locate the newest contacts*.csv across Downloads or vault/inbox."""
    user_profile = Path(os.environ.get("USERPROFILE", str(Path.home())))
    search_dirs = [
        user_profile / "Downloads",
        user_profile / "OneDrive" / "Downloads",
        user_profile / "OneDrive" / "Documents" / "Downloads",
        DEFAULT_INBOX_DIR,
    ]
    candidates: list[Path] = []
    for d in search_dirs:
        if d.exists() and d.is_dir():
            candidates.extend(d.glob("contacts*.csv"))
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


class SpriteContactBook:
    """Thread-safe contact registry backed by vault/contacts.json, EntityMemory & Supabase."""

    def __init__(self, contacts_path: Path | str = DEFAULT_CONTACTS_PATH) -> None:
        self.contacts_path = Path(contacts_path)
        self.contacts_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        if not self.contacts_path.exists():
            self._write_all({})

    def _read_all(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self.contacts_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _write_all(self, data: dict[str, dict[str, Any]]) -> None:
        self.contacts_path.parent.mkdir(parents=True, exist_ok=True)
        self.contacts_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def save_contact(
        self,
        name: str,
        phone: str = "",
        email: str = "",
        aliases: list[str] | None = None,
        notes: str = "",
        source: str = "manual",
        sync_memory: bool = True,
    ) -> dict[str, Any]:
        """Save or update a contact in contacts.json and optionally sync to ENTITY_MEMORY + Supabase."""
        clean_name = re.sub(r"\s+", " ", strip_relationship_prefix(name)).strip()
        if not clean_name:
            raise ValueError("Contact name cannot be empty.")
        key = clean_name.lower()
        norm_phone = normalize_phone(phone)
        clean_email = _split_first_value(email)
        new_aliases = [a.strip() for a in (aliases or []) if a and a.strip()]

        with self._lock:
            all_data = self._read_all()
            existing = all_data.get(key, {})
            # Do not overwrite manually pinned overrides from bulk imports unless empty
            if source != "manual" and existing.get("source") == "manual":
                merged_phone = str(existing.get("phone") or norm_phone)
                merged_email = str(existing.get("email") or clean_email)
                final_source = "manual"
            else:
                merged_phone = norm_phone or str(existing.get("phone") or "")
                merged_email = clean_email or str(existing.get("email") or "")
                final_source = source or str(existing.get("source") or "manual")

            merged_aliases = list(dict.fromkeys([*(existing.get("aliases") or []), *new_aliases]))
            first_tok = clean_name.split()[0]
            if first_tok.lower() != key and first_tok not in merged_aliases:
                merged_aliases.append(first_tok)

            rec = {
                "name": clean_name,
                "phone": merged_phone,
                "email": merged_email,
                "aliases": merged_aliases,
                "source": final_source,
                "notes": (notes or "").strip() or str(existing.get("notes") or ""),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            all_data[key] = rec
            self._write_all(all_data)

        if sync_memory:
            try:
                details = []
                if rec["phone"]:
                    details.append(f"WhatsApp/Phone: {rec['phone']}")
                if rec["email"]:
                    details.append(f"Email: {rec['email']}")
                if rec["aliases"]:
                    details.append(f"Aliases: {', '.join(rec['aliases'])}")
                if rec["notes"]:
                    details.append(rec["notes"])
                ENTITY_MEMORY.enroll_entity(
                    name=clean_name,
                    category="person",
                    description=" | ".join(details) or f"Saved contact {clean_name}",
                    notes=f"phone={rec['phone']} email={rec['email']}",
                    sync_cloud=True,
                )
            except Exception:
                pass
        return rec

    def resolve_contact(self, query_name: str) -> dict[str, Any] | None:
        """Resolve exact name, first name, alias/nickname, or fuzzy match (cutoff=0.72)."""
        stripped = strip_relationship_prefix(query_name)
        q = (stripped or query_name or "").strip()
        if not q:
            return None
        q_low = q.lower()
        q_digits = re.sub(r"\D", "", q)

        with self._lock:
            all_data = self._read_all()

        # 1. Exact key match
        if q_low in all_data:
            return dict(all_data[q_low])

        # 2. Email / phone / exact alias / first name match
        alias_index: dict[str, dict[str, Any]] = {}
        for key, rec in all_data.items():
            alias_index[key] = rec
            name_low = str(rec.get("name", "")).lower()
            email_low = str(rec.get("email", "")).lower()
            rec_digits = re.sub(r"\D", "", str(rec.get("phone", "")))
            aliases_low = [str(a).strip().lower() for a in (rec.get("aliases") or []) if str(a).strip()]
            first_word = name_low.split()[0] if name_low else ""

            if q_low == email_low or q_low == first_word or q_low in aliases_low:
                return dict(rec)
            if q_digits and len(q_digits) >= 7 and q_digits in rec_digits:
                return dict(rec)
            for al in aliases_low:
                alias_index.setdefault(al, rec)
            if first_word:
                alias_index.setdefault(first_word, rec)

        # 3. Substring match
        for rec in all_data.values():
            if q_low in str(rec.get("name", "")).lower():
                return dict(rec)

        # 4. Fuzzy difflib match (cutoff=0.72)
        if alias_index:
            close = difflib.get_close_matches(q_low, list(alias_index.keys()), n=1, cutoff=0.72)
            if close:
                return dict(alias_index[close[0]])

        # 5. EntityMemory FTS fallback
        try:
            hits = ENTITY_MEMORY.search_entities(q, category="person", limit=3)
            for h in hits:
                blob = f"{h.get('description', '')} {h.get('notes', '')}"
                m_ph = re.search(r"(\+?\d[\d\s\-]{8,16}\d)", blob)
                m_em = re.search(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", blob)
                if m_ph or m_em:
                    return {
                        "name": str(h.get("name") or q),
                        "phone": normalize_phone(m_ph.group(1)) if m_ph else "",
                        "email": m_em.group(1) if m_em else "",
                        "aliases": [],
                        "source": "entity_memory",
                        "notes": str(h.get("notes") or ""),
                    }
        except Exception:
            pass
        return None

    def import_google_contacts_csv(self, csv_path: str | Path | None = None, sync_memory: bool = True) -> dict[str, Any]:
        """Import standard Google Contacts CSV export into contacts.json + EntityMemory + Supabase."""
        target = Path(csv_path) if csv_path else _find_latest_contacts_csv()
        if target is None or not target.exists():
            return {
                "ok": False,
                "imported": 0,
                "message": "No Google Contacts CSV found in Downloads or C:\\SpriteAssistant\\vault\\inbox. Export contacts.csv from contacts.google.com or provide a file path.",
            }

        imported = 0
        skipped = 0
        sample_names: list[str] = []
        with target.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                full_name = (row.get("Name") or "").strip()
                if not full_name:
                    parts = [
                        (row.get("First Name") or "").strip(),
                        (row.get("Middle Name") or "").strip(),
                        (row.get("Last Name") or "").strip(),
                    ]
                    full_name = " ".join(p for p in parts if p).strip()
                nickname = (row.get("Nickname") or "").strip()
                if not full_name and nickname:
                    full_name = nickname
                if not full_name:
                    skipped += 1
                    continue

                phone_raw = (row.get("Phone 1 - Value") or "").strip() or (row.get("Phone 2 - Value") or "").strip()
                email_raw = (row.get("E-mail 1 - Value") or "").strip() or (row.get("E-mail 2 - Value") or "").strip()
                phone_norm = normalize_phone(phone_raw)
                email_clean = _split_first_value(email_raw)
                if not phone_norm and not email_clean:
                    skipped += 1
                    continue

                aliases: list[str] = []
                for al_cand in (nickname, (row.get("First Name") or "").strip()):
                    if al_cand and al_cand.lower() != full_name.lower() and al_cand not in aliases:
                        aliases.append(al_cand)

                self.save_contact(
                    name=full_name,
                    phone=phone_norm,
                    email=email_clean,
                    aliases=aliases,
                    notes=(row.get("Notes") or "").strip(),
                    source="google_csv",
                    sync_memory=sync_memory,
                )
                imported += 1
                if len(sample_names) < 5:
                    sample_names.append(full_name)

        return {
            "ok": True,
            "csv_path": str(target),
            "imported": imported,
            "skipped": skipped,
            "total_contacts": len(self.list_contacts()),
            "sample": sample_names,
            "message": f"Imported {imported} contact(s) from {target.name} ({skipped} skipped without phone/email).",
        }

    def sync_google_contacts_api(self, sync_memory: bool = True) -> dict[str, Any]:
        """Sync contacts from Google People API when credentials.json / token.json has contacts.readonly."""
        try:
            from sprite_google_bridge import CREDENTIALS_PATH, TOKEN_PATH, get_google_credentials
        except Exception:
            CREDENTIALS_PATH = BASE_DIR / "credentials.json"
            TOKEN_PATH = BASE_DIR / "token.json"
            get_google_credentials = None

        if not CREDENTIALS_PATH.exists() or not TOKEN_PATH.exists() or get_google_credentials is None:
            return {
                "ok": False,
                "synced": 0,
                "mode": "unavailable",
                "message": "Google People API needs credentials.json and token.json in C:\\SpriteAssistant. Export your Google Contacts CSV instead and say 'Sprite, import my Google contacts'.",
            }

        creds = get_google_credentials(interactive=False)
        if creds is None:
            return {
                "ok": False,
                "synced": 0,
                "mode": "auth_required",
                "message": "Google OAuth token not authorized for contacts.readonly yet. Export contacts.csv from contacts.google.com or place credentials.json to authenticate.",
            }

        try:
            from googleapiclient.discovery import build  # type: ignore

            service = build("people", "v1", credentials=creds)
            resp = (
                service.people()
                .connections()
                .list(resourceName="people/me", pageSize=250, personFields="names,phoneNumbers,emailAddresses,nicknames")
                .execute()
            )
            conns = resp.get("connections", []) or []
            synced = 0
            for person in conns:
                names = person.get("names") or []
                phones = person.get("phoneNumbers") or []
                emails = person.get("emailAddresses") or []
                nicks = person.get("nicknames") or []
                disp = str(names[0].get("displayName", "")).strip() if names else ""
                phone_val = normalize_phone(str(phones[0].get("value", ""))) if phones else ""
                email_val = str(emails[0].get("value", "")).strip() if emails else ""
                if not disp or (not phone_val and not email_val):
                    continue
                aliases = [str(n.get("value", "")).strip() for n in nicks if n.get("value")]
                self.save_contact(
                    name=disp,
                    phone=phone_val,
                    email=email_val,
                    aliases=aliases,
                    source="google_people_api",
                    sync_memory=sync_memory,
                )
                synced += 1
            return {
                "ok": True,
                "synced": synced,
                "mode": "google_people_api",
                "total_contacts": len(self.list_contacts()),
                "message": f"Synced {synced} contact(s) from Google People API.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "synced": 0,
                "mode": "error",
                "message": f"Google People API sync unavailable ({exc}). You can use Google Contacts CSV export anytime.",
            }

    def list_contacts(self, query: str = "") -> list[dict[str, Any]]:
        q = strip_relationship_prefix(query).lower()
        with self._lock:
            items = list(self._read_all().values())
        if q:
            items = [
                r
                for r in items
                if q in str(r.get("name", "")).lower()
                or q in str(r.get("phone", "")).lower()
                or q in str(r.get("email", "")).lower()
                or any(q in str(a).lower() for a in (r.get("aliases") or []))
            ]
        return sorted(items, key=lambda r: str(r.get("name", "")).lower())

    def remove_contact(self, name: str) -> bool:
        key = strip_relationship_prefix(name).lower()
        with self._lock:
            all_data = self._read_all()
            if key in all_data:
                del all_data[key]
                self._write_all(all_data)
                return True
        return False


CONTACTS = SpriteContactBook()


def import_google_contacts_csv(csv_path: str | Path | None = None, sync_memory: bool = True) -> dict[str, Any]:
    return CONTACTS.import_google_contacts_csv(csv_path=csv_path, sync_memory=sync_memory)


def sync_google_contacts_api(sync_memory: bool = True) -> dict[str, Any]:
    return CONTACTS.sync_google_contacts_api(sync_memory=sync_memory)


def resolve_contact(query_name: str) -> dict[str, Any] | None:
    return CONTACTS.resolve_contact(query_name)
