"""Alexa-Style Daily Assistant Skills for Project Sprite: Weather, News, Quick Facts, Routines, Auto-Play Music & Lists."""

from __future__ import annotations

import ast
from datetime import datetime
import json
import math
import operator
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote, quote_plus
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET

from sprite_entity_memory import ENTITY_MEMORY
from sprite_google_bridge import get_workspace_status, read_gmail_summary
from sprite_pro_tools import optimize_memory_and_gpu
from sprite_whatsapp_bridge import whatsapp_status


BASE_DIR = Path(__file__).resolve().parent
LISTS_MD = BASE_DIR / "vault" / "lists.md"
TASKS_MD = BASE_DIR / "SPRITE_TASKS.md"
WEATHER_CACHE_FILE = BASE_DIR / "vault" / "weather_cache.json"

MUSIC_CHOICE_PROMPT = "Do you want chill lo-fi, upbeat focus beats, or Tamil/Telugu tracks?"

_FX_CANON = {
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "inr": "INR",
    "rupee": "INR",
    "rupees": "INR",
    "rs": "INR",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "gbp": "GBP",
    "pound": "GBP",
    "pounds": "GBP",
    "jpy": "JPY",
    "yen": "JPY",
    "aed": "AED",
    "dirham": "AED",
    "sgd": "SGD",
}

_FX_PER_USD = {
    "USD": 1.0,
    "INR": 84.5,
    "EUR": 0.93,
    "GBP": 0.79,
    "JPY": 150.0,
    "AED": 3.67,
    "SGD": 1.34,
}

_UNIT_GROUPS: dict[str, dict[str, float]] = {
    "length_m": {
        "m": 1.0,
        "meter": 1.0,
        "meters": 1.0,
        "km": 1000.0,
        "kilometer": 1000.0,
        "kilometers": 1000.0,
        "cm": 0.01,
        "mm": 0.001,
        "mile": 1609.344,
        "miles": 1609.344,
        "mi": 1609.344,
        "ft": 0.3048,
        "foot": 0.3048,
        "feet": 0.3048,
        "inch": 0.0254,
        "inches": 0.0254,
        "yard": 0.9144,
        "yards": 0.9144,
    },
    "mass_kg": {
        "kg": 1.0,
        "kilogram": 1.0,
        "kilograms": 1.0,
        "g": 0.001,
        "gram": 0.001,
        "grams": 0.001,
        "lb": 0.45359237,
        "lbs": 0.45359237,
        "pound": 0.45359237,
        "pounds": 0.45359237,
        "oz": 0.0283495,
        "ounce": 0.0283495,
        "ounces": 0.0283495,
    },
    "data_mb": {
        "kb": 1.0 / 1024.0,
        "mb": 1.0,
        "gb": 1024.0,
        "tb": 1024.0 * 1024.0,
    },
    "time_s": {
        "s": 1.0,
        "sec": 1.0,
        "secs": 1.0,
        "second": 1.0,
        "seconds": 1.0,
        "min": 60.0,
        "mins": 60.0,
        "minute": 60.0,
        "minutes": 60.0,
        "hr": 3600.0,
        "hrs": 3600.0,
        "hour": 3600.0,
        "hours": 3600.0,
        "day": 86400.0,
        "days": 86400.0,
    },
}

_LOCAL_DEFINITIONS: dict[str, str] = {
    "entropy": "Entropy is a measure of disorder, randomness, or uncertainty in a physical or information system.",
    "algorithm": "An algorithm is a finite, step-by-step set of well-defined rules used to solve a problem or perform a computation.",
    "latency": "Latency is the time delay between an input trigger or request and the start of its response.",
    "heuristic": "A heuristic is a practical rule-of-thumb shortcut that finds a good solution quickly without guaranteeing perfection.",
    "ephemeral": "Ephemeral describes something short-lived that exists only briefly before disappearing.",
    "quantization": "Quantization compresses model weights or signals into lower-bit numbers so AI models run faster with less VRAM.",
    "cache": "A cache is a fast temporary storage layer holding frequently accessed data so future lookups finish almost instantly.",
    "api": "An API, or Application Programming Interface, defines how software components communicate and exchange data.",
    "token": "In language models, a token is a word or subword chunk processed as the basic unit of text; in security, a token verifies identity.",
    "recursion": "Recursion is a programming technique where a function solves a problem by calling itself on smaller subproblems.",
}

_TRANSLATIONS: dict[str, dict[str, str]] = {
    "good morning": {
        "tamil": "Kaalai vanakkam (காலை வணக்கம்)",
        "telugu": "Shubhodayam (శుభోదయం)",
        "malayalam": "Suprabhatham (സുപ്രഭാതം)",
        "kannada": "Shubhodaya (ಶುಭೋದಯ)",
        "english": "Good morning",
    },
    "good night": {
        "tamil": "Iravu vanakkam (இரவு வணக்கம்)",
        "telugu": "Shubharatri (శుభరాత్రి)",
        "malayalam": "Shubharathri (ശുഭരാത്രി)",
        "kannada": "Shubharatri (ಶುಭರಾತ್ರಿ)",
        "english": "Good night",
    },
    "thank you": {
        "tamil": "Nandri (நன்றி)",
        "telugu": "Dhanyavaadaalu (ధన్యవాదాలు)",
        "malayalam": "Nanni (നന്ദി)",
        "kannada": "Dhanyavaadagalu (ಧನ್ಯವಾದಗಳು)",
        "english": "Thank you",
    },
    "thanks": {
        "tamil": "Nandri (நன்றி)",
        "telugu": "Dhanyavaadaalu (ధన్యవాదాలు)",
        "malayalam": "Nanni (നന്ദി)",
        "kannada": "Dhanyavaadagalu (ಧನ್ಯವಾದಗಳು)",
        "english": "Thanks",
    },
    "hello": {
        "tamil": "Vanakkam (வணக்கம்)",
        "telugu": "Namaskaram (నమస్కారం)",
        "malayalam": "Namaskaram (നമസ്കാരം)",
        "kannada": "Namaskara (ನಮಸ್ಕಾರ)",
        "english": "Hello",
    },
    "how are you": {
        "tamil": "Eppadi irukkeenga? (எப்படி இருக்கீங்க?)",
        "telugu": "Ela unnaru? (ఎలా ఉన్నారు?)",
        "malayalam": "Sukhamano? (സുഖമാണോ?)",
        "kannada": "Hegiddira? (ಹೇಗಿದ್ದೀರಾ?)",
        "english": "How are you?",
    },
    "i am fine": {
        "tamil": "Naan nalla irukken (நான் நல்லா இருக்கேன்)",
        "telugu": "Nenu baagunnanu (నేను బాగున్నాను)",
        "malayalam": "Enikku sukhamanu (എനിക്ക് സുഖമാണ്)",
        "kannada": "Naanu chennagiddene (ನಾನು ಚೆನ್ನಾಗಿದ್ದೇನೆ)",
        "english": "I am fine",
    },
    "sorry": {
        "tamil": "Mannikkavum (மன்னிக்கவும்)",
        "telugu": "Kshaminchandi (క్షమించండి)",
        "malayalam": "Kshemikkanam (ക്ഷമിക്കണം)",
        "kannada": "Kshamisi (ಕ್ಷಮಿಸಿ)",
        "english": "Sorry",
    },
    "yes": {
        "tamil": "Aamaam (ஆமாம்)",
        "telugu": "Avunu (అవును)",
        "malayalam": "Athe (അതെ)",
        "kannada": "Haudu (ಹೌದು)",
        "english": "Yes",
    },
    "no": {
        "tamil": "Illai (இல்லை)",
        "telugu": "Kaadu / Ledu (కాదు / లేదు)",
        "malayalam": "Alla / Illa (അല്ല / ഇല്ല)",
        "kannada": "Illa (ಇಲ್ಲ)",
        "english": "No",
    },
    "welcome": {
        "tamil": "Nalvaravu (நல்வரவு)",
        "telugu": "Swagatham (స్వాగతం)",
        "malayalam": "Swagatham (സ്വാഗതം)",
        "kannada": "Swagata (ಸ್ವಾಗತ)",
        "english": "Welcome",
    },
    "good afternoon": {
        "tamil": "Madhiya vanakkam (மதிய வணக்கம்)",
        "telugu": "Shubha madhyahnam (శుభ మధ్యాహ్నం)",
        "malayalam": "Shubha madhyahnam (ശുഭ മധ്യാഹ്നം)",
        "kannada": "Shubha madhyahna (ಶುಭ ಮಧ್ಯಾಹ್ನ)",
        "english": "Good afternoon",
    },
}


def parse_wttr_weather(data: dict[str, Any], city: str = "Madurai") -> dict[str, Any]:
    """Parse wttr.in JSON weather response into concise spoken summary."""
    cur_list = data.get("current_condition") or [{}]
    cur = cur_list[0] if isinstance(cur_list, list) and cur_list else {}
    temp_c = str(cur.get("temp_C") or "--")
    feels_c = str(cur.get("FeelsLikeC") or temp_c)
    hum = str(cur.get("humidity") or "--")
    wind_km = str(cur.get("windspeedKmph") or "--")
    desc_list = cur.get("weatherDesc") or [{}]
    cond = str((desc_list[0] if isinstance(desc_list, list) and desc_list else {}).get("value") or "Clear").strip()

    rain_chance = 0
    days = data.get("weather") or []
    if isinstance(days, list) and days:
        hourly = days[0].get("hourly") or []
        for slot in hourly:
            try:
                rain_chance = max(rain_chance, int(slot.get("chanceofrain", 0)))
            except Exception:
                pass

    area_list = data.get("nearest_area") or [{}]
    area_name = ""
    if isinstance(area_list, list) and area_list:
        an = area_list[0].get("areaName") or [{}]
        if isinstance(an, list) and an:
            area_name = str(an[0].get("value") or "").strip()
    resolved_city = area_name or city.strip() or "Madurai"

    rain_note = f"{rain_chance}% chance of rain" if rain_chance > 0 else "low chance of rain"
    summary = (
        f"In {resolved_city} right now, it is {temp_c}°C (feels like {feels_c}°C), "
        f"{cond}, humidity {hum}%, wind {wind_km} km/h, with {rain_note}."
    )
    return {
        "ok": True,
        "city": resolved_city,
        "temp_c": temp_c,
        "feels_like_c": feels_c,
        "condition": cond,
        "humidity": hum,
        "rain_chance": rain_chance,
        "source": "wttr.in",
        "summary": summary,
    }


def get_live_weather(
    city: str = "Madurai",
    dry_run: bool = False,
    raw_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch real-time weather from wttr.in with cached vault/weather_cache.json offline fallback."""
    from sprite_network import allow_outbound_cloud, is_local_only_mode

    target_city = (city or "Madurai").strip().strip(" ?.,!") or "Madurai"
    if raw_json is not None:
        return parse_wttr_weather(raw_json, city=target_city)
    if dry_run:
        return {
            "ok": True,
            "city": target_city,
            "source": "dry_run",
            "summary": f"Dry-run weather check ready for {target_city} (wttr.in).",
        }

    def _read_cached_weather() -> dict[str, Any] | None:
        if not WEATHER_CACHE_FILE.exists():
            return None
        try:
            cache = json.loads(WEATHER_CACHE_FILE.read_text(encoding="utf-8", errors="ignore"))
            entry = cache.get(target_city.lower()) or cache.get("madurai")
            if isinstance(entry, dict) and entry.get("summary"):
                out = dict(entry)
                out["ok"] = True
                out["source"] = "offline_cache"
                out["cached"] = True
                out["summary"] = f"{entry['summary']} (offline cached)"
                return out
        except Exception:
            pass
        return None

    if not allow_outbound_cloud():
        cached = _read_cached_weather()
        if cached is not None:
            return cached
        mode_lbl = "LOCAL-ONLY LOCKED" if is_local_only_mode() else "offline"
        return {
            "ok": False,
            "city": target_city,
            "source": "offline_fallback",
            "summary": f"Weather unavailable ({mode_lbl} mode, no cached reading yet for {target_city}).",
        }

    url = f"https://wttr.in/{quote(target_city)}?format=j1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        parsed = parse_wttr_weather(payload, city=target_city)
        if parsed.get("ok"):
            try:
                WEATHER_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                cache = json.loads(WEATHER_CACHE_FILE.read_text(encoding="utf-8")) if WEATHER_CACHE_FILE.exists() else {}
                cache[target_city.lower()] = parsed
                WEATHER_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        return parsed
    except Exception as exc:
        cached = _read_cached_weather()
        if cached is not None:
            return cached
        return {
            "ok": False,
            "city": target_city,
            "source": "offline_fallback",
            "error": str(exc),
            "summary": f"Live weather for {target_city} could not be fetched right now ({type(exc).__name__}).",
        }


def parse_rss_headlines(xml_text: str, limit: int = 4) -> list[str]:
    """Extract clean article titles from an RSS XML feed."""
    root = ET.fromstring(xml_text)
    titles: list[str] = []
    for item in root.findall(".//item"):
        title_el = item.find("title")
        if title_el is not None and title_el.text:
            clean = re.sub(r"\s+", " ", title_el.text).strip()
            if clean and clean not in titles:
                titles.append(clean)
            if len(titles) >= max(1, limit):
                break
    return titles


def get_news_headlines(
    topic: str = "",
    limit: int = 4,
    dry_run: bool = False,
    raw_xml: str | None = None,
) -> dict[str, Any]:
    """Fetch top India/Tech headlines via Google News RSS with deterministic offline fallback."""
    clean_topic = (topic or "").strip()
    if raw_xml is not None:
        try:
            items = parse_rss_headlines(raw_xml, limit=limit)
            joined = " ".join(f"{i + 1}) {t}." for i, t in enumerate(items))
            summary = f"Top headlines: {joined}" if items else "No headlines found in RSS feed."
            return {"ok": bool(items), "topic": clean_topic or "general", "headlines": items, "source": "rss", "summary": summary}
        except Exception as exc:
            return {"ok": False, "topic": clean_topic or "general", "headlines": [], "source": "rss_error", "summary": f"Could not parse RSS news: {exc}"}

    if dry_run:
        return {
            "ok": True,
            "topic": clean_topic or "general",
            "headlines": [],
            "source": "dry_run",
            "summary": f"Dry-run news briefing ready for {clean_topic or 'top India headlines'}.",
        }

    url = (
        f"https://news.google.com/rss/search?q={quote_plus(clean_topic)}&hl=en-IN&gl=IN&ceid=IN:en"
        if clean_topic
        else "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SpriteAssistant/1.0"})
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            xml_body = resp.read().decode("utf-8", errors="ignore")
        items = parse_rss_headlines(xml_body, limit=limit)
        if items:
            joined = " ".join(f"{i + 1}) {t}." for i, t in enumerate(items))
            prefix = f"Top {clean_topic} headlines: " if clean_topic else "Top headlines: "
            return {"ok": True, "topic": clean_topic or "general", "headlines": items, "source": "google_news_rss", "summary": prefix + joined}
        return {"ok": False, "topic": clean_topic or "general", "headlines": [], "source": "google_news_rss", "summary": "No news headlines were returned."}
    except Exception as exc:
        return {
            "ok": False,
            "topic": clean_topic or "general",
            "headlines": [],
            "source": "offline_fallback",
            "error": str(exc),
            "summary": f"News RSS feed is unavailable right now ({type(exc).__name__}).",
        }


_AST_OPS: dict[type, Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _safe_eval_math(expr: str) -> float | None:
    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            val = _eval(node.operand)
            return val if isinstance(node.op, ast.UAdd) else -val
        if isinstance(node, ast.BinOp) and type(node.op) in _AST_OPS:
            return float(_AST_OPS[type(node.op)](_eval(node.left), _eval(node.right)))
        raise ValueError("Unsupported math expression")

    clean = expr.replace("^", "**").replace("×", "*").replace("÷", "/").strip()
    if not clean or len(clean) > 80:
        return None
    tree = ast.parse(clean, mode="eval")
    return _eval(tree)


def _format_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def quick_fact_lookup(query: str, allow_network: bool = True) -> dict[str, Any] | None:
    """Handle instant conversions, calculations, definitions, and 5-language translations (< 200 ms)."""
    raw = re.sub(r"\s+", " ", (query or "").strip())
    low = raw.lower().rstrip("?.! ")
    if not low:
        return None

    # 1. Currency & unit conversions ("convert 50 dollars to rupees", "10 km to miles", "98.6 f to c")
    m_conv = re.match(
        r"^(?:convert\s+|what\s+is\s+|how\s+much\s+is\s+)?(-?\d+(?:\.\d+)?)\s*([a-z°]+)\s+(?:to|into|in)\s+([a-z°]+)$",
        low,
    )
    if m_conv:
        val = float(m_conv.group(1))
        src = m_conv.group(2).lstrip("°")
        dst = m_conv.group(3).lstrip("°")

        # Temperature
        if src in ("c", "celsius") and dst in ("f", "fahrenheit"):
            out = (val * 9.0 / 5.0) + 32.0
            return {"ok": True, "kind": "conversion", "summary": f"{_format_num(val)} degrees Celsius is {_format_num(out)} degrees Fahrenheit."}
        if src in ("f", "fahrenheit") and dst in ("c", "celsius"):
            out = (val - 32.0) * 5.0 / 9.0
            return {"ok": True, "kind": "conversion", "summary": f"{_format_num(val)} degrees Fahrenheit is {_format_num(out)} degrees Celsius."}

        # Currency (approx FX rates)
        src_cur = _FX_CANON.get(src)
        dst_cur = _FX_CANON.get(dst)
        if src_cur in _FX_PER_USD and dst_cur in _FX_PER_USD:
            usd_amt = val / _FX_PER_USD[src_cur]
            out = usd_amt * _FX_PER_USD[dst_cur]
            return {
                "ok": True,
                "kind": "currency",
                "summary": f"{_format_num(val)} {src_cur} is approximately {_format_num(out)} {dst_cur}.",
            }

        # Physical/data/time units
        for group in _UNIT_GROUPS.values():
            if src in group and dst in group:
                base = val * group[src]
                out = base / group[dst]
                return {
                    "ok": True,
                    "kind": "conversion",
                    "summary": f"{_format_num(val)} {src} equals {_format_num(out)} {dst}.",
                }

    # 2. Percentage & Math ("15% of 2400", "square root of 144", "calculate 25 * 14")
    m_pct = re.match(r"^(?:what\s+is\s+|calculate\s+)?(\d+(?:\.\d+)?)\s*%\s+of\s+(-?\d+(?:\.\d+)?)$", low)
    if m_pct:
        pct = float(m_pct.group(1))
        whole = float(m_pct.group(2))
        ans = (pct / 100.0) * whole
        return {"ok": True, "kind": "math", "summary": f"{_format_num(pct)}% of {_format_num(whole)} is {_format_num(ans)}."}

    m_sqrt = re.match(r"^(?:what\s+is\s+(?:the\s+)?|calculate\s+)?(?:square\s+root\s+of|sqrt)\s+(\d+(?:\.\d+)?)$", low)
    if m_sqrt:
        num = float(m_sqrt.group(1))
        return {"ok": True, "kind": "math", "summary": f"The square root of {_format_num(num)} is {_format_num(math.sqrt(num))}."}

    m_math = re.match(r"^(?:calculate|compute|eval|what\s+is)\s+([\d\s+\-*/().^%×÷]+)$", low)
    if not m_math and re.fullmatch(r"[\d\s().,]+(?:\s*[+\-*/^×÷]\s*[\d\s().]+)+", low):
        expr = low
    elif m_math:
        expr = m_math.group(1)
    else:
        expr = ""
    if expr and any(op in expr for op in ("+", "-", "*", "/", "^", "×", "÷")):
        try:
            ans = _safe_eval_math(expr)
            if ans is not None:
                return {"ok": True, "kind": "math", "summary": f"{expr.strip()} equals {_format_num(ans)}."}
        except Exception:
            pass

    # 3. 5-Language Phrase Translations ("how do you say good morning in tamil")
    m_trans = re.match(
        r"^(?:how\s+do\s+you\s+say|how\s+to\s+say|translate|say)\s+['\"]?(.+?)['\"]?\s+(?:in|into|to)\s+(tamil|telugu|malayalam|kannada|english)$",
        low,
    )
    if m_trans:
        phrase = m_trans.group(1).strip()
        target_lang = m_trans.group(2).lower()
        row = _TRANSLATIONS.get(phrase)
        if row and target_lang in row:
            return {
                "ok": True,
                "kind": "translation",
                "summary": f"'{phrase.title()}' in {target_lang.title()} is {row[target_lang]}.",
            }
        return None

    # 4. Word definitions ("define entropy", "what does heuristic mean", "meaning of latency")
    m_def = re.match(
        r"^(?:define|definition\s+of|meaning\s+of|what\s+does)\s+([a-zA-Z-]{2,32})(?:\s+mean)?$",
        low,
    )
    if m_def:
        word = m_def.group(1).lower()
        if word in _LOCAL_DEFINITIONS:
            return {"ok": True, "kind": "definition", "word": word, "summary": _LOCAL_DEFINITIONS[word]}
        if allow_network:
            try:
                req = urllib.request.Request(
                    f"https://api.dictionaryapi.dev/api/v2/entries/en/{quote(word)}",
                    headers={"User-Agent": "SpriteAssistant/1.0"},
                )
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
                meanings = payload[0].get("meanings") or []
                if meanings:
                    defs = meanings[0].get("definitions") or []
                    if defs and defs[0].get("definition"):
                        return {
                            "ok": True,
                            "kind": "definition",
                            "word": word,
                            "summary": f"{word.capitalize()}: {str(defs[0]['definition']).strip()}",
                        }
            except Exception:
                pass
    return None


def _read_list_items(list_path: Path = LISTS_MD) -> list[str]:
    if not list_path.exists():
        return []
    items: list[str] = []
    for line in list_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = re.match(r"^\s*-\s+\[\s*[x ]?\s*\]\s*(.+)$", line, re.IGNORECASE)
        if m:
            items.append(m.group(1).strip())
    return items


def _write_list_items(items: list[str], list_path: Path = LISTS_MD, sync_cloud: bool = True) -> None:
    list_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    lines = ["# Sprite Shopping & To-Do List", "", f"*Updated by Sprite on {stamp}*", ""]
    for it in items:
        lines.append(f"- [ ] {it}")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if sync_cloud:
        try:
            ENTITY_MEMORY.enroll_entity(
                name="Sprite Active List",
                category="list",
                description=", ".join(items) if items else "Empty list",
                notes="\n".join(lines),
                sync_cloud=True,
            )
        except Exception:
            pass


def manage_list_command(
    text: str,
    list_path: Path = LISTS_MD,
    sync_cloud: bool = True,
) -> dict[str, Any] | None:
    """Manage persistent voice shopping / to-do lists in vault/lists.md."""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    low = raw.lower().rstrip("?.! ")
    if not low:
        return None

    if re.match(r"^(?:clear|empty|delete)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$", low):
        _write_list_items([], list_path=list_path, sync_cloud=sync_cloud)
        return {"ok": True, "action": "clear", "items": [], "summary": "Cleared your list."}

    if re.match(
        r"^(?:what'?s\s+on|read|show|list|check)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$",
        low,
    ):
        items = _read_list_items(list_path=list_path)
        if not items:
            return {"ok": True, "action": "read", "items": [], "summary": "Your list is currently empty."}
        return {
            "ok": True,
            "action": "read",
            "items": items,
            "summary": f"You have {len(items)} item(s) on your list: " + ", ".join(items) + ".",
        }

    m_rem = re.match(
        r"^(?:remove|delete|check\s+off|cross\s+off)\s+(.+?)\s+(?:from|off)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$",
        raw,
        re.IGNORECASE,
    )
    if m_rem:
        target = m_rem.group(1).strip().lower()
        items = _read_list_items(list_path=list_path)
        kept = [it for it in items if target not in it.lower()]
        removed_cnt = len(items) - len(kept)
        if removed_cnt > 0:
            _write_list_items(kept, list_path=list_path, sync_cloud=sync_cloud)
            return {"ok": True, "action": "remove", "items": kept, "summary": f"Removed '{m_rem.group(1).strip()}' from your list."}
        return {"ok": True, "action": "remove", "items": items, "summary": f"'{m_rem.group(1).strip()}' was not on your list."}

    m_add = re.match(
        r"^(?:add|put)\s+(.+?)\s+(?:to|on|into)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$",
        raw,
        re.IGNORECASE,
    )
    if m_add:
        raw_chunk = m_add.group(1).strip()
        parts = [p.strip(" .") for p in re.split(r"\s*,\s*|\s+and\s+", raw_chunk, flags=re.IGNORECASE) if p.strip(" .")]
        items = _read_list_items(list_path=list_path)
        existing_low = {it.lower() for it in items}
        added: list[str] = []
        for p in parts:
            if p.lower() not in existing_low:
                items.append(p)
                existing_low.add(p.lower())
                added.append(p)
        _write_list_items(items, list_path=list_path, sync_cloud=sync_cloud)
        summary = (
            f"Added {', '.join(added)} to your list."
            if added
            else f"{', '.join(parts)} {'is' if len(parts) == 1 else 'are'} already on your list."
        )
        return {"ok": True, "action": "add", "added": added, "items": items, "summary": summary}

    return None


def is_generic_music_request(text: str) -> bool:
    """Return True only when user asks to play music/song with no genre, mood, artist, or title."""
    low = re.sub(r"\s+", " ", (text or "").strip().lower().rstrip("?.! "))
    return low in (
        "play music",
        "play some music",
        "play a song",
        "play song",
        "play songs",
        "play some songs",
        "put on some music",
        "put on music",
    )


def extract_youtube_play_query(text: str) -> tuple[str, bool] | None:
    """Extract (query, youtube_music_mode) for 'play <song/vibe/artist>' commands."""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    low = raw.lower().rstrip("?.! ")
    if low in (
        "play / pause music",
        "play/pause music",
        "play pause music",
        "play/pause",
        "play pause",
        "pause music",
        "resume music",
        "play media",
        "pause media",
        "toggle music",
        "play next",
        "play next song",
        "play next track",
        "play previous",
        "play previous song",
        "play previous track",
    ):
        return None
    if is_generic_music_request(raw):
        return None

    m_ytm_compound = re.match(
        r"^(?:open\s+|launch\s+|go\s+to\s+)?youtube\s+music(?:\s+and)?\s+(?:play|stream|put\s+on)\s+(.+)$",
        raw,
        re.IGNORECASE,
    )
    if m_ytm_compound:
        q = m_ytm_compound.group(1).strip().strip(".")
        if q.lower() in ("song", "songs", "music", "some songs", "some music", "a song"):
            q = "top trending songs"
        return (q, True)

    m_yt_compound = re.match(
        r"^(?:open\s+|launch\s+|go\s+to\s+)?youtube(?:\s+and)?\s+(?:play|stream|put\s+on)\s+(.+)$",
        raw,
        re.IGNORECASE,
    )
    if m_yt_compound:
        q = m_yt_compound.group(1).strip().strip(".")
        if q.lower() in ("song", "songs", "music", "some songs", "some music", "a song", "good songs", "videos"):
            q = "top trending songs"
        return (q, False)

    m_ytm = re.match(r"^play\s+(.+?)\s+(?:on|in)\s+youtube\s+music$", raw, re.IGNORECASE)
    if m_ytm:
        q = m_ytm.group(1).strip().strip(".")
        return (q, True) if q else None

    m_play = re.match(
        r"^play\s+(?:youtube\s+|video\s+|song\s+)?(.+?)(?:\s+(?:on|in)\s+youtube)?$",
        raw,
        re.IGNORECASE,
    )
    if m_play:
        q = m_play.group(1).strip().strip(".")
        if q and q.lower() not in ("music", "media", "pause", "next", "previous"):
            return (q, False)
    return None


def play_youtube_direct(query: str, music_mode: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Open YouTube/YouTube Music search and auto-resolve top videoId when live so playback starts directly."""
    clean_q = (query or "lo-fi beats").strip()
    search_url = (
        f"https://music.youtube.com/search?q={quote_plus(clean_q)}"
        if music_mode
        else f"https://www.youtube.com/results?search_query={quote_plus(clean_q)}"
    )
    opened_url = search_url
    direct_video = False

    if not dry_run and not music_mode:
        try:
            req = urllib.request.Request(search_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=2.2) as resp:
                html = resp.read(220_000).decode("utf-8", errors="ignore")
            m_vid = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
            if m_vid:
                opened_url = f"https://www.youtube.com/watch?v={m_vid.group(1)}&autoplay=1"
                direct_video = True
        except Exception:
            opened_url = search_url

    if not dry_run:
        webbrowser.open(opened_url)

    label = "YouTube Music" if music_mode else "YouTube"
    reply = f"Playing {clean_q} on {label}."
    if dry_run:
        reply += f" (dry-run: {opened_url})"
    return {
        "ok": True,
        "query": clean_q,
        "url": opened_url,
        "search_url": search_url,
        "direct_video": direct_video,
        "summary": reply,
    }


def detect_routine_name(text: str) -> str | None:
    """Detect Alexa-style multi-step routine triggers without shadowing code-mode/morning-brief commands."""
    low = re.sub(r"\s+", " ", (text or "").strip().lower().rstrip("?.! "))
    if low in ("good morning", "morning routine", "start good morning", "start morning routine"):
        return "good_morning"
    if re.search(r"\b(study\s+mode|coding\s+mode|study\s+routine|coding\s+routine|focus\s+routine)\b", low):
        return "study_mode"
    if low in ("good night", "goodnight", "night routine", "start night routine", "bedtime routine"):
        return "good_night"
    return None


def _summarize_tasks_file() -> tuple[list[str], list[str]]:
    if not TASKS_MD.exists():
        return [], []
    pending: list[str] = []
    done: list[str] = []
    for ln in TASKS_MD.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = ln.strip()
        if s.startswith("- [ ]"):
            pending.append(s[5:].strip()[:80])
        elif s.startswith("- [x]") or s.startswith("- [X]"):
            done.append(s[5:].strip()[:80])
    return pending[-4:], done[-4:]


def run_routine(routine_name: str, router: Any = None, auto_act: bool = True) -> dict[str, Any]:
    """Execute Good Morning, Study/Coding Mode, or Good Night routine."""
    now = datetime.now().astimezone()
    time_str = now.strftime("%I:%M %p").lstrip("0")
    date_str = now.strftime("%A, %B %d, %Y").replace(" 0", " ")

    if routine_name == "good_morning":
        weather = get_live_weather("Madurai", dry_run=not auto_act)
        ws = get_workspace_status()
        wa = whatsapp_status()
        gm_note = "Gmail API ready" if ws.get("credentials_configured") else "Gmail Web ready"
        if auto_act and ws.get("credentials_configured"):
            try:
                gm = read_gmail_summary(query="is:unread", capture_vision=False, dry_run=False)
                gm_note = str(gm.get("summary") or gm_note)
            except Exception:
                pass
        pending_tasks, _ = _summarize_tasks_file()
        task_note = (
            f"Pending tasks: {', '.join(pending_tasks[:2])}."
            if pending_tasks
            else "No overdue tasks logged in SPRITE_TASKS.md."
        )
        summary = (
            f"Good morning! Today is {date_str} and it is {time_str}. "
            f"{weather['summary']} "
            f"{gm_note}; WhatsApp {wa.get('mode', 'web')} is standing by. "
            f"{task_note} Say 'play lo-fi beats' or 'play Tamil hits' whenever you want music."
        )
        return {"ok": True, "routine": "good_morning", "mode_changed": "", "summary": summary}

    if routine_name == "study_mode":
        if router is not None:
            router.set_operating_mode("code")
            timer_item = router.timers.start_timer("25m", label="Study & Coding focus", kind="pomodoro")
            timer_note = f"Started a 25-minute {timer_item['label']} timer ({timer_item['formatted']})."
        else:
            timer_note = "25-minute Study & Coding focus session ready."
        summary = (
            f"Study and Coding mode active. Switched deck to Code mode and {timer_note} "
            f"Want me to put on focus lo-fi beats?"
        )
        return {"ok": True, "routine": "study_mode", "mode_changed": "code", "summary": summary}

    if routine_name == "good_night":
        if router is not None:
            router.set_operating_mode("focus")
        _, done_tasks = _summarize_tasks_file()
        opt = optimize_memory_and_gpu(force=True, unload_models=False)
        done_note = (
            f"Completed {len(done_tasks)} logged task(s) recently."
            if done_tasks
            else "All active tasks wrapped up cleanly."
        )
        summary = (
            f"Good night! {done_note} Switched Sprite to quiet Focus mode. "
            f"{opt['summary']}"
        )
        return {"ok": True, "routine": "good_night", "mode_changed": "focus", "summary": summary}

    return {"ok": False, "routine": routine_name, "mode_changed": "", "summary": f"Unknown routine: {routine_name}."}


def read_aloud_source(command_text: str, clipboard_text: str = "") -> dict[str, Any] | None:
    """Handle 'tell me a story', 'read clipboard aloud', or 'read <filename> aloud' naturally."""
    raw = re.sub(r"\s+", " ", (command_text or "").strip())
    low = raw.lower().rstrip("?.! ")
    if not low:
        return None

    if re.search(r"\b(?:tell\s+(?:me\s+)?a\s+story|read\s+(?:me\s+)?a\s+(?:short\s+)?story)\b", low):
        story = (
            "Once inside an embedded lab late at night, a tiny autonomous rover kept drifting left on every turn. "
            "Instead of rewriting the whole chassis, its engineer plotted the wheel encoder residuals, calibrated one bias constant, "
            "and watched the rover glide straight down the corridor on the very next run. Small measurements often solve the biggest bugs."
        )
        return {"ok": True, "source": "story", "summary": story}

    if re.search(r"\bread\s+(?:my\s+|the\s+)?clipboard(?:\s+aloud)?\b", low) or low in ("read this aloud", "read aloud"):
        from sprite_pro_tools import read_clipboard_text

        txt = (clipboard_text or read_clipboard_text() or "").strip()
        if not txt:
            return {"ok": False, "source": "clipboard", "summary": "Your clipboard is currently empty."}
        clean = re.sub(r"[`*#_]+", " ", txt)
        clean = re.sub(r"\s+", " ", clean).strip()[:900]
        return {"ok": True, "source": "clipboard", "summary": clean}

    m_file = re.match(r"^read\s+([a-zA-Z0-9_.\-\\/]+)(?:\s+(?:file|doc|aloud|out\s+loud))*$", raw, re.IGNORECASE)
    if m_file:
        fname = m_file.group(1).strip()
        if fname.lower() in ("my", "screen", "notifications", "emails", "whatsapp", "messages"):
            return None
        for root in (BASE_DIR, BASE_DIR / "vault", BASE_DIR / "vault" / "inbox", BASE_DIR / "vault" / "projects"):
            cand = root / fname
            if cand.exists() and cand.is_file():
                body = cand.read_text(encoding="utf-8", errors="ignore")
                clean = re.sub(r"[`*#_]+", " ", body)
                clean = re.sub(r"\s+", " ", clean).strip()[:950]
                return {
                    "ok": True,
                    "source": str(cand.name),
                    "summary": f"Reading {cand.name}: {clean}" if clean else f"{cand.name} is empty.",
                }
    return None
