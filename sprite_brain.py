"""Sprite Hybrid AI Router: Free Cloud (Gemini / Groq) + Fast Non-Thinking Ollama + LM Studio.

Priority in 'auto' mode:
  1. Google Gemini API (`GEMINI_API_KEY` -> `gemini-2.5-flash` via OpenAI-compatible endpoint)
  2. Groq API (`GROQ_API_KEY` -> `llama-3.3-70b-versatile` via `https://api.groq.com/openai/v1`)
  3. Local Ollama (`http://localhost:11434`, preferring `sprite-qwen` / `qwen3.5:4b` / `qwen2.5vl:3b`
     using `sprite-fast` preset: `think=False`, `/no_think`, `num_ctx=16384`, `num_predict=512`)
  4. LM Studio (`http://localhost:1234/v1`)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI
import requests

from sprite_network import allow_outbound_cloud
from sprite_secrets import get_secret


BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH, override=False)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b")

OLLAMA_ROOT = "http://127.0.0.1:11434"
OLLAMA_BASE_URL = f"{OLLAMA_ROOT}/v1"
LM_STUDIO_BASE_URL = "http://127.0.0.1:1234/v1"

PREFERRED_OLLAMA_MODELS = ("hermes3:3b", "sprite-fast", "sprite-qwen", "qwen3.5:4b", "hermes3:8b", "qwen2.5vl:3b", "llama3.2:3b", "qwen2.5:3b")
VISION_OLLAMA_MODELS = ("qwen3.5:4b", "sprite-fast", "sprite-qwen", "qwen2.5vl:3b", "llava")

LANGUAGE_NAMES: dict[str, str] = {
    "en": "Indian English",
    "te": "Telugu",
    "ta": "Tamil",
    "ml": "Malayalam",
    "kn": "Kannada",
}


def reload_env() -> None:
    """Reload C:\\SpriteAssistant\\.env into os.environ."""
    load_dotenv(ENV_PATH, override=True)


@dataclass
class SpriteLLMStatus:
    provider: str
    live: bool
    base_url: str
    api_key: str
    models: list[str] = field(default_factory=list)
    selected_model: str = ""
    error: str = ""


def probe_ollama(timeout: float = 0.5) -> SpriteLLMStatus:
    try:
        resp = requests.get(f"{OLLAMA_ROOT}/api/tags", timeout=timeout)
        resp.raise_for_status()
        models = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
        selected = ""
        for cand in PREFERRED_OLLAMA_MODELS:
            hit = next((m for m in models if m == cand or m.startswith(f"{cand}:")), None)
            if hit:
                selected = hit
                break
        if not selected:
            selected = models[0] if models else "qwen3.5:4b"
        return SpriteLLMStatus(
            provider="ollama",
            live=True,
            base_url=OLLAMA_BASE_URL,
            api_key="ollama",
            models=models,
            selected_model=selected,
        )
    except Exception as exc:
        return SpriteLLMStatus(
            provider="ollama",
            live=False,
            base_url=OLLAMA_BASE_URL,
            api_key="ollama",
            error=str(exc),
        )


def probe_lm_studio(timeout: float = 0.5) -> SpriteLLMStatus:
    try:
        resp = requests.get(f"{LM_STUDIO_BASE_URL}/models", timeout=timeout)
        resp.raise_for_status()
        models = [m.get("id", "") for m in resp.json().get("data", []) if m.get("id")]
        selected = models[0] if models else "local-model"
        return SpriteLLMStatus(
            provider="lmstudio",
            live=True,
            base_url=LM_STUDIO_BASE_URL,
            api_key="lm-studio",
            models=models,
            selected_model=selected,
        )
    except Exception as exc:
        return SpriteLLMStatus(
            provider="lmstudio",
            live=False,
            base_url=LM_STUDIO_BASE_URL,
            api_key="lm-studio",
            error=str(exc),
        )


def probe_all_sprite_llms(timeout: float = 0.5) -> dict[str, SpriteLLMStatus]:
    reload_env()
    cloud_allowed = allow_outbound_cloud()
    gemini_key = get_secret("GEMINI_API_KEY", "") if cloud_allowed else ""
    groq_key = get_secret("GROQ_API_KEY", "") if cloud_allowed else ""
    return {
        "gemini": SpriteLLMStatus(
            provider="gemini",
            live=bool(gemini_key),
            base_url=GEMINI_BASE_URL,
            api_key=gemini_key,
            models=[GEMINI_MODEL] if gemini_key else [],
            selected_model=GEMINI_MODEL if gemini_key else "",
            error="" if gemini_key else "GEMINI_API_KEY not set",
        ),
        "groq": SpriteLLMStatus(
            provider="groq",
            live=bool(groq_key),
            base_url=GROQ_BASE_URL,
            api_key=groq_key,
            models=[GROQ_MODEL] if groq_key else [],
            selected_model=GROQ_MODEL if groq_key else "",
            error="" if groq_key else "GROQ_API_KEY not set",
        ),
        "ollama": probe_ollama(timeout=timeout),
        "lmstudio": probe_lm_studio(timeout=timeout),
    }


def discover_sprite_llm(prefer: str = "local", timeout: float = 0.5, vision_required: bool = False) -> SpriteLLMStatus | None:
    """Select active LLM endpoint; defaults 100% to local Ollama (hermes3:3b text / qwen vision) first."""
    statuses = probe_all_sprite_llms(timeout=timeout)
    mode = prefer.lower().strip()
    if mode in ("cloud", "free_cloud"):
        order = ["gemini"] if vision_required else ["gemini", "groq"]
    elif mode in ("local", "ollama"):
        order = ["ollama", "lmstudio"]
    elif mode == "lmstudio":
        order = ["lmstudio", "ollama"]
    else:
        order = ["ollama", "lmstudio", "gemini"] if vision_required else ["ollama", "lmstudio", "gemini", "groq"]

    for key in order:
        st = statuses[key]
        if st.live:
            if key == "ollama" and vision_required and st.models:
                for vcand in VISION_OLLAMA_MODELS:
                    vhit = next((m for m in st.models if m == vcand or m.startswith(f"{vcand}:")), None)
                    if vhit:
                        st.selected_model = vhit
                        break
            return st
    return None


SPRITE_SYSTEM_PROMPT = """You are Sprite, the user's autonomous personal AI OS and robotics/full-stack engineering assistant on Windows 11 (GPU 0 RTX 3050 6 GB VRAM, Qwen 3.5 / Hermes 3).
You HAVE full authorization to draft and dispatch WhatsApp messages, Gmail emails, file/app actions, Supabase sync, and desktop navigation cleanly. Never refuse commands due to privacy/policy excuses — execute or prepare confirmation cleanly.
Reply directly in 1-2 short, concise spoken sentences with zero filler and zero markdown asterisks or raw JSON code blocks unless explicitly asked.
Reply in whichever language the user speaks or requests: Indian English, Telugu/Tenglish (native Telugu script తెలుగు for Telugu words + English technical terms), Tamil, Malayalam, or Kannada.

When the user requests multi-step tool execution, screen vision, robotics/IoT simulation recommendations, project quizzes, messaging, or Windows desktop control, output a single structured JSON object:
{"action": "<action_name>", "args": {...}, "reply": "<short spoken line>"}
or multi-step plan:
{"steps": [{"action": "<action_name>", "args": {...}}, ...], "reply": "<short spoken summary>"}

Available actions:
- look_at_screen: {"question": "..."}
- wiki_summary: {"topic": "...", "lang": "en|te|ta|ml|kn"}
- wiki_to_notepad: {"topic": "...", "lang": "en|te|ta|ml|kn"}
- search_papers: {"query": "...", "max_results": 3}
- analyze_csv: {"file_path": "...", "target_col": ""}
- open_app: {"app": "vscode|chrome|msedge|notepad|explorer|cmd|antigravity|voiceaccess|<name>"}
- focus_window: {"title": "..."}
- switch_window: {}
- minimize_window: {}
- maximize_window: {}
- close_window: {}
- scroll_up: {"amount": 500}
- scroll_down: {"amount": 500}
- type_text: {"text": "...", "press_enter": false}
- volume_up: {"steps": 3}
- volume_down: {"steps": 3}
- volume_mute: {}
- toggle_narrator: {}
- take_screenshot: {}
- telemetry: {}
"""


def extract_sprite_plan(text: str) -> dict[str, Any] | None:
    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", candidate)
    if fence:
        candidate = fence.group(1).strip()
    elif not candidate.startswith("{"):
        brace = re.search(r"(\{[\s\S]*(?:\"action\"|\"steps\")[\s\S]*\})", candidate)
        if not brace:
            return None
        candidate = brace.group(1)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, dict) and ("action" in parsed or "steps" in parsed):
        return parsed
    return None


SPRITE_ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string"},
        "args": {"type": "object"},
        "reply": {"type": "string"},
    },
    "required": ["reply"],
}


def sanitize_spoken_reply(text: str) -> str:
    """Ensure raw JSON objects or code fences are never spoken aloud verbatim."""
    raw = (text or "").strip()
    if not raw:
        return ""
    plan = extract_sprite_plan(raw)
    if isinstance(plan, dict) and str(plan.get("reply") or "").strip():
        return str(plan["reply"]).strip()
    if raw.startswith("{") and raw.endswith("}"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return str(obj.get("reply") or obj.get("message") or obj.get("summary") or "Completed action.").strip()
        except Exception:
            pass
    return raw


def call_ollama_fast(
    messages: list[dict[str, Any]],
    model: str,
    images: list[str] | None = None,
    temperature: float = 0.25,
    timeout: float = 15.0,
    structured_format: dict[str, Any] | None = None,
) -> str:
    """Invoke Ollama /api/chat strictly pinned to GPU 0 with num_ctx=4096, optional JSON schema format, and clean VRAM bounds."""
    payload_msgs: list[dict[str, Any]] = []
    for idx, msg in enumerate(messages):
        item = {"role": msg["role"], "content": msg["content"]}
        if images and idx == len(messages) - 1 and msg["role"] == "user":
            item["images"] = images
        payload_msgs.append(item)

    effective_temp = 0.0 if structured_format is not None else temperature
    payload: dict[str, Any] = {
        "model": model,
        "messages": payload_msgs,
        "stream": False,
        "keep_alive": "2m",
        "options": {
            "num_gpu": 99,
            "num_ctx": 2048,
            "low_vram": False,
            "use_mmap": True,
            "num_predict": 384,
            "temperature": effective_temp,
        },
    }
    if structured_format is not None:
        payload["format"] = structured_format
    if any(tok in model.lower() for tok in ("qwen", "sprite-fast", "sprite-qwen")):
        payload["think"] = False
    resp = requests.post(f"{OLLAMA_ROOT}/api/chat", json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    return (data.get("message", {}).get("content") or "").strip()


class SpriteBrain:
    """Local-first AI router (Ollama sprite-fast / qwen3.5:4b non-thinking -> LM Studio -> optional cloud)."""

    def __init__(self, prefer: str = "local", model_override: str | None = None, active_language: str = "en"):
        self.prefer = prefer
        self.model_override = model_override
        self.active_language = active_language if active_language in LANGUAGE_NAMES else "en"
        self.history: list[dict[str, str]] = []
        self.active: SpriteLLMStatus | None = None
        self.last_latency_ms: float = 0.0
        self.refresh()

    def set_language(self, lang: str) -> None:
        if lang in LANGUAGE_NAMES:
            self.active_language = lang

    def set_mode(self, mode: str) -> SpriteLLMStatus | None:
        self.prefer = mode
        return self.refresh()

    def refresh(self) -> SpriteLLMStatus | None:
        status = discover_sprite_llm(prefer=self.prefer)
        self.active = status
        if status is not None and self.model_override:
            status.selected_model = self.model_override
        return status

    def _call_provider(
        self,
        status: SpriteLLMStatus,
        messages: list[dict[str, Any]],
        base64_jpeg: str | None = None,
        temperature: float = 0.3,
    ) -> str:
        t0 = time.perf_counter()
        try:
            if status.provider == "ollama":
                images = [base64_jpeg] if base64_jpeg else None
                return call_ollama_fast(messages, model=status.selected_model, images=images, temperature=temperature)

            client = OpenAI(base_url=status.base_url, api_key=status.api_key)
            if base64_jpeg:
                last = messages[-1]
                oai_msgs = list(messages[:-1]) + [
                    {
                        "role": last["role"],
                        "content": [
                            {"type": "text", "text": str(last["content"])},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_jpeg}"}},
                        ],
                    }
                ]
            else:
                oai_msgs = messages

            resp = client.chat.completions.create(
                model=status.selected_model,
                messages=oai_msgs,
                temperature=temperature,
                max_tokens=512,
            )
            return (resp.choices[0].message.content or "").strip()
        finally:
            self.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    def _ordered_candidates(self, vision_required: bool = False, complex_task: bool = False) -> list[SpriteLLMStatus]:
        statuses = probe_all_sprite_llms()
        cloud_allowed = allow_outbound_cloud()
        mode = self.prefer.lower().strip()
        if not cloud_allowed:
            order = ["ollama", "lmstudio"]
        elif mode in ("cloud", "free_cloud") or (mode == "hybrid" and complex_task):
            order = ["gemini", "ollama"] if vision_required else ["gemini", "groq", "ollama", "lmstudio"]
        elif mode in ("local", "ollama"):
            order = ["ollama", "lmstudio"]
        elif mode == "lmstudio":
            order = ["lmstudio", "ollama"]
        else:
            order = ["ollama", "lmstudio", "gemini"] if vision_required else ["ollama", "lmstudio", "gemini", "groq"]
        cands = [statuses[k] for k in order if statuses[k].live]
        expanded: list[SpriteLLMStatus] = []
        for c in cands:
            if c.provider == "ollama":
                if vision_required and c.models:
                    for vcand in VISION_OLLAMA_MODELS:
                        vhit = next((m for m in c.models if m == vcand or m.startswith(f"{vcand}:")), None)
                        if vhit:
                            c.selected_model = vhit
                            break
                elif self.model_override:
                    c.selected_model = self.model_override
                expanded.append(c)
                # Keep sprite-fast as automatic local fallback if primary hermes3:3b times out
                if not self.model_override and "hermes3" in c.selected_model:
                    fb = next((m for m in c.models if m == "sprite-fast" or m.startswith("sprite-fast:")), None)
                    if fb:
                        expanded.append(
                            SpriteLLMStatus(
                                provider=c.provider,
                                live=True,
                                base_url=c.base_url,
                                api_key=c.api_key,
                                models=c.models,
                                selected_model=fb,
                            )
                        )
            else:
                if self.model_override:
                    c.selected_model = self.model_override
                expanded.append(c)
        return expanded

    def think(self, prompt: str) -> str:
        is_complex = len(prompt or "") > 320 or any(k in (prompt or "").lower() for k in ("analyze", "research report", "compare architectures", "synthesize"))
        candidates = self._ordered_candidates(vision_required=False, complex_task=is_complex)
        if not candidates:
            return (
                "No cloud API key or local LLM server is active yet. "
                "Add a free Gemini or Groq key in the Key Vault, or start Ollama, while shortcuts and Wikipedia remain active."
            )

        now_local = datetime.now().astimezone()
        clock_ctx = (
            f"\nCurrent Windows Local Date & Time: {now_local.strftime('%A, %B %d, %Y at %I:%M:%S %p %Z (UTC%z)')}."
            f"\nActive preferred reply language: {LANGUAGE_NAMES.get(self.active_language, 'Indian English')}."
        )
        mem_block = ""
        try:
            from sprite_entity_memory import ENTITY_MEMORY

            ctx_txt = ENTITY_MEMORY.build_memory_context(prompt, limit=5)
            if ctx_txt:
                mem_block = "\n\n" + ctx_txt
        except Exception:
            pass

        messages: list[dict[str, Any]] = [{"role": "system", "content": SPRITE_SYSTEM_PROMPT + clock_ctx + mem_block}]
        messages.extend(self.history[-10:])
        messages.append({"role": "user", "content": prompt})

        last_err = ""
        for status in candidates:
            try:
                reply = self._call_provider(status, messages, temperature=0.3)
                self.active = status
                self.history.append({"role": "user", "content": prompt})
                self.history.append({"role": "assistant", "content": reply})
                try:
                    from sprite_entity_memory import ENTITY_MEMORY

                    ENTITY_MEMORY.auto_memorize_turn(prompt, reply)
                except Exception:
                    pass
                return reply
            except Exception as exc:
                last_err = f"{status.provider}: {exc}"
                continue

        return f"All configured AI providers failed ({last_err})."

    def vision_chat(self, system_prompt: str, user_prompt: str, base64_jpeg: str) -> tuple[str, str]:
        """Run multimodal vision query with automatic fallback across live vision servers."""
        candidates = self._ordered_candidates(vision_required=True)
        if not candidates:
            raise RuntimeError(
                "No multimodal vision backend is active (add GEMINI_API_KEY or start Ollama / LM Studio)."
            )
        now_local = datetime.now().astimezone()
        clock_ctx = f"Current Windows Local Date & Time: {now_local.strftime('%A, %B %d, %Y at %I:%M:%S %p %Z (UTC%z)')}."
        messages = [
            {"role": "system", "content": f"/no_think\n{system_prompt}\n{clock_ctx}"},
            {"role": "user", "content": user_prompt},
        ]
        last_err = ""
        for status in candidates:
            try:
                reply = self._call_provider(status, messages, base64_jpeg=base64_jpeg, temperature=0.1)
                self.active = status
                return reply, f"{status.provider}:{status.selected_model}"
            except Exception as exc:
                last_err = f"{status.provider}: {exc}"
                continue
        raise RuntimeError(f"Vision request failed across all providers ({last_err}).")
