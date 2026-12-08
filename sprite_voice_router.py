"""Natural Voice-to-CLI Deterministic Intent Mapper (< 15 ms, zero LLM delay) for Project Sprite."""

from __future__ import annotations

import re

from sprite_alexa_skills import (
    detect_routine_name,
    extract_youtube_play_query,
    is_generic_music_request,
)
from sprite_messenger import parse_message_intent
from sprite_pro_tools import parse_timer_request
from sprite_safety import SAFETY_GATE, is_cancel_phrase, is_confirm_phrase


_LINUX_CMDS = (
    "ls",
    "grep",
    "cat",
    "df",
    "top",
    "ps",
    "chmod",
    "find",
    "tail",
    "head",
    "wc",
    "pwd",
    "uname",
    "du",
    "awk",
    "sed",
    "git",
    "dir",
)


def _strip_leading_sprite(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    cleaned = re.sub(
        r"^(?:(?:hey|hi|ok|okay|hello|vanakkam|namaskaram)\s+)?(?:sprite|spri|bright)\b[\s,!?:.-]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return re.sub(r"^(?:pls|please|kindly)\s+", "", cleaned, flags=re.IGNORECASE).strip()


def parse_voice_to_cli_argv(raw_text: str) -> list[str]:
    """Deterministically translate natural spoken/terminal input into exact `sprite` CLI argv."""
    cleaned = _strip_leading_sprite(raw_text)
    if not cleaned:
        return []
    low = cleaned.lower().rstrip("?.! ").strip()

    # 1. Clean exit / stop commands & Hybrid Privacy Toggles
    if low in ("exit", "quit", "exit sprite", "quit sprite", "close sprite", "stop listening", "bye", "goodbye"):
        return ["exit"]
    if any(k in low for k in ("local only mode", "local-only mode", "go offline", "offline mode", "privacy mode on")):
        return ["network", "offline"]
    if any(k in low for k in ("go online", "hybrid mode", "online mode", "disable local only")):
        return ["network", "online"]
    if any(k in low for k in ("network status", "connection status", "connectivity status", "privacy status")):
        return ["network", "status"]
    if any(k in low for k in ("flush queue", "sync offline queue", "flush offline queue")):
        return ["network", "flush"]

    # 2. Pending confirmation / explicit cancel
    if SAFETY_GATE.has_pending():
        if is_confirm_phrase(cleaned):
            return ["msg", "confirm"]
        if is_cancel_phrase(cleaned):
            return ["msg", "cancel"]
    elif is_cancel_phrase(cleaned) and low in ("cancel", "abort"):
        return ["msg", "cancel"]

    # 3. Action & message delivery status recall ("did you send the message or not?")
    if re.search(
        r"\b(?:did\s+(?:you|u)\s+send(?:\s+(?:it|that|this|the\s+(?:message|msg|text|whatsapp|email|mail)))?(?:\s+or\s+not)?"
        r"|was\s+(?:it|that|the\s+(?:message|email|whatsapp))\s+sent(?:\s+or\s+not)?"
        r"|has\s+(?:it|the\s+(?:message|email))\s+been\s+sent"
        r"|message\s+status|status\s+of\s+(?:my\s+|the\s+)?(?:last\s+)?(?:message|email|whatsapp|action))\b",
        low,
    ):
        return ["msg", "status"]

    # 4. Messaging (explicit upfront --confirm vs draft-and-hold)
    if not re.match(r"^(?:tell\s+me\s+(?:a\s+story|about|the\s+)|tell\s+a\s+story)", low):
        m_em_sub = re.match(
            r"^(confirm(?:ed)?(?:\s+and)?\s+)?send\s+(?:an?\s+)?(?:email|gmail|mail)\s+to\s+([^\s]+(?:\s+[^\s]+)?)\s+(?:with\s+)?subject\s+(.+?)\s+(?:saying|body|message|:)\s+(.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if m_em_sub:
            argv = [
                "msg",
                "send",
                "--to",
                m_em_sub.group(2).strip(),
                "--text",
                m_em_sub.group(4).strip(),
                "--channel",
                "gmail",
                "--subject",
                m_em_sub.group(3).strip(" '\""),
            ]
            if m_em_sub.group(1):
                argv.append("--confirm")
            return argv

        intent = parse_message_intent(cleaned)
        if intent is not None and "redraft_tone" not in intent:
            argv = [
                "msg",
                "send",
                "--to",
                str(intent["recipient"]),
                "--text",
                str(intent["topic"]),
                "--channel",
                str(intent.get("channel", "auto")),
            ]
            if intent.get("upfront_confirmed"):
                argv.append("--confirm")
            return argv

    # 5. Smart Music & YouTube Playback
    if is_generic_music_request(cleaned):
        return ["play"]
    yt_req = extract_youtube_play_query(cleaned)
    if yt_req is not None:
        q, _music_mode = yt_req
        if "youtube" in low or low.startswith("yt "):
            return ["yt", q]
        return ["play", q]

    # 6. Routines & Workspace Optimization
    routine = detect_routine_name(cleaned)
    if routine is not None:
        short = "morning" if "morning" in routine else ("study" if "study" in routine else "night")
        return ["routine", short]

    if re.search(r"\b(?:clean\s+workspace|workspace\s+clean|free\s+up\s+ram|balance\s+memory|optimize\s+(?:memory|ram|gpu))\b", low):
        return ["workspace", "clean"]
    if low in ("code workspace", "workspace code", "coding workspace"):
        return ["workspace", "code"]
    if low in ("study workspace", "workspace study"):
        return ["workspace", "study"]

    # 7. Timers & Lists
    if low in ("timer status", "timers", "check timers"):
        return ["timer", "status"]
    t_req = parse_timer_request(cleaned)
    if t_req is not None:
        dur, lbl, kind = t_req
        if kind == "status":
            return ["timer", "status"]
        if kind == "cancel_all":
            return ["timer", "cancel", "--all"]
        if kind == "cancel_named":
            return ["timer", "cancel", lbl]
        if kind == "cancel":
            return ["timer", "cancel"]
        m_num = re.search(r"(\d+)", dur)
        mins = m_num.group(1) if m_num else dur
        if dur.lower().endswith("s") and not dur.lower().endswith("ms"):
            spec = dur
        else:
            spec = mins
        return ["timer", "set", spec, lbl]

    if re.match(r"^(?:what'?s\s+on|read|show|check)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$", low):
        return ["list", "show"]
    m_ladd = re.match(
        r"^(?:add|put)\s+(.+?)\s+(?:to|on|into)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$",
        cleaned,
        re.IGNORECASE,
    )
    if m_ladd:
        return ["list", "add", m_ladd.group(1).strip()]
    m_lrem = re.match(
        r"^(?:remove|delete|check\s+off)\s+(.+?)\s+(?:from|off)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$",
        cleaned,
        re.IGNORECASE,
    )
    if m_lrem:
        return ["list", "remove", m_lrem.group(1).strip()]
    if re.match(r"^(?:clear|empty)\s+(?:my\s+|the\s+)?(?:shopping\s+|to-?do\s+)?list$", low):
        return ["list", "clear"]

    # 8. Weather & News
    if any(k in low for k in ("system stats", "check ram", "check gpu", "ram and gpu", "cpu usage", "gpu temp", "battery and gpu", "vitals", "hardware stats")):
        return ["sys", "stats"]
    if re.search(r"\b(?:weather|will\s+it\s+rain|rain\s+forecast)\b|\btemperature\b", low):
        m_city = re.search(
            r"\b(?:weather|temperature|forecast)\s+(?:in|for|at)\s+([a-zA-Z][a-zA-Z\s.-]{1,30}?)(?:\s+(?:today|now))?$",
            cleaned,
            re.IGNORECASE,
        )
        return ["weather", m_city.group(1).strip() if m_city else "Madurai"]
    if re.match(r"^(?:what'?s\s+the\s+news(?:\s+today)?|news(?:\s+headlines)?|tech\s+news(?:\s+headlines)?|daily\s+briefing|latest\s+news|top\s+(?:news\s+)?headlines|show\s+top\s+news\s+headlines)$", low):
        return ["news", "technology"] if "tech" in low else ["news"]

    # 9. Simulation Research Guide, Project-Only RAG & Quizzes
    if re.search(r"\b(?:simulators?|simulations?|wokwi|robotbenchmark)\b|\bsimulate\s+", low):
        topic = re.sub(
            r"^(?:find\s+(?:a\s+)?(?:lightweight\s+)?(?:simulators?|simulations?)\s+(?:for|about|on)?|recommend\s+(?:a\s+)?simulators?\s+(?:for)?|best\s+simulators?\s+(?:for)?)\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        return ["sim", "find", topic or cleaned]

    if re.search(r"\b(?:quiz\s+me|project\s+quiz|technical\s+quiz|generate\s+(?:a\s+)?quiz|ask\s+me\s+(?:a\s+)?(?:project|technical|interview)\s+question)\b", low):
        topic = re.sub(
            r"^(?:quiz\s+me(?:\s+(?:on|about))?|project\s+quiz(?:\s+(?:on|about))?|generate\s+(?:a\s+)?quiz(?:\s+(?:on|about))?|ask\s+me\s+(?:a\s+)?(?:project|technical|interview)\s+questions?(?:\s+(?:on|about))?)\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        return ["quiz", "--project", topic] if topic else ["quiz"]

    m_rag = re.match(
        r"^(?:search\s+(?:my\s+|local\s+|project\s+)?(?:docs?|code|rag|repos?)|rag\s+(?:query|search))\s+(?:for|about|on)?\s*(.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_rag:
        return ["rag", "query", m_rag.group(1).strip()]

    # 10. Presence, Undo, ECE Tools & Hybrid Memory (checked before generic open/Linux cmds)
    if any(k in low for k in ("sync presence", "start meeting", "summarize meeting", "end meeting", "am i in a meeting")):
        if "start" in low:
            return ["presence", "meeting-start"]
        if "summarize" in low or "end" in low:
            return ["presence", "meeting-end"]
        if "am i" in low:
            return ["presence", "call"]
        return ["presence", "sync"]

    if re.match(r"^(?:undo(?:\s+that|\s+last(?:\s+file)?(?:\s+action)?)?|revert(?:\s+the)?\s+last\s+file.*)$", low):
        return ["undo"]
    if any(k in low for k in ("safety_stop", "safety stop", "emergency stop", "e-stop", "estop")):
        if low.startswith("confirm"):
            return ["ece", "safety-stop", "--confirm"]
        return ["ece", "safety-stop"]
    if any(k in low for k in ("ros2 topic", "ros 2 topic", "ros2 status", "ros topics")):
        return ["ece", "ros2-status"]
    if any(k in low for k in ("sensor reading", "serial port", "uart reading", "uart output", "read arduino", "read esp32", "check arduino")):
        return ["ece", "serial"]
    m_hwnote = re.match(r"^(?:log\s+(?:that\s+)?(?:i\s+)?|hardware\s+note[:\s]+)(.+)$", cleaned, re.IGNORECASE)
    if m_hwnote:
        return ["ece", "note", m_hwnote.group(1).strip()]
    if any(k in low for k in ("what did i change today", "git summary", "today's commits", "todays commits", "today code commits")):
        return ["ece", "git-summary"]
    if any(k in low for k in ("build firmware", "flash firmware", "compile sketch")):
        return ["ece", "flash"] if "flash" in low else ["ece", "build"]
    if any(k in low for k in ("what do you remember about me", "review memory", "list memories")):
        return ["memory", "review"]
    m_rem = re.match(r"^remember\s+(?:that\s+)?(.+)$", cleaned, re.IGNORECASE)
    if m_rem:
        return ["memory", "save", m_rem.group(1).strip()]
    m_rec = re.match(r"^what\s+was\s+(?:that\s+)?(.+?)(?:\s+note)?$", low)
    if m_rec and len(m_rec.group(1).split()) >= 1:
        return ["memory", "search", m_rec.group(1).strip()]

    # 11. System, Process, Power & Linux/WSL Shell Passthrough
    if low in ("lock pc", "lock screen", "lock laptop", "lock workstation"):
        return ["sys", "lock"]
    if low in ("sleep pc", "sleep laptop", "put pc to sleep"):
        return ["sys", "sleep"]

    m_vol = re.match(r"^(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3}|mute|up|down)$", low)
    if m_vol:
        return ["sys", "volume", m_vol.group(1)]
    if low in ("mute", "mute volume", "mute audio"):
        return ["sys", "volume", "mute"]

    m_bri = re.match(r"^(?:set\s+)?brightness\s+(?:to\s+)?(\d{1,3})%?$", low)
    if m_bri:
        return ["sys", "brightness", m_bri.group(1)]

    m_kill = re.match(r"^(?:kill|stop\s+process|terminate)\s+(.+)$", cleaned, re.IGNORECASE)
    if m_kill:
        return ["sys", "kill", m_kill.group(1).strip()]

    m_open = re.match(r"^(?:open|launch|start)\s+(.+)$", cleaned, re.IGNORECASE)
    if m_open:
        return ["sys", "open", m_open.group(1).strip()]

    m_ff = re.match(r"^find\s+file\s+(.+)$", cleaned, re.IGNORECASE)
    if m_ff:
        return ["file", "find", m_ff.group(1).strip()]
    m_fr = re.match(r"^read\s+file\s+(.+)$", cleaned, re.IGNORECASE)
    if m_fr:
        return ["file", "read", m_fr.group(1).strip()]

    # Linux / Shell passthrough ("ls -la", "grep ...", "df -h", "cat ...", "git status")
    first_tok = low.split()[0] if low.split() else ""
    if first_tok in _LINUX_CMDS or low.startswith("run "):
        sh_cmd = cleaned[4:].strip() if low.startswith("run ") else cleaned
        return ["sh", sh_cmd]

    # Open-ended educational/explanatory queries bypass Layer 2 directly to Hermes 3
    if re.match(r"^(?:explain|how\s+(?:does|do|to)|why\s+(?:is|does|do)|define|compare)\b", low):
        return ["ask", cleaned]

    # Layer 2 Semantic Vector Match via sqlite-vec (for paraphrased natural commands)
    try:
        from sprite_vec import VEC_STORE

        sem = VEC_STORE.match_command_template(cleaned, max_distance=1.18)
        if sem and sem.get("argv"):
            return list(sem["argv"])
    except Exception:
        pass

    # 12. Explicit LLM fallback
    return ["ask", cleaned]
