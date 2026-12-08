"""Sub-second System-1 command router for Project Sprite (T1 Instant / T2 Local / T3 Deep)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote_plus

from sprite_alexa_skills import (
    MUSIC_CHOICE_PROMPT,
    detect_routine_name,
    extract_youtube_play_query,
    get_live_weather,
    get_news_headlines,
    is_generic_music_request,
    manage_list_command,
    play_youtube_direct,
    quick_fact_lookup,
    read_aloud_source,
    run_routine,
)
from sprite_brain import SpriteBrain, extract_sprite_plan
from sprite_camera import DEFAULT_CAMERA_PROMPT, analyze_camera_view, capture_camera_frame
from sprite_clipboard import SpriteClipboardMonitor
from sprite_code_ops import inspect_git_workspace, search_local_code
from sprite_contacts import CONTACTS, import_google_contacts_csv, sync_google_contacts_api
from sprite_entity_memory import DEFAULT_OWNER_NAME, ENTITY_MEMORY
from sprite_github import search_github_repos
from sprite_google_bridge import get_upcoming_calendar_events, read_gmail_summary, send_gmail_message
from sprite_knowledge import SpriteKnowledge
from sprite_memory import remember_fact
from sprite_messenger import compose_and_send_message, parse_message_intent, redraft_last_message
from sprite_navigator import SpriteNavigator
from sprite_presence import (
    add_meeting_note,
    detect_active_video_call,
    start_meeting_session,
    summarize_and_close_meeting,
    sync_presence_state,
)
from sprite_pro_tools import (
    PomodoroTimerManager,
    execute_quick_media_action,
    explain_clipboard,
    get_system_vitals,
    optimize_memory_and_gpu,
    parse_timer_request,
)
from sprite_rag import SpriteLocalRAG
from sprite_research import find_lightweight_simulations, generate_project_quiz
from sprite_safety import (
    SAFETY_GATE,
    format_last_action_report,
    get_last_action_status,
    is_cancel_phrase,
    is_confirm_phrase,
    is_destructive_command,
)
from sprite_tasks import SpriteTaskManager, save_vault_note
from sprite_vision import analyze_screen_with_capture
from sprite_vision_act import see_and_act
from sprite_voice import SpriteMouth, clean_dictation_text, normalize_lang_code
from sprite_whatsapp_bridge import open_whatsapp, read_whatsapp_unread, send_whatsapp_message


@dataclass
class RouteResult:
    """Structured result emitted by SpriteRouter for CLI, MCP, and Holographic HUD."""

    tier: str  # "T1" | "T2" | "T3"
    thought: str
    tool_step: str
    reply: str
    latency_ms: int
    screenshot_b64: str = ""
    targets: list[dict[str, Any]] = field(default_factory=list)
    language: str = "en"
    already_spoken: bool = False
    mode_changed: str = ""


def _format_local_clock(now: datetime | None = None) -> tuple[str, str]:
    """Return exact local time string and date string from Windows clock."""
    current = now or datetime.now().astimezone()
    tz_label = current.tzname() or "Local Time"
    time_str = current.strftime("%I:%M:%S %p").lstrip("0")
    date_str = current.strftime("%A, %B %d, %Y").replace(" 0", " ")
    return f"{time_str} ({tz_label})", date_str


def _strip_wake_prefix(text: str) -> str:
    """Strip optional leading 'Sprite,' / 'Hey Sprite,' or fuzzy 'Spri'/'Bright' greeting."""
    cleaned = text.strip()
    cleaned = re.sub(
        r"^(?:hey\s+|hi\s+|ok\s+|okay\s+|hello\s+)?(?:sprite|spri|bright)\b[\s,!?:.-]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned or text.strip()


def sanitize_spoken_reply(text: str) -> str:
    """Ensure raw JSON blocks or fenced code never reach spoken TTS or the HUD reply box."""
    raw = (text or "").strip()
    if not raw:
        return ""
    cleaned = re.sub(r"```(?:json)?[\s\S]*?```", "", raw).strip()
    cleaned = re.sub(r"\{[^{}]*\"(?:action|steps|text|press_enter)\"[^{}]*\}", "", cleaned).strip()
    if cleaned.startswith("{") and cleaned.endswith("}"):
        cleaned = ""
    return cleaned or "Done."


class SpriteRouter:
    """Fast deterministic T1 / local T2 / deep preset T3 router for Project Sprite."""

    def __init__(
        self,
        brain: SpriteBrain | None = None,
        navigator: SpriteNavigator | None = None,
        knowledge: SpriteKnowledge | None = None,
        tasks: SpriteTaskManager | None = None,
        clipboard: SpriteClipboardMonitor | None = None,
        rag: SpriteLocalRAG | None = None,
        mouth: SpriteMouth | None = None,
        timers: PomodoroTimerManager | None = None,
    ) -> None:
        self.brain = brain or SpriteBrain(prefer="local")
        self.navigator = navigator or SpriteNavigator()
        self.knowledge = knowledge or SpriteKnowledge()
        self.tasks = tasks or SpriteTaskManager()
        self.clipboard = clipboard or SpriteClipboardMonitor()
        self.rag = rag or SpriteLocalRAG()
        self.mouth = mouth
        self.timers = timers or PomodoroTimerManager(tasks=self.tasks)
        self.operating_mode = "companion"
        self._music_prompt_ts: float = 0.0

    @property
    def last_action(self) -> dict[str, Any] | None:
        return get_last_action_status()

    def set_operating_mode(self, mode: str) -> str:
        low = mode.strip().lower()
        if low in ("companion", "code", "focus"):
            self.operating_mode = low
        return self.operating_mode

    def _result(
        self,
        started: float,
        tier: str,
        thought: str,
        tool_step: str,
        reply: str,
        screenshot_b64: str = "",
        targets: list[dict[str, Any]] | None = None,
        language: str | None = None,
        already_spoken: bool = False,
        mode_changed: str = "",
    ) -> RouteResult:
        return RouteResult(
            tier=tier,
            thought=thought,
            tool_step=tool_step,
            reply=reply,
            latency_ms=max(1, int((time.perf_counter() - started) * 1000)),
            screenshot_b64=screenshot_b64,
            targets=targets or [],
            language=normalize_lang_code(language or getattr(self.brain, "active_language", "en")),
            already_spoken=already_spoken,
            mode_changed=mode_changed,
        )

    def _try_daily_and_research_skills(self, cleaned: str, started: float, auto_act: bool) -> RouteResult | None:
        """Execute T1 Action Status, Routines, Lists, Weather, News, Quick Facts, Read-Aloud, Presence, Sim & Quiz before messaging."""
        low = re.sub(r"\s+", " ", cleaned.lower().strip())
        if not low:
            return None

        # 0. Action & Message Status Recall ("did you send it or not?", "was that sent?") (< 5 ms)
        if re.search(
            r"\b(?:did\s+(?:you|u)\s+send(?:\s+(?:it|that|this|the\s+(?:message|msg|text|whatsapp|email|mail)))?(?:\s+or\s+not)?"
            r"|was\s+(?:it|that|the\s+(?:message|email|whatsapp))\s+sent(?:\s+or\s+not)?"
            r"|has\s+(?:it|the\s+(?:message|email))\s+been\s+sent"
            r"|status\s+of\s+(?:my\s+|the\s+)?(?:last\s+)?(?:message|email|whatsapp|action)"
            r"|did\s+that\s+send)\b",
            low,
        ):
            return self._result(
                started,
                "T1",
                "Checking verified message & action delivery state.",
                "T1 Instant · ActionStatus",
                format_last_action_report(),
            )

        # 0b. Follow-up choice after generic 'play music' prompt
        if (time.time() - self._music_prompt_ts) < 45.0:
            norm_choice = low.rstrip("?.! ")
            if norm_choice in (
                "chill lo-fi",
                "chill lofi",
                "lo-fi",
                "lofi",
                "lo-fi beats",
                "upbeat focus",
                "upbeat focus music",
                "focus beats",
                "focus music",
                "tamil",
                "tamil tracks",
                "tamil songs",
                "tamil music",
                "telugu",
                "telugu tracks",
                "telugu songs",
                "telugu music",
                "hindi",
                "hindi songs",
                "bollywood",
                "jazz",
            ) or re.match(r"^(?:play\s+)?(?:chill\s+lo-fi|focus\s+beats|tamil|telugu)(?:\s+(?:tracks|songs|music|beats))?$", norm_choice):
                self._music_prompt_ts = 0.0
                play_res = play_youtube_direct(cleaned, dry_run=not auto_act)
                return self._result(started, "T1", f"Playing requested music vibe '{cleaned}'.", "T1 Instant · youtube_play", play_res["summary"])

        # 0c. Alexa-Style Daily Routines ("good morning", "study mode", "coding mode", "good night")
        routine_name = detect_routine_name(cleaned)
        if routine_name is not None:
            rt_res = run_routine(routine_name, router=self, auto_act=auto_act)
            return self._result(
                started,
                "T1",
                f"Executed Alexa-style '{routine_name}' routine.",
                f"T1 Routine · {routine_name}",
                rt_res["summary"],
                mode_changed=str(rt_res.get("mode_changed") or ""),
            )

        # 0d. Persistent Shopping & To-Do Lists (vault/lists.md)
        list_res = manage_list_command(cleaned, sync_cloud=auto_act)
        if list_res is not None:
            return self._result(
                started,
                "T1",
                f"Updated Sprite list ({list_res['action']}).",
                f"T1 List · {list_res['action']}",
                str(list_res["summary"]),
            )

        # 0e. Live Weather (wttr.in, defaults to Madurai)
        if re.search(r"\b(?:weather|temperature|will\s+it\s+rain|rain\s+forecast|forecast\s+today)\b", low):
            city = "Madurai"
            m_city = re.search(
                r"\b(?:weather|temperature|forecast)\s+(?:in|for|at)\s+([a-zA-Z][a-zA-Z\s.-]{1,30}?)(?:\s+(?:today|now|tonight|right\s+now))?$",
                cleaned,
                re.IGNORECASE,
            )
            if m_city:
                city = m_city.group(1).strip()
            w_res = get_live_weather(city=city, dry_run=not auto_act)
            return self._result(started, "T1", f"Checked live weather for {city}.", "T1 Skill · Weather", str(w_res["summary"]))

        # 0f. News Headlines (Google News RSS)
        if re.match(
            r"^(?:what'?s\s+the\s+news(?:\s+today)?|daily\s+briefing|latest\s+news|top\s+(?:news|headlines)|news\s+headlines|tech\s+news|technology\s+news|ai\s+news|read\s+(?:me\s+)?(?:the\s+)?news)$",
            low.rstrip("?.! "),
        ):
            topic = "technology" if ("tech" in low or "ai " in low) else ""
            n_res = get_news_headlines(topic=topic, limit=4, dry_run=not auto_act)
            return self._result(started, "T1", f"Fetched RSS headlines ({topic or 'general'}).", "T1 Skill · News", str(n_res["summary"]))

        # 0g. Quick Facts: Currency/Unit Conversions, AST Math, Definitions & 5-Language Translations
        qf_res = quick_fact_lookup(cleaned, allow_network=auto_act)
        if qf_res is not None:
            return self._result(started, "T1", f"Resolved {qf_res['kind']} deterministically.", f"T1 Skill · {qf_res['kind']}", str(qf_res["summary"]))

        # 0h. Story / Clipboard / Document Read Aloud
        read_res = read_aloud_source(cleaned)
        if read_res is not None:
            return self._result(started, "T1", f"Loaded {read_res['source']} for spoken playback.", "T1 Skill · ReadAloud", str(read_res["summary"]))

        # 0i. Presence Sync & Meeting Automation
        if any(k in low for k in ("sync presence", "sync my presence", "update my presence", "check presence")):
            p_res = sync_presence_state(background=auto_act)
            return self._result(started, "T1", "Synced live PC presence to SQLite & encrypted Supabase.", "T1 Presence · sync", str(p_res["summary"]))
        if any(k in low for k in ("am i in a meeting", "detect meeting", "check active call", "in a call")):
            call = detect_active_video_call()
            msg = (
                f"Yes, active {call['platform']} call detected ({call['window_title'][:70]})."
                if call["in_call"]
                else "No active Zoom, Meet, or Teams video call detected right now."
            )
            return self._result(started, "T1", "Scanned desktop windows for active video calls.", "T1 Presence · call_detect", msg)
        m_meet_note = re.match(r"^(?:log\s+meeting\s+note|add\s+meeting\s+(?:note|action\s+item))\s*[:,-]?\s+(.+)$", cleaned, re.IGNORECASE)
        if m_meet_note:
            mn = add_meeting_note(m_meet_note.group(1).strip())
            return self._result(started, "T1", "Logged meeting action item.", "T1 Meeting · note", str(mn["summary"]))
        if low in ("start meeting", "start meeting mode", "meeting mode", "start call summary"):
            ms = start_meeting_session(dry_run=not auto_act)
            return self._result(started, "T1", "Activated live meeting logger & synced presence.", "T1 Meeting · start", str(ms["summary"]))
        if any(k in low for k in ("summarize meeting", "end meeting", "finish meeting", "meeting summary")):
            msum = summarize_and_close_meeting()
            return self._result(started, "T1", "Summarized meeting action items into vault/meetings.", "T1 Meeting · summary", str(msum["summary"]))

        # 0j. Lightweight Simulation & Research Guide (avoids heavy local RAM sims)
        if re.search(
            r"\b(?:simulators?|simulations?|wokwi|robotbenchmark)\b|\bsimulate\s+.+\b",
            low,
        ):
            sim_res = find_lightweight_simulations(cleaned)
            return self._result(started, "T1", "Selected lightweight browser/cloud simulation guide.", "T1 Research · SimulationGuide", str(sim_res["summary"]))

        # 0k. Dynamic Project-Based Quiz Generator (excludes ECE textbooks)
        if re.search(r"\b(?:quiz\s+me|project\s+quiz|technical\s+quiz|ask\s+me\s+(?:a\s+)?(?:project|technical|interview)\s+question)\b", low):
            topic = re.sub(
                r"^(?:quiz\s+me(?:\s+on)?|project\s+quiz(?:\s+on)?|technical\s+quiz(?:\s+on)?|ask\s+me\s+(?:a\s+)?(?:project|technical|interview)\s+questions?(?:\s+on|\s+about)?)\s*",
                "",
                cleaned,
                flags=re.IGNORECASE,
            ).strip()
            q_res = generate_project_quiz(topic=topic, num_questions=2, use_llm=False, rag=self.rag)
            return self._result(started, "T1", "Generated targeted project quiz from non-ECE workspace docs.", "T1 RAG · ProjectQuiz", str(q_res["summary"]))

        # 0m. Hybrid Online/Offline Privacy Toggle
        norm_close = low.rstrip("?.! ")
        if any(k in norm_close for k in ("local only mode", "local-only mode", "go offline", "offline mode")):
            from sprite_network import set_local_only_mode

            ns_res = set_local_only_mode(True)
            return self._result(started, "T1", "Enabled manual LOCAL_ONLY_MODE.", "T1 Privacy · LOCAL-ONLY LOCKED", str(ns_res["message"]))
        if any(k in norm_close for k in ("go online", "hybrid mode", "online mode")):
            from sprite_network import set_local_only_mode

            ns_res = set_local_only_mode(False)
            return self._result(started, "T1", "Restored Hybrid Online/Offline mode.", "T1 Privacy · Hybrid", str(ns_res["message"]))
        if norm_close in ("network status", "privacy status", "connection status"):
            from sprite_network import get_network_status

            st = get_network_status(force_refresh=True)
            return self._result(started, "T1", "Reported hybrid connectivity status.", "T1 Network · status", f"Active mode: {st['badge']} (online={st['online']}, local_only={st['local_only']}).")

        # 0l. Headless Terminal / Exit Commands (no legacy GUI overlay dependencies)
        if norm_close in ("close overlay", "hide overlay", "close pill", "hide pill", "dismiss overlay"):
            return self._result(started, "T1", "Overlay disabled in headless terminal mode.", "T1 Window · close_overlay", "Headless terminal mode active — no GUI overlay is running.")

        if norm_close in ("hide sprite", "hide window", "minimize sprite", "hide hud", "send sprite to tray"):
            return self._result(started, "T1", "Terminal mode has no GUI tray window.", "T1 Window · hide_sprite", "Sprite is running in headless terminal mode.")

        if norm_close in ("exit sprite", "close sprite", "quit sprite", "shutdown sprite", "stop listening"):
            return self._result(started, "T1", "Clean terminal exit requested.", "T1 Window · exit_sprite", "Closing Sprite cleanly now.")

        return None

    def _try_tier1(self, raw_text: str, started: float, auto_act: bool) -> RouteResult | None:
        cleaned = _strip_wake_prefix(raw_text)
        low = re.sub(r"\s+", " ", cleaned.lower().strip())
        if not low:
            return None

        skill_res = self._try_daily_and_research_skills(cleaned, started, auto_act=auto_act)
        if skill_res is not None:
            return skill_res

        # 1. Exact System Time / Date / Day of Week (< 5 ms)
        if re.search(
            r"\b(what\s+time\s+is\s+it|current\s+time|time\s+now|what'?s\s+the\s+time|tell\s+me\s+the\s+time)\b",
            low,
        ):
            t_str, d_str = _format_local_clock()
            return self._result(
                started,
                "T1",
                "Reading exact local system clock.",
                "T1 Instant · datetime.now()",
                f"It is {t_str} on {d_str}.",
            )

        if re.search(
            r"\b(today'?s\s+date|what\s+is\s+the\s+date|what\s+date\s+is\s+it|current\s+date|what\s+day\s+is\s+it|day\s+of\s+(?:the\s+)?week)\b",
            low,
        ):
            t_str, d_str = _format_local_clock()
            return self._result(
                started,
                "T1",
                "Reading exact local system calendar.",
                "T1 Instant · datetime.now()",
                f"Today is {d_str}, and the time is {t_str}.",
            )

        # 2. Dictation cleanup & typing
        dict_match = re.match(r"^(?:dictate|type\s+this|type)\s*[:,-]?\s+(.+)$", cleaned, re.IGNORECASE)
        if dict_match:
            spoken = dict_match.group(1).strip()
            formatted = clean_dictation_text(spoken)
            if not auto_act:
                return self._result(
                    started,
                    "T1",
                    "Cleaned spoken dictation (dry-run).",
                    "T1 Instant · clean_dictation_text",
                    f"Dictation ready: {formatted}",
                )
            typed_res = self.navigator.type_text(formatted, press_enter=False)
            return self._result(
                started,
                "T1",
                "Cleaned dictation fillers and typed into active window.",
                "T1 Instant · clean_dictation_text + type_text",
                f"Typed: {formatted} ({typed_res})",
            )

        # 3. Accessibility toggles
        if "toggle narrator" in low or "windows narrator" in low or low == "narrator":
            res = SpriteMouth.toggle_narrator() if auto_act else "Dry-run: Narrator toggle."
            return self._result(started, "T1", "Toggling Windows Narrator.", "T1 Instant · toggle_narrator", res)

        if "voice access" in low:
            res = SpriteMouth.launch_voice_access() if auto_act else "Dry-run: Windows Voice Access."
            return self._result(started, "T1", "Launching Windows Voice Access.", "T1 Instant · launch_voice_access", res)

        # 4. System telemetry, Dell G15 GPU 0 vitals & memory governor
        if any(
            k in low
            for k in (
                "balance memory",
                "optimize memory",
                "optimize ram",
                "optimize gpu",
                "free up ram",
                "clear vram",
                "trim memory",
            )
        ):
            opt = optimize_memory_and_gpu(force=True)
            return self._result(started, "T1", "Ran balanced RAM & GPU 0 VRAM governor.", "T1 Instant · optimize_memory", opt["summary"])

        if any(
            k in low
            for k in (
                "system status",
                "system stats",
                "laptop stats",
                "hardware stats",
                "hardware vitals",
                "vitals",
                "gpu temp",
                "gpu temperature",
                "telemetry",
                "vram",
                "gpu usage",
                "cpu usage",
                "battery status",
            )
        ):
            vitals = get_system_vitals()
            return self._result(started, "T1", "Sampling Dell G15 CPU, RAM, Battery, and RTX 3050 GPU vitals.", "T1 Instant · vitals", vitals["summary"])

        # 4b. Contacts: save/remember/add phone or email, Google CSV import, People API sync, lookup (< 30 ms)
        contact_res = self._try_contact_command(cleaned, started)
        if contact_res is not None:
            return contact_res

        # 5. Memory save
        mem_match = re.match(r"^(?:remember\s+that|note\s+that|save\s+memory)\s+(.+)$", cleaned, re.IGNORECASE)
        if mem_match:
            msg = remember_fact(mem_match.group(1).strip())
            return self._result(started, "T1", "Saving note into Sprite memory.", "T1 Instant · remember_fact", msg)

        # 6. Named multi-timers, Pomodoro focus timers, alarms & status (< 10 ms)
        timer_req = parse_timer_request(cleaned)
        if timer_req is not None:
            dur, label, kind = timer_req
            if kind == "status":
                return self._result(
                    started,
                    "T1",
                    "Checked all active running timers.",
                    "T1 Instant · PomodoroTimerManager",
                    self.timers.summarize_timers(),
                )
            if kind == "cancel_all":
                stopped_list = self.timers.cancel_all()
                reply = (
                    f"Cancelled all {len(stopped_list)} active timer(s)."
                    if stopped_list
                    else "No active timers are currently running."
                )
                return self._result(started, "T1", "Cancelled all active timers.", "T1 Instant · PomodoroTimerManager", reply)
            if kind == "cancel_named":
                cancelled = self.timers.cancel_by_label(label)
                reply = (
                    f"Cancelled {cancelled['label']} ({cancelled['formatted']} was left)."
                    if cancelled
                    else f"No active timer matching '{label}' is running."
                )
                return self._result(started, "T1", f"Cancelled named timer '{label}'.", "T1 Instant · PomodoroTimerManager", reply)
            if kind == "cancel":
                cancelled = self.timers.cancel_active()
                reply = (
                    f"Cancelled {cancelled.get('kind', 'timer')}: {cancelled['label']}."
                    if cancelled
                    else "No active timer or alarm is currently running."
                )
                return self._result(started, "T1", "Cancelled active timer/alarm.", "T1 Instant · PomodoroTimerManager", reply)
            item = self.timers.start_timer(dur, label=label, kind=kind)
            if kind == "alarm_clock" and auto_act:
                try:
                    import os

                    os.startfile("ms-clock:")  # type: ignore[attr-defined]
                except Exception:
                    pass
            kind_word = "alarm" if "alarm" in kind else "timer"
            return self._result(
                started,
                "T1",
                f"Scheduled non-blocking {kind} ({dur}).",
                f"T1 Instant · {kind_word}",
                f"Set {item['label']} ({item['formatted']} remaining).",
            )

        # 7. Alexa-Style Smart Music Choice & Auto-Play YouTube Playback (runs BEFORE generic search/app match!)
        if is_generic_music_request(cleaned):
            self._music_prompt_ts = time.time()
            return self._result(
                started,
                "T1",
                "Asked user to pick a music vibe before opening playback.",
                "T1 Skill · music_choice",
                MUSIC_CHOICE_PROMPT,
            )

        yt_play_req = extract_youtube_play_query(cleaned)
        if yt_play_req is not None:
            yt_query, is_yt_music = yt_play_req
            self._music_prompt_ts = 0.0
            play_res = play_youtube_direct(yt_query, music_mode=is_yt_music, dry_run=not auto_act)
            return self._result(
                started,
                "T1",
                f"Playing '{yt_query}' directly on {'YouTube Music' if is_yt_music else 'YouTube'}.",
                "T1 Skill · youtube_music" if is_yt_music else "T1 Skill · youtube_play",
                str(play_res["summary"]),
            )

        # 7b. Browser quick search
        search_match = re.match(
            r"^(?:search\s+(google|youtube|github|bing|wikipedia)\s+(?:for\s+)?|google\s+|youtube\s+)(.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if search_match:
            engine = (search_match.group(1) or ("youtube" if low.startswith("youtube ") else "google")).lower()
            query = search_match.group(2).strip()
            res = self.navigator.search_browser(engine, query, dry_run=not auto_act)
            return self._result(
                started,
                "T1",
                f"Opening {engine} search directly in browser.",
                f"T1 Instant · search_browser({engine})",
                res,
            )

        # 8. Direct App / Website Open (< 150 ms; guard against natural-language media phrases)
        open_match = re.match(
            r"^(?:open|launch|start|go\s+to|visit|browse)\s+(?:the\s+)?(.+?)(?:\s+(?:app|website|site|browser))?$",
            cleaned,
            re.IGNORECASE,
        )
        if open_match:
            target = open_match.group(1).strip().strip(".")
            target_low = target.lower()
            if (
                target_low in self.navigator.DIRECT_WEBSITE_MAP
                or target_low.startswith(("http://", "https://"))
                or ("." in target_low and " " not in target_low and not target_low.endswith(".exe"))
            ):
                res = self.navigator.open_url(target, dry_run=not auto_act)
                return self._result(
                    started,
                    "T1",
                    f"Direct website fast-path for '{target}'.",
                    "T1 Instant · open_url",
                    res,
                )
            resolved_app, _ = self.navigator.resolve_app_target(target)
            media_words = {"and", "play", "song", "songs", "music", "video", "videos"}
            target_words = set(target_low.split())
            if media_words.intersection(target_words) and "youtube" in target_words and not resolved_app:
                play_res = play_youtube_direct("top trending songs", dry_run=not auto_act)
                return self._result(started, "T1", "Redirected YouTube media phrase to YouTube playback.", "T1 Skill · youtube_play", str(play_res["summary"]))
            if resolved_app or target_low in self.navigator.DIRECT_APP_MAP or (len(target.split()) <= 3 and not media_words.intersection(target_words)):
                res = self.navigator.open_app(target, dry_run=not auto_act)
                return self._result(
                    started,
                    "T1",
                    f"Direct application fast-path for '{target}'.",
                    "T1 Instant · open_app",
                    res,
                )

        # 9. Quick media, desktop minimize, lock, window controls, brightness & volume (< 30 ms)
        if any(p in low for p in ("pause music", "play / pause music", "play/pause music", "play pause music", "resume music", "pause media", "play media", "toggle music", "play/pause")):
            res = execute_quick_media_action("play_pause", dry_run=not auto_act)
            return self._result(started, "T1", "Toggling system media playback.", "T1 Instant · play_pause", res)
        if any(p in low for p in ("next song", "next track", "skip song", "skip track")):
            res = execute_quick_media_action("next_track", dry_run=not auto_act)
            return self._result(started, "T1", "Skipping to next media track.", "T1 Instant · next_track", res)
        if any(p in low for p in ("previous song", "prev song", "previous track", "prev track")):
            res = execute_quick_media_action("prev_track", dry_run=not auto_act)
            return self._result(started, "T1", "Returning to previous media track.", "T1 Instant · prev_track", res)
        if any(p in low for p in ("minimize all windows", "minimise all windows", "minimize everything", "show desktop")):
            res = execute_quick_media_action("minimize_all", dry_run=not auto_act)
            return self._result(started, "T1", "Minimizing all open windows (Win+D).", "T1 Instant · minimize_all", res)
        if any(p in low for p in ("lock screen", "lock my screen", "lock laptop", "lock my laptop", "lock pc", "lock workstation")):
            res = self.navigator.power_action("lock") if auto_act else "Dry-run: Lock workstation."
            return self._result(started, "T1", "Locking Windows workstation.", "T1 Instant · lock_screen", res)

        if low in ("minimize", "minimize window", "minimise window"):
            res = self.navigator.window_action("minimize") if auto_act else "Dry-run: minimize."
            return self._result(started, "T1", "Minimizing active window.", "T1 Instant · window_action", res)
        if low in ("maximize", "maximize window", "maximise window"):
            res = self.navigator.window_action("maximize") if auto_act else "Dry-run: maximize."
            return self._result(started, "T1", "Maximizing active window.", "T1 Instant · window_action", res)
        if low in ("close window", "close this window"):
            res = self.navigator.window_action("close") if auto_act else "Dry-run: close window."
            return self._result(started, "T1", "Closing active window.", "T1 Instant · window_action", res)
        if "snap left" in low or "snap window left" in low:
            res = self.navigator.window_action("snap_left") if auto_act else "Dry-run: snap left."
            return self._result(started, "T1", "Snapping active window left.", "T1 Instant · window_action", res)
        if "snap right" in low or "snap window right" in low:
            res = self.navigator.window_action("snap_right") if auto_act else "Dry-run: snap right."
            return self._result(started, "T1", "Snapping active window right.", "T1 Instant · window_action", res)

        bright_match = re.search(r"\bbrightness\s+(?:to\s+)?(\d{1,3})\s*%?", low)
        if bright_match:
            pct = int(bright_match.group(1))
            res = self.navigator.set_brightness(pct) if auto_act else f"Dry-run: brightness {pct}%."
            return self._result(started, "T1", f"Setting display brightness to {pct}%.", "T1 Instant · set_brightness", res)

        setting_match = re.match(r"^(?:open\s+)?(wifi|wi-fi|bluetooth|display|sound|power|battery)\s+settings$", low)
        if setting_match:
            area = setting_match.group(1)
            res = self.navigator.open_system_setting(area) if auto_act else f"Dry-run: open {area} settings."
            return self._result(started, "T1", f"Opening Windows {area} settings.", "T1 Instant · open_system_setting", res)
        if low in ("switch window", "next window", "alt tab"):
            res = self.navigator.window_action("switch") if auto_act else "Dry-run: switch window."
            return self._result(started, "T1", "Switching foreground window.", "T1 Instant · window_action", res)

        focus_match = re.match(r"^(?:focus|switch\s+to)\s+(.+)$", cleaned, re.IGNORECASE)
        if focus_match:
            win_target = focus_match.group(1).strip()
            res = self.navigator.focus_window(win_target) if auto_act else f"Dry-run: focus {win_target}."
            return self._result(started, "T1", f"Focusing window matching '{win_target}'.", "T1 Instant · focus_window", res)

        if low.startswith("scroll up"):
            res = self.navigator.scroll("up") if auto_act else "Dry-run: scroll up."
            return self._result(started, "T1", "Scrolling viewport upward.", "T1 Instant · scroll", res)
        if low.startswith("scroll down"):
            res = self.navigator.scroll("down") if auto_act else "Dry-run: scroll down."
            return self._result(started, "T1", "Scrolling viewport downward.", "T1 Instant · scroll", res)

        if "volume up" in low or "turn up volume" in low or "turn up the volume" in low:
            res = execute_quick_media_action("volume_up", dry_run=not auto_act)
            return self._result(started, "T1", "Increasing Windows audio volume.", "T1 Instant · volume", res)
        if "volume down" in low or "turn down volume" in low or "turn down the volume" in low:
            res = execute_quick_media_action("volume_down", dry_run=not auto_act)
            return self._result(started, "T1", "Decreasing Windows audio volume.", "T1 Instant · volume", res)
        if low in ("mute", "mute volume", "unmute", "unmute volume", "volume mute"):
            res = execute_quick_media_action("volume_mute", dry_run=not auto_act)
            return self._result(started, "T1", "Toggling system audio mute.", "T1 Instant · volume", res)

        if "take a screenshot" in low or low == "screenshot":
            path = self.navigator.take_screenshot()
            return self._result(started, "T1", "Captured desktop screenshot.", "T1 Instant · take_screenshot", f"Saved screenshot to {path}.")

        # 10. Clipboard / local RAG search
        if "search clipboard" in low or "what did i copy" in low or "clipboard history" in low:
            q = re.sub(r"^(?:search\s+clipboard(?:\s+for)?|what\s+did\s+i\s+copy|clipboard\s+history)\s*", "", cleaned, flags=re.I).strip()
            rows = self.clipboard.search(q, limit=5)
            reply = "Recent clipboard entries:\n" + "\n".join(f"- {r['text'][:120]}" for r in rows) if rows else "Clipboard history is empty."
            return self._result(started, "T1", "Querying encrypted clipboard buffer.", "T1 Instant · clipboard.search", reply)

        rag_match = re.match(r"^(?:search\s+(?:vault|docs|notes|rag)(?:\s+for)?)\s+(.+)$", cleaned, re.IGNORECASE)
        if rag_match:
            q = rag_match.group(1).strip()
            hits = self.rag.search(q, limit=4)
            reply = (
                "Vault matches:\n" + "\n".join(f"- {h['source']}: {h['snippet'][:140]}" for h in hits)
                if hits
                else f"No matching notes found in vault for '{q}'."
            )
            return self._result(started, "T1", f"Searching local vault RAG for '{q}'.", "T1 Instant · SpriteLocalRAG", reply)

        return None

    def _try_tier3(self, raw_text: str, started: float) -> RouteResult | None:
        cleaned = _strip_wake_prefix(raw_text)
        low = cleaned.lower().strip()

        if any(k in low for k in ("morning brief", "daily brief", "briefing")):
            out = self.tasks.run_preset_agent("morning_brief", cleaned)
            return self._result(
                started,
                "T3",
                "Executed Morning Brief agent and saved note to vault/inbox.",
                "T3 Deep · morning_brief",
                out["speech"],
            )

        if low.startswith("deep research") or low.startswith("research "):
            topic = re.sub(r"^(?:deep\s+)?research\s+(?:about|on)?\s*", "", cleaned, flags=re.IGNORECASE).strip()
            out = self.tasks.run_preset_agent("deep_research", topic or cleaned)
            return self._result(
                started,
                "T3",
                f"Compiled local RAG + ArXiv + Wikipedia research report for '{topic or cleaned}'.",
                "T3 Deep · deep_research",
                out["speech"],
            )

        if any(k in low for k in ("code assistant", "review workspace", "scan workspace", "code audit")):
            topic = re.sub(r"^(?:run\s+)?code\s+(?:assistant|audit)\s*", "", cleaned, flags=re.IGNORECASE).strip()
            out = self.tasks.run_preset_agent("code_assistant", topic)
            return self._result(
                started,
                "T3",
                "Indexed project modules and generated Code Assistant note.",
                "T3 Deep · code_assistant",
                out["speech"],
            )

        if any(k in low for k in ("inspect git", "git status", "git workspace", "git branch", "recent commits")):
            info = inspect_git_workspace()
            if info.get("is_git_repo"):
                mods = ", ".join(info.get("modified_files", [])[:5]) or "clean tree"
                reply = f"{info['summary']} Modified: {mods}."
            else:
                reply = str(info.get("summary") or "Checked workspace.")
            return self._result(started, "T3", "Inspected git repository status and recent commits.", "T3 CodeOps · Git", reply)

        code_q = re.match(r"^(?:search\s+code(?:\s+for)?|search\s+codebase(?:\s+for)?|find\s+in\s+code)\s+(.+)$", cleaned, re.IGNORECASE)
        if code_q:
            q = code_q.group(1).strip()
            res = search_local_code(q, max_matches=6)
            hits = res.get("matches") or []
            reply = (
                f"{res['summary']} Top hits: " + "; ".join(f"{h['file']}:{h['line']} ({h['snippet'][:60]})" for h in hits[:3])
                if hits
                else str(res.get("summary") or f"No matches for '{q}'.")
            )
            return self._result(started, "T3", f"Searched local codebase for '{q}'.", "T3 CodeOps · Search", reply)

        if any(k in low for k in ("row level ml", "row-level ml", "anomaly scan", "audit csv", "profile csv")):
            path_arg = re.sub(
                r"^(?:run\s+)?(?:row[- ]level\s+ml|anomaly\s+scan|audit\s+csv|profile\s+csv)\s*(?:on)?\s*",
                "",
                cleaned,
                flags=re.IGNORECASE,
            ).strip()
            out = self.tasks.run_preset_agent("row_level_ml", path_arg)
            return self._result(
                started,
                "T3",
                "Ran pure-Python row-level tabular audit and saved vault report.",
                "T3 Deep · row_level_ml",
                out["speech"],
            )

        if any(k in low for k in ("scheduled monitor", "run monitor", "system monitor", "audit system")):
            out = self.tasks.run_preset_agent("scheduled_monitor", cleaned)
            return self._result(
                started,
                "T3",
                "Ran Scheduled System Monitor and logged SPRITE_TASKS.md progress.",
                "T3 Deep · scheduled_monitor",
                out["speech"],
            )

        wiki_match = re.match(r"^(?:wikipedia|wiki)\s+(?:search\s+)?(.+)$", cleaned, re.IGNORECASE)
        if wiki_match:
            topic = wiki_match.group(1).strip()
            summary = self.knowledge.get_wikipedia(topic, lang=getattr(self.brain, "active_language", "en"))
            return self._result(started, "T3", f"Fetched Wikipedia summary for '{topic}'.", "T3 Deep · Wikipedia", summary)

        arxiv_match = re.match(r"^(?:arxiv|papers?\s+on)\s+(.+)$", cleaned, re.IGNORECASE)
        if arxiv_match:
            topic = arxiv_match.group(1).strip()
            papers = self.knowledge.search_arxiv(topic, max_results=3)
            reply = (
                "Top ArXiv papers:\n" + "\n".join(f"- {p['title']} ({p['published']})" for p in papers)
                if papers
                else f"No ArXiv papers matched '{topic}'."
            )
            return self._result(started, "T3", f"Searched ArXiv for '{topic}'.", "T3 Deep · ArXiv", reply)

        gh_match = re.match(r"^(?:search\s+github|github\s+repos?)\s+(?:for\s+)?(.+)$", cleaned, re.IGNORECASE)
        if gh_match:
            q = gh_match.group(1).strip()
            repos = search_github_repos(q, max_results=3)
            reply = (
                "GitHub repositories:\n" + "\n".join(f"- {r['full_name']} ({r['stars']} stars)" for r in repos)
                if repos
                else f"No GitHub repositories matched '{q}'."
            )
            return self._result(started, "T3", f"Queried GitHub public index for '{q}'.", "T3 Deep · GitHub", reply)

        return None

    def _is_vision_goal(self, cleaned: str) -> bool:
        low = cleaned.lower()
        vision_triggers = (
            "see and act",
            "look at my screen",
            "what is on my screen",
            "what's on my screen",
            "describe my screen",
            "click ",
            "double click",
            "right click",
            "type into",
            "on screen",
            "screen vision",
        )
        return any(t in low for t in vision_triggers)

    def _is_what_i_see_goal(self, cleaned: str) -> bool:
        low = cleaned.lower().strip()
        triggers = (
            "what am i looking at",
            "what i am looking at",
            "what am i seeing",
            "what's on my screen",
            "what is on my screen",
            "what's on screen",
            "what is on screen",
            "look at my screen",
            "explain what i'm looking at",
            "explain what im looking at",
            "read my screen",
        )
        return any(t in low for t in triggers)

    def _is_camera_goal(self, cleaned: str) -> bool:
        low = cleaned.lower().strip()
        if low in ("cam", "camera", "take a selfie", "selfie"):
            return True
        if re.search(r"\b(?:open|start|launch|show|access|check|use|turn\s+on|look\s+through)\s+(?:my\s+|the\s+)?cam(?:era)?\b", low):
            return True
        cam_triggers = (
            "what do you see on camera",
            "what are you seeing",
            "look at me",
            "see camera",
            "camera vision",
            "through the camera",
        )
        return any(t in low for t in cam_triggers)

    def _is_singing_goal(self, cleaned: str) -> bool:
        low = cleaned.lower().strip()
        return bool(
            re.match(
                r"^(?:sing\b|please\s+sing\b|can\s+you\s+sing\b)",
                low,
            )
            or any(
                p in low
                for p in ("sing a song", "sing for me", "sing happy birthday", "sing a lullaby", "sing in telugu", "sing in tamil", "sing in malayalam", "sing in kannada")
            )
        )

    def _build_destructive_executor(self, cleaned: str, category: str) -> Any:
        low = cleaned.lower().strip()
        if category == "power":
            for key in ("shutdown", "shut down", "restart", "reboot", "hibernate", "logoff", "log off", "sleep"):
                if key in low:
                    return lambda k=key: self.navigator.power_action(k, confirmed=True)
            return lambda: self.navigator.run_powershell(cleaned, confirmed=True)

        # File/folder deletion phrasing -> extract target path cleanly when natural English is used
        m_del = re.match(
            r"^(?:delete|erase|remove|wipe)\s+(?:the\s+|this\s+)?(?:file|folder|dir|directory)?\s*[\"']?([^\"'\r\n]+?)[\"']?$",
            cleaned.strip(),
            flags=re.IGNORECASE,
        )
        if m_del and not any(tok in low for tok in ("remove-item", "os.remove", "shutil.rmtree", ";", "|")):
            target = m_del.group(1).strip()
            return lambda t=target: self.navigator.delete_local_path(t, confirmed=True)
        return lambda: self.navigator.run_powershell(cleaned, confirmed=True)

    def _try_visual_memory_command(self, cleaned: str, started: float) -> RouteResult | None:
        low = cleaned.lower().strip()
        lang = normalize_lang_code(getattr(self.brain, "active_language", "en"))

        # 1. Visual Enrollment ("remember me", "remember this person/animal/thing as <name>")
        m_me = re.match(r"^remember\s+me(?:\s+as\s+(.+))?$", cleaned, re.IGNORECASE)
        m_ent = re.match(
            r"^remember\s+this\s+(person|animal|pet|thing|object)\s+(?:as|named)\s+(.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if m_me or m_ent:
            if m_me:
                cat = "owner"
                name = (m_me.group(1) or DEFAULT_OWNER_NAME).strip(" .,!?")
            else:
                raw_cat = m_ent.group(1).lower()
                cat = "animal" if raw_cat in ("animal", "pet") else ("thing" if raw_cat in ("thing", "object") else "person")
                name = m_ent.group(2).strip(" .,!?")

            b64_img = ""
            desc = f"Enrolled visual profile for {name} ({cat})."
            bgr = None
            try:
                import cv2
                import numpy as np

                raw_bytes, b64_img, _w, _h = capture_camera_frame()
                bgr = cv2.imdecode(np.frombuffer(raw_bytes, np.uint8), cv2.IMREAD_COLOR)
                cam = analyze_camera_view(
                    prompt=f"Briefly describe the {cat} named {name} visible in this frame.",
                    active_language=lang,
                )
                if cam.get("ok") and cam.get("description"):
                    desc = str(cam["description"])
                    b64_img = cam.get("image_b64") or b64_img
            except Exception as exc:
                desc = f"Saved {name} ({cat}) in memory (camera unavailable: {exc})."

            ENTITY_MEMORY.enroll_entity(name=name, category=cat, description=desc, image_bgr=bgr, sync_cloud=True)
            return self._result(
                started,
                "T2",
                f"Enrolled {cat} '{name}' into sprite_entities.db, vault/entities/, and background Supabase sync.",
                f"EntityMemory · enroll({cat}:{name})",
                f"Got it! I have remembered {name} as {cat}. {desc}",
                screenshot_b64=b64_img,
                language=lang,
            )

        # 2. "Find me" / "who am I" / "can you see me"
        if low in ("find me", "who am i", "can you see me", "do you see me", "recognize me"):
            cam = analyze_camera_view(
                prompt="Look through the camera, spot the person present, and describe them clearly.",
                active_language=lang,
            )
            matched = cam.get("matched_entities") or []
            if matched:
                top = matched[0]
                reply = f"Found you, {top['name']}! {cam.get('description', '')}".strip()
            else:
                reply = str(cam.get("description") or "Camera check complete.")
                if cam.get("faces_detected", 0) > 0:
                    reply += " Say 'Sprite, remember me' so I can lock in your face signature."
            return self._result(
                started,
                "T2",
                "Ran OpenCV Haar/histogram face recognition + webcam vision analysis.",
                "Find Me · Face + Vision",
                reply,
                screenshot_b64=cam.get("image_b64", ""),
                language=lang,
            )
        return None

    def _try_contact_command(self, cleaned: str, started: float) -> RouteResult | None:
        norm = re.sub(
            r"^(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|kindly\s+)+",
            "",
            cleaned.strip(),
            flags=re.IGNORECASE,
        ).strip()
        low = norm.lower()

        if any(k in low for k in ("import my google contacts", "import google contacts", "import contacts csv", "import contacts")):
            imp = import_google_contacts_csv()
            return self._result(started, "T1", "Imported Google Contacts CSV into vault/contacts.json.", "T1 Contacts · import_csv", str(imp.get("message", "")))

        if any(k in low for k in ("sync google contacts", "sync my contacts", "sync contacts")):
            syn = sync_google_contacts_api()
            return self._result(started, "T1", "Checked Google People API contact sync.", "T1 Contacts · sync_api", str(syn.get("message", "")))

        m_lookup = re.match(
            r"^(?:what(?:'s|\s+is)\s+(.+?)(?:'s)?\s+(?:phone|whatsapp|mobile|number|email|contact)|find\s+contact\s+(.+))$",
            norm,
            re.IGNORECASE,
        )
        if m_lookup:
            qname = (m_lookup.group(1) or m_lookup.group(2) or "").strip()
            rec = CONTACTS.resolve_contact(qname)
            if rec:
                parts = [p for p in (rec.get("phone"), rec.get("email")) if p]
                reply = f"{rec['name']}: " + (", ".join(parts) if parts else "saved with no phone or email yet.")
            else:
                reply = f"I couldn't find '{qname}' in contacts yet. Say 'Sprite, import my Google contacts' or 'save {qname}'s number as +91...'."
            return self._result(started, "T1", f"Looked up contact '{qname}'.", "T1 Contacts · resolve", reply)

        for pat in (
            r"^(?:save|remember|add)\s+(?:contact\s+)?([a-zA-Z][a-zA-Z0-9 ._-]{0,40}?)(?:'s)?\s+(?:whatsapp|phone|mobile|number)\s+(?:(?:as|to|is|:)\s+)?([+\d][\d\s\-()]{5,24})$",
            r"^(?:save|remember|add)\s+(?:a\s+)?contact\s+(?:named\s+|for\s+)?([a-zA-Z][a-zA-Z0-9 ._-]{0,40}?)\s+(?:(?:as|to|is|:)\s+)?([+\d][\d\s\-()]{5,24})$",
            r"^(?:save|remember|add)\s+([a-zA-Z][a-zA-Z0-9 ._-]{0,40}?)\s+as\s+(?:a\s+)?contact\s+(?:with\s+)?([+\d][\d\s\-()]{5,24})$",
        ):
            m_phone = re.match(pat, norm, re.IGNORECASE)
            if m_phone:
                rec = CONTACTS.save_contact(name=m_phone.group(1).strip(), phone=m_phone.group(2).strip())
                return self._result(
                    started,
                    "T1",
                    f"Saved contact '{rec['name']}' into vault/contacts.json, EntityMemory, and Supabase.",
                    "T1 Contacts · save_contact",
                    f"Saved {rec['name']}'s number as {rec['phone']}.",
                )

        m_email = re.match(
            r"^(?:save|remember|add)\s+(?:contact\s+)?([a-zA-Z][a-zA-Z0-9 ._-]{0,40}?)(?:'s)?\s+email\s+(?:(?:as|to|is|:)\s+)?([^\s]+@[^\s]+)$",
            norm,
            re.IGNORECASE,
        )
        if m_email:
            rec = CONTACTS.save_contact(name=m_email.group(1).strip(), email=m_email.group(2).strip())
            return self._result(
                started,
                "T1",
                f"Saved email for '{rec['name']}' into vault/contacts.json.",
                "T1 Contacts · save_contact",
                f"Saved {rec['name']}'s email as {rec['email']}.",
            )
        return None

    def _try_comms_and_workspace_command(self, cleaned: str, started: float, auto_act: bool) -> RouteResult | None:
        cleaned = re.sub(
            r"^(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|kindly\s+)+",
            "",
            cleaned.strip(),
            flags=re.IGNORECASE,
        ).strip()
        low = cleaned.lower().strip()

        # 1. Contacts (delegated cleanly to shared Tier 1 helper)
        contact_res = self._try_contact_command(cleaned, started)
        if contact_res is not None:
            return contact_res

        # 2. Explicit Gmail with subject (supports upfront "confirm send email ...")
        m_em_sub = re.match(
            r"^(confirm(?:ed)?(?:\s+and)?\s+)?send\s+(?:an?\s+)?(?:email|gmail|mail)\s+to\s+([^\s]+(?:\s+[^\s]+)?)\s+(?:with\s+)?subject\s+(.+?)\s+(?:saying|body|message|:)\s+(.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if m_em_sub:
            upfront_em = bool(m_em_sub.group(1))
            raw_to, sub, body = m_em_sub.group(2).strip(), m_em_sub.group(3).strip(" '\""), m_em_sub.group(4).strip()
            resolved_c = CONTACTS.resolve_contact(raw_to) if "@" not in raw_to else None
            target_to = str(resolved_c.get("email") or raw_to) if resolved_c else raw_to
            gm_send = send_gmail_message(to=target_to, subject=sub, body=body, confirmed=upfront_em, dry_run=not auto_act)
            return self._result(
                started,
                "T1",
                f"{'Dispatched upfront-confirmed' if upfront_em else 'Held'} outgoing Gmail to '{target_to}'.",
                f"Gmail · {'sent' if upfront_em else gm_send.get('action_id', 'pending')}",
                str(gm_send.get("message") or ""),
            )

        # 3. Tone-aware Message Composer & Natural Casual WhatsApp/Gmail Parser
        intent = parse_message_intent(cleaned, contact_book=CONTACTS)
        if intent is not None:
            if "redraft_tone" in intent:
                redrafted = redraft_last_message(intent["redraft_tone"], contact_book=CONTACTS, use_llm=True)
                if redrafted is not None:
                    return self._result(
                        started,
                        "T2",
                        f"Re-drafted {redrafted['channel']} message to {redrafted['recipient']} in {redrafted['tone']} tone.",
                        f"Messenger · redraft ({redrafted['tone']})",
                        str(redrafted["message"]),
                    )
            else:
                upfront_c = bool(intent.get("upfront_confirmed", False))
                comp = compose_and_send_message(
                    recipient=intent["recipient"],
                    topic=intent["topic"],
                    channel=intent["channel"],
                    tone=intent["tone"],
                    confirmed=upfront_c,
                    contact_book=CONTACTS,
                    dry_run=not auto_act,
                    use_llm=True,
                    is_tenglish=bool(intent.get("is_tenglish", False)),
                )
                return self._result(
                    started,
                    "T2",
                    f"Composed {comp['tone']} {comp['channel']} message to {comp['recipient']} ({'sent upfront' if upfront_c else 'awaiting confirm'}).",
                    f"Messenger · {comp['channel']} ({'sent' if upfront_c else comp['tone']})",
                    str(comp["message"]),
                )

        # 4. WhatsApp open / read
        if low in ("open whatsapp", "launch whatsapp", "start whatsapp", "check whatsapp"):
            res = open_whatsapp(dry_run=not auto_act)
            return self._result(started, "T1", "Launching/focusing WhatsApp.", "WhatsApp · open", str(res.get("message", "Opened WhatsApp.")))

        if any(
            p in low
            for p in (
                "check my whatsapp messages",
                "read my whatsapp",
                "read whatsapp",
                "read whatsapp messages",
                "check whatsapp messages",
                "unread whatsapp",
            )
        ):
            res = read_whatsapp_unread(capture_vision=auto_act, dry_run=not auto_act)
            return self._result(
                started,
                "T2",
                "Brought WhatsApp forward and summarized unread chats via vision.",
                "WhatsApp · read_unread",
                str(res.get("summary") or "Checked WhatsApp."),
                screenshot_b64=str(res.get("screenshot_b64") or ""),
            )

        # 5. Gmail read / search
        if low in (
            "check my gmail",
            "check gmail",
            "open my gmail",
            "read my unread emails",
            "check unread emails",
            "read unread emails",
            "check my emails",
            "read my emails",
        ):
            gm = read_gmail_summary(query="is:unread", capture_vision=auto_act, dry_run=not auto_act)
            return self._result(started, "T2", "Checked Gmail unread summary.", f"Gmail · {gm.get('mode', 'bridge')}", str(gm.get("summary") or ""))

        m_gm_search = re.match(
            r"^(?:search\s+gmail\s+(?:for\s+)?|find\s+emails?\s+(?:about|from|for)\s+)(.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if m_gm_search:
            q = m_gm_search.group(1).strip()
            gm = read_gmail_summary(query=q, capture_vision=auto_act, dry_run=not auto_act)
            return self._result(started, "T2", f"Searched Gmail for '{q}'.", f"Gmail · search ({gm.get('mode', 'bridge')})", str(gm.get("summary") or ""))

        # 6. Google Calendar schedule
        if any(
            p in low
            for p in (
                "check my calendar",
                "check calendar",
                "open calendar",
                "what's on my schedule",
                "whats on my schedule",
                "what is on my schedule",
                "what's my schedule",
                "whats my schedule",
                "my schedule today",
                "upcoming events",
            )
        ):
            cal = get_upcoming_calendar_events(hours_ahead=24, capture_vision=auto_act, dry_run=not auto_act)
            return self._result(started, "T2", "Fetched upcoming Google Calendar schedule.", f"Calendar · {cal.get('mode', 'bridge')}", str(cal.get("summary") or ""))

        return None

    def _try_mode_switch(self, cleaned: str, started: float) -> RouteResult | None:
        low = cleaned.lower().strip()
        m_mode = re.match(
            r"^(?:switch\s+to\s+|enable\s+|activate\s+|enter\s+)?(companion|code|coding|focus)\s+mode$",
            low,
        )
        if not m_mode:
            return None
        chosen = m_mode.group(1).lower()
        norm = "code" if chosen in ("code", "coding") else chosen
        self.set_operating_mode(norm)
        notes = {
            "focus": "Focus mode active. Voice chatter muted; visual overlay and safety confirmations stay ready.",
            "code": "Code mode active. Prioritizing git workspace diagnostics, code search, and screen error inspection.",
            "companion": "Companion mode active. Full multilingual voice, camera vision, singing, and memory enabled.",
        }
        return self._result(
            started,
            "T1",
            f"Switched operating mode to {norm}.",
            f"Mode · {norm.title()}",
            notes[norm],
            mode_changed=norm,
        )

    def _split_chained_commands(self, cleaned: str) -> list[str]:
        """Split compound commands joined by 'and then', 'and also', 'after that', or trailing 'and save to vault'."""
        parts = re.split(
            r"\s+(?:and\s+then|and\s+also|after\s+that)\s+",
            cleaned.strip(),
            flags=re.IGNORECASE,
        )
        out: list[str] = []
        for part in parts:
            p = part.strip()
            if not p:
                continue
            m_save = re.match(
                r"^(.+?)\s+and\s+(save(?:\s+it|\s+that|\s+this)?\s+(?:to|in)\s+(?:my\s+)?vault.*)$",
                p,
                flags=re.IGNORECASE,
            )
            if m_save:
                out.append(m_save.group(1).strip())
                out.append(m_save.group(2).strip())
            else:
                out.append(p)
        return out

    def route(
        self,
        raw_text: str,
        auto_act: bool = True,
        speak_cb: Callable[[str], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
        speak_enabled: bool = True,
    ) -> RouteResult:
        """Classify and execute single or chained multi-step commands cleanly."""
        started = time.perf_counter()
        text = raw_text.strip()
        if not text:
            return self._result(started, "T1", "No speech or text detected.", "Idle", "I am listening whenever you are ready.")

        cleaned = _strip_wake_prefix(text)
        steps = self._split_chained_commands(cleaned)
        if len(steps) > 1 and not SAFETY_GATE.has_pending() and not is_destructive_command(cleaned)[0]:
            prev_reply = ""
            prev_b64 = ""
            replies: list[str] = []
            tools: list[str] = []
            final_tier = "T2"
            for idx, step in enumerate(steps):
                low_s = step.lower().strip()
                if idx > 0 and prev_reply and any(k in low_s for k in ("save it to my vault", "save to vault", "save it to vault", "save to my vault", "save this to vault", "save summary to vault")):
                    fname = f"chain_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
                    saved_path = save_vault_note("inbox", fname, "Sprite Chained Capture", prev_reply)
                    try:
                        ENTITY_MEMORY.enroll_entity(
                            name=f"Note {datetime.now().strftime('%H%M%S')}",
                            category="fact",
                            description=prev_reply[:260],
                            notes=f"Saved from chained command: {steps[0][:100]}",
                            sync_cloud=True,
                        )
                    except Exception:
                        pass
                    replies.append(f"Saved summary to {saved_path}.")
                    tools.append("Vault · saved")
                    continue

                step_input = step if (idx == 0 or not prev_reply) else f"{step} ({prev_reply[:240]})"
                sub = self._route_single(
                    step_input,
                    started=started,
                    auto_act=auto_act,
                    speak_cb=speak_cb,
                    stop_check=stop_check,
                    speak_enabled=False,
                )
                prev_reply = sub.reply
                if sub.screenshot_b64:
                    prev_b64 = sub.screenshot_b64
                replies.append(sub.reply)
                tools.append(sub.tool_step)
                final_tier = sub.tier
            return self._result(
                started,
                final_tier,
                f"Executed {len(steps)} chained steps sequentially.",
                " -> ".join(tools),
                " ".join(replies),
                screenshot_b64=prev_b64,
            )

        return self._route_single(
            text,
            started=started,
            auto_act=auto_act,
            speak_cb=speak_cb,
            stop_check=stop_check,
            speak_enabled=speak_enabled,
        )

    def _route_single(
        self,
        raw_text: str,
        started: float,
        auto_act: bool = True,
        speak_cb: Callable[[str], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
        speak_enabled: bool = True,
    ) -> RouteResult:
        """Classify and execute a single command cleanly across T1 / T2 / T3."""
        text = raw_text.strip()
        cleaned = _strip_wake_prefix(text)
        mode_res = self._try_mode_switch(cleaned, started)
        if mode_res is not None:
            return mode_res

        if SAFETY_GATE.has_pending():
            low_p = cleaned.lower().strip()
            is_status_query = bool(re.search(r"\b(did\s+(?:you|u)\s+send|was\s+(?:it|that)\s+sent|send\s+status)\b", low_p))
            echo_markers = (
                "within 45 seconds",
                "within 30 seconds",
                "say confirm",
                "click confirm",
                "confirm sprite yes",
                "pending action",
            )
            word_count = len(re.findall(r"[a-z0-9]+", low_p))
            if (not is_status_query) and (
                is_confirm_phrase(cleaned)
                or is_cancel_phrase(cleaned)
                or word_count <= 2
                or any(em in low_p for em in echo_markers)
            ):
                ok, msg = SAFETY_GATE.resolve(cleaned)
                if not ok and SAFETY_GATE.has_pending():
                    return self._result(
                        started,
                        "T1",
                        "Preserved pending confirmation after ambiguous/noise input.",
                        "SafetyGate · waiting",
                        msg,
                    )
                return self._result(
                    started,
                    "T1",
                    "Executed confirmed action." if ok else "Cancelled pending action.",
                    "SafetyGate · confirmed" if ok else "SafetyGate · cancelled",
                    msg,
                )

        destr, cat, desc = is_destructive_command(cleaned)
        if destr:
            executor = self._build_destructive_executor(cleaned, cat)
            item, prompt_msg = SAFETY_GATE.request_confirmation(
                description=desc,
                category=cat,
                command_payload={"kind": cat, "command": cleaned},
                executor=executor,
                ttl_seconds=45.0,
            )
            return self._result(
                started,
                "T1",
                f"Held destructive {cat} action ({item.action_id}) for 45s explicit confirmation.",
                f"SafetyGate · pending ({item.action_id})",
                prompt_msg,
            )

        vis_mem = self._try_visual_memory_command(cleaned, started)
        if vis_mem is not None:
            return vis_mem

        daily_res = self._try_daily_and_research_skills(cleaned, started, auto_act=auto_act)
        if daily_res is not None:
            return daily_res

        comms_res = self._try_comms_and_workspace_command(cleaned, started, auto_act=auto_act)
        if comms_res is not None:
            return comms_res

        low_clip = cleaned.lower().strip()
        if any(
            k in low_clip
            for k in (
                "explain what i copied",
                "summarize my clipboard",
                "explain my clipboard",
                "summarize what i copied",
                "explain clipboard",
                "summarize clipboard",
                "explain the clipboard",
                "summarize the clipboard",
            )
        ):
            copy_back = "and copy" in low_clip or "copy back" in low_clip
            clip_res = explain_clipboard(instruction=cleaned, brain=self.brain, copy_reply=copy_back)
            return self._result(
                started,
                "T2",
                f"Analyzed clipboard snippet ({clip_res.get('source_chars', 0)} chars).",
                "Smart Clipboard AI",
                str(clip_res.get("summary") or "Clipboard empty."),
            )

        if self._is_what_i_see_goal(cleaned):
            low_see = cleaned.lower()
            lang = normalize_lang_code(getattr(self.brain, "active_language", "en"))
            if any(k in low_see for k in ("on camera", "through camera", "through the camera", "webcam")):
                cam = analyze_camera_view(prompt=cleaned, active_language=lang)
                return self._result(
                    started,
                    "T2",
                    f"Captured webcam view and analyzed via {cam.get('provider', 'vision')}.",
                    "What I See · Camera",
                    cam.get("description", "Camera check complete."),
                    screenshot_b64=cam.get("image_b64", ""),
                    language=lang,
                )
            scr = analyze_screen_with_capture(question=cleaned, prefer="local")
            return self._result(
                started,
                "T2",
                f"Captured active monitor ({scr.get('width', 0)}x{scr.get('height', 0)}) and analyzed via {scr.get('provider', 'vision')}.",
                "What I See · Screen",
                scr.get("description", "Checked your screen."),
                screenshot_b64=scr.get("screenshot_b64", ""),
                language=lang,
            )

        if self._is_camera_goal(cleaned):
            bare_triggers = {
                "cam",
                "camera",
                "open cam",
                "start cam",
                "launch cam",
                "show cam",
                "show camera",
                "take a selfie",
                "selfie",
                "access camera",
                "open camera",
                "start camera",
                "launch camera",
                "check camera",
                "camera vision",
                "turn on camera",
                "see camera",
                "look at me",
            }
            cam_prompt = DEFAULT_CAMERA_PROMPT if cleaned.lower().strip() in bare_triggers else cleaned
            lang = normalize_lang_code(getattr(self.brain, "active_language", "en"))
            cam = analyze_camera_view(prompt=cam_prompt, active_language=lang)
            return self._result(
                started,
                "T2",
                f"Captured webcam frame in RAM and analyzed via {cam.get('provider', 'vision')}.",
                "Camera vision",
                cam.get("description", "Camera check complete."),
                screenshot_b64=cam.get("image_b64", ""),
            )

        if self._is_singing_goal(cleaned):
            low_song = cleaned.lower()
            target_lang = normalize_lang_code(getattr(self.brain, "active_language", "en"))
            for word, code in (("telugu", "te"), ("tamil", "ta"), ("malayalam", "ml"), ("kannada", "kn"), ("english", "en")):
                if word in low_song:
                    target_lang = code
                    break
            singer = self.mouth or SpriteMouth(active_language=target_lang)
            song_res = singer.sing_song(
                topic_or_lyrics=cleaned,
                lang=target_lang,
                play_audio=bool(auto_act and speak_enabled),
            )
            return self._result(
                started,
                "T2",
                "Composed lyrics and rendered melodic edge-tts pitch contours over chime chord bed.",
                f"Singing · {song_res.get('voice', 'edge_sing')}",
                song_res.get("spoken_text", ""),
                language=target_lang,
                already_spoken=bool(auto_act and speak_enabled),
            )

        t1 = self._try_tier1(text, started, auto_act=auto_act)
        if t1 is not None:
            try:
                ENTITY_MEMORY.auto_memorize_turn(cleaned, t1.reply)
            except Exception:
                pass
            return t1

        t3 = self._try_tier3(text, started)
        if t3 is not None:
            try:
                ENTITY_MEMORY.auto_memorize_turn(cleaned, t3.reply)
            except Exception:
                pass
            return t3

        if self._is_vision_goal(cleaned):
            res = see_and_act(
                cleaned,
                max_steps=3,
                prefer="local",
                dry_run=not auto_act,
                speak_cb=speak_cb,
                stop_check=stop_check,
            )
            return self._result(
                started,
                "T2",
                f"Inspected live desktop via {res.get('model', 'vision')} ({res.get('steps_run', 1)} step).",
                f"T2 Vision · {'actuated' if res.get('executed') else 'preview'}",
                res.get("speech", "Checked your screen."),
                screenshot_b64=res.get("screenshot_b64", ""),
                targets=res.get("targets", []),
            )

        # General T2 local Sprite-Fast / SpriteBrain conversation + optional structured action plan
        reply = self.brain.think(cleaned)
        return self._execute_llm_plan_and_reply(reply, started=started, auto_act=auto_act, user_text=cleaned)

    def _execute_llm_plan_and_reply(self, reply: str, started: float, auto_act: bool, user_text: str = "") -> RouteResult:
        """Execute structured JSON action plans emitted by sprite-fast and guarantee plain spoken confirmation."""
        plan = extract_sprite_plan(reply)
        tool_step = f"T2 {getattr(self.brain, 'active', 'sprite-fast')}"
        thought = "Synthesized quick local response via SpriteBrain."

        if not plan:
            return self._result(started, "T2", thought, tool_step, sanitize_spoken_reply(reply))

        action_steps: list[dict[str, Any]] = []
        if isinstance(plan.get("steps"), list):
            action_steps = [s for s in plan["steps"] if isinstance(s, dict) and s.get("action")]
        elif plan.get("action"):
            action_steps = [plan]

        summaries: list[str] = []
        gate_prompt = ""
        for step in action_steps:
            act = str(step.get("action", "")).strip().lower()
            nested = step.get("args") if isinstance(step.get("args"), dict) else {}
            flat = {k: v for k, v in step.items() if k not in ("action", "args", "speech", "reply")}
            params = {**flat, **nested}

            if act == "type_text":
                txt = str(params.get("text", ""))
                want_enter = bool(params.get("press_enter", False))
                if auto_act and txt:
                    self.navigator.type_text(txt, press_enter=False)
                if want_enter:
                    def _press_enter_send() -> str:
                        if auto_act:
                            return self.navigator.press_key("enter")
                        return f"Confirmed send for '{txt}' (dry-run)."

                    _it, gate_prompt = SAFETY_GATE.request_confirmation(
                        description=f"send '{txt}'",
                        category="message_send",
                        command_payload={"kind": "press_enter", "command": f"press_enter for {txt}"},
                        executor=_press_enter_send,
                        ttl_seconds=30.0,
                    )
                    summaries.append(f"Typed '{txt}' and queued Enter confirmation.")
                else:
                    summaries.append(f"Typed '{txt}'." if txt else "Typed your text.")
            elif act == "press_enter":
                def _do_enter() -> str:
                    return self.navigator.press_key("enter") if auto_act else "Pressed Enter (dry-run)."

                _it, gate_prompt = SAFETY_GATE.request_confirmation(
                    description="press Enter to send the active message",
                    category="message_send",
                    command_payload={"kind": "press_enter", "command": "press_enter"},
                    executor=_do_enter,
                    ttl_seconds=30.0,
                )
                summaries.append("Ready to press Enter.")
            else:
                res_txt = (
                    self.navigator.dispatch(act, params, knowledge=self.knowledge)
                    if auto_act
                    else f"Prepared action {act}."
                )
                if auto_act and act in ("open_app", "write_file", "move_path", "delete_path"):
                    v_kind = "app" if act == "open_app" else ("delete" if act == "delete_path" else "file")
                    v_tgt = str(params.get("app") or params.get("dst") or params.get("path") or "")
                    if v_tgt:
                        ver = self.navigator.verify_post_action(v_kind, v_tgt)
                        if not ver.get("verified"):
                            res_txt = f"{res_txt} (verify note: {ver.get('detail')})"
                summaries.append(res_txt)

        raw_spoken = str(plan.get("speech") or plan.get("reply") or "").strip()
        if raw_spoken and "{" not in raw_spoken and "}" not in raw_spoken:
            spoken = raw_spoken
        elif gate_prompt:
            spoken = f"{' '.join(summaries)} {gate_prompt}".strip()
        elif summaries:
            spoken = " ".join(summaries)
        else:
            spoken = "Action completed."

        if action_steps:
            tool_step = f"{tool_step} · {len(action_steps)} action(s)"
            thought = f"Executed local model action plan for '{user_text[:48]}'."
        return self._result(started, "T2", thought, tool_step, sanitize_spoken_reply(spoken))
