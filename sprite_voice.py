"""Sprite Expressive 5-Language & Tenglish Voice Engine (0 MB GPU VRAM).

Supports:
  - Tenglish Code-Switch Preprocessing (`prepare_tenglish_speech`): normalizes
    Romanized Telugu words into native Telugu script, expands tech terms/units,
    and adds subtle micro-pauses at Telugu<->English script boundaries.
  - Expressive Engines & Audition Presets:
      * Gemini Native Expressive Audio (`GEMINI_API_KEY`: Aoede, Kore, Zephyr, Leda)
      * Sarvam AI Bulbul v3 (`SARVAM_API_KEY`: ritu/priya/neha/anushka/aparna/ishita/kavya)
      * ElevenLabs Expressive (`ELEVENLABS_API_KEY` + `ELEVENLABS_VOICE_ID`: eleven_v3 / eleven_flash_v2_5)
      * Google Cloud Chirp 3: HD (`GOOGLE_TTS_API_KEY`)
      * Zero-Key Neural Voices (`edge-tts` + `pygame.mixer`: te-IN-ShrutiNeural,
        ta-IN-PallaviNeural, ml-IN-SobhanaNeural, kn-IN-SapnaNeural, en-IN-NeerjaNeural)
      * Offline Windows SAPI5 female fallback (`pyttsx3`)
"""

from __future__ import annotations

import asyncio
import base64
import io
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import wave
import winsound

from dotenv import load_dotenv
import numpy as np
import pyttsx3
import requests
import speech_recognition as sr

try:
    import edge_tts
except Exception:  # pragma: no cover
    edge_tts = None

try:
    import pygame
except Exception:  # pragma: no cover
    pygame = None

try:
    import pyautogui
except Exception:  # pragma: no cover
    pyautogui = None


BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH, override=False)

LANGUAGE_VOICES: dict[str, str] = {
    "te": "te-IN-ShrutiNeural",
    "ta": "ta-IN-PallaviNeural",
    "ml": "ml-IN-SobhanaNeural",
    "kn": "kn-IN-SapnaNeural",
    "en": "en-IN-NeerjaNeural",
}

CHIRP3_VOICES: dict[str, tuple[str, str]] = {
    "te": ("te-IN", "te-IN-Chirp3-HD-Aoede"),
    "ta": ("ta-IN", "ta-IN-Chirp3-HD-Aoede"),
    "ml": ("ml-IN", "ml-IN-Chirp3-HD-Aoede"),
    "kn": ("kn-IN", "kn-IN-Chirp3-HD-Aoede"),
    "en": ("en-IN", "en-IN-Chirp3-HD-Aoede"),
}

LANGUAGE_BCP47: dict[str, str] = {
    "en": "en-IN",
    "english": "en-IN",
    "en-in": "en-IN",
    "te": "te-IN",
    "telugu": "te-IN",
    "tenglish": "te-IN",
    "te-in": "te-IN",
    "ta": "ta-IN",
    "tamil": "ta-IN",
    "ta-in": "ta-IN",
    "ml": "ml-IN",
    "malayalam": "ml-IN",
    "ml-in": "ml-IN",
    "kn": "kn-IN",
    "kannada": "kn-IN",
    "kn-in": "kn-IN",
}

SCRIPT_RANGES: list[tuple[str, re.Pattern[str]]] = [
    ("te", re.compile(r"[\u0C00-\u0C7F]")),
    ("ta", re.compile(r"[\u0B80-\u0BFF]")),
    ("ml", re.compile(r"[\u0D00-\u0D7F]")),
    ("kn", re.compile(r"[\u0C80-\u0CFF]")),
]

VOICE_PRESETS: dict[str, dict[str, str]] = {
    "gemini_aoede": {
        "label": "Gemini — Aoede (Warm Expressive Female)",
        "provider": "gemini",
        "voice": "Aoede",
        "sample": "Hello! I am Sprite, ready to help with your screen, code, and daily work.",
    },
    "gemini_kore": {
        "label": "Gemini — Kore (Bright & Natural Female)",
        "provider": "gemini",
        "voice": "Kore",
        "sample": "Hi there! Everything is running smoothly on your laptop.",
    },
    "sarvam_anushka": {
        "label": "Sarvam — Anushka (Natural Indian Conversational)",
        "provider": "sarvam",
        "voice": "anushka",
        "sample": "నమస్కారం! మీ laptop screen check చేశాను, అంతా ready గా ఉంది.",
    },
    "sarvam_aparna": {
        "label": "Sarvam — Aparna (Soft Telugu/Tamil/English)",
        "provider": "sarvam",
        "voice": "aparna",
        "sample": "హాయ్! మీ work fast గా పూర్తి చేయడానికి నేను ready గా ఉన్నాను.",
    },
    "edge_shruti": {
        "label": "Neural Free — Shruti (Telugu Female)",
        "provider": "edge",
        "voice": "te-IN-ShrutiNeural",
        "sample": "హాయ్! మీ laptop screen check చేశాను, RTX 3050 GPU load 40% ఉంది, అంతా ready గా ఉంది!",
    },
    "edge_pallavi": {
        "label": "Neural Free — Pallavi (Tamil Female)",
        "provider": "edge",
        "voice": "ta-IN-PallaviNeural",
        "sample": "வணக்கம்! நான் ஸ்பிரைட், உங்கள் வேலைக்கு உதவ தயார்.",
    },
    "edge_neerja": {
        "label": "Neural Free — Neerja (Indian English Female)",
        "provider": "edge",
        "voice": "en-IN-NeerjaNeural",
        "sample": "Hello! Sprite is online with natural Indian English speech.",
    },
    "edge_aria": {
        "label": "Neural Free — Aria (US English Expressive Female)",
        "provider": "edge",
        "voice": "en-US-AriaNeural",
        "sample": "Hello! Sprite is online and ready for full voice control.",
    },
}

GEMINI_TTS_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent"
GOOGLE_TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"

_ROMAN_TELUGU_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bela\s+unnavu\b", re.IGNORECASE), "ఎలా ఉన్నావు"),
    (re.compile(r"\bokka\s+nimisham\b", re.IGNORECASE), "ఒక్క నిమిషం"),
    (re.compile(r"\bcheppandi\b", re.IGNORECASE), "చెప్పండి"),
    (re.compile(r"\bcheppu\b", re.IGNORECASE), "చెప్పు"),
    (re.compile(r"\bchustunnanu\b", re.IGNORECASE), "చూస్తున్నాను"),
    (re.compile(r"\bayipoyindi\b", re.IGNORECASE), "అయిపోయింది"),
    (re.compile(r"\bippudu\b", re.IGNORECASE), "ఇప్పుడు"),
    (re.compile(r"\bsare\b", re.IGNORECASE), "సరే"),
    (re.compile(r"\benti\b", re.IGNORECASE), "ఏంటి"),
]

_ABBREV_EXPANSIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bVRAM\b"), "V RAM"),
    (re.compile(r"\bGPU\b"), "G P U"),
    (re.compile(r"\bCPU\b"), "C P U"),
    (re.compile(r"\bAPI\b"), "A P I"),
    (re.compile(r"\bLLM\b"), "language model"),
    (re.compile(r"\bTTS\b"), "voice engine"),
    (re.compile(r"\bSTT\b"), "speech recognition"),
    (re.compile(r"\bMCP\b"), "tool bridge"),
    (re.compile(r"\bCSV\b"), "C S V"),
    (re.compile(r"\bUI\b"), "screen"),
    (re.compile(r"\bMiB\b"), "megabytes"),
    (re.compile(r"\bMB\b"), "megabytes"),
    (re.compile(r"\bGB\b"), "gigabytes"),
    (re.compile(r"\bKB\b"), "kilobytes"),
    (re.compile(r"\bHz\b"), "hertz"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*%"), r"\1 percent"),
]


def detect_text_language(text: str, active_language: str = "en") -> str:
    for code, pattern in SCRIPT_RANGES:
        if pattern.search(text):
            return code
    return active_language if active_language in LANGUAGE_VOICES else "en"


def detect_language_and_voice(text: str, active_language: str = "en") -> tuple[str, str]:
    """Detect script/mode and return (short_lang_code, edge_neural_voice_id)."""
    lang = detect_text_language(text, active_language=active_language)
    return lang, LANGUAGE_VOICES.get(lang, LANGUAGE_VOICES["en"])


def normalize_lang_code(lang: str) -> str:
    bcp = LANGUAGE_BCP47.get(lang.strip().lower(), "en-IN")
    return bcp.split("-")[0]


def prepare_tenglish_speech(text: str, pause_scale: float = 1.0) -> str:
    """Clean markdown, normalize Romanized Telugu, expand units, and add Telugu<->English micro-pauses."""
    cleaned = re.sub(r"```[\s\S]*?```", ", I placed the code on screen, ", text)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"[*_#>~|]+", " ", cleaned)

    for pattern, telugu_word in _ROMAN_TELUGU_MAP:
        cleaned = pattern.sub(telugu_word, cleaned)

    for pattern, replacement in _ABBREV_EXPANSIONS:
        cleaned = pattern.sub(replacement, cleaned)

    # Insert subtle micro-pauses at Telugu <-> English script boundaries
    cleaned = re.sub(r"([\u0C00-\u0C7F])\s+([A-Za-z0-9])", r"\1, \2", cleaned)
    cleaned = re.sub(r"([A-Za-z0-9])\s+([\u0C00-\u0C7F])", r"\1, \2", cleaned)

    cleaned = re.sub(r"\s*[;\n]+\s*", ". ", cleaned)
    cleaned = re.sub(r"\s*/\s*", " or ", cleaned)
    cleaned = re.sub(r"\s+-\s+", ", ", cleaned)
    if pause_scale >= 1.15:
        cleaned = re.sub(r"\.\s+", "... ", cleaned)
    cleaned = re.sub(r",\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def humanize_for_speech(text: str, pause_scale: float = 1.0) -> str:
    """Alias for prepare_tenglish_speech for backward compatibility across modules."""
    return prepare_tenglish_speech(text, pause_scale=pause_scale)


def clean_dictation_text(text: str) -> str:
    """Strip speech fillers (um, uh, like, you know) and resolve self-corrections."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""

    # Remove verbal fillers
    cleaned = re.sub(r"\b(?:um+|uh+|er+|ah+|you know|basically)\b[\s,]*", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?:^|,\s*)\blike\b(?=\s*,|\s+)", " ", cleaned, flags=re.IGNORECASE)

    # Resolve self-corrections such as "meet at 2... no, 3pm" -> "Meet at 3pm."
    corr_pat = re.compile(
        r"^(?P<head>.*?)\b(?P<old>\S+)\s*(?:\.\.\.+|--+|,+)\s*(?:no|actually|sorry|i mean|wait)\s*[,;:\s]+(?P<new>.+)$",
        flags=re.IGNORECASE,
    )
    for _ in range(3):
        m = corr_pat.match(cleaned)
        if not m:
            break
        head = m.group("head").rstrip()
        new_part = m.group("new").strip()
        new_words = new_part.split()
        if len(new_words) <= 2:
            cleaned = f"{head} {new_part}".strip()
        else:
            # Multi-word replacement: drop matching length from tail of head+old
            combined_head = f"{head} {m.group('old')}".split()
            keep_count = max(0, len(combined_head) - len(new_words))
            prefix = " ".join(combined_head[:keep_count])
            cleaned = f"{prefix} {new_part}".strip()

    cleaned = re.sub(r"\s+([,.!?])", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,")
    if not cleaned:
        return ""
    cleaned = cleaned[0].upper() + cleaned[1:]
    if cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def find_voice_access_path() -> str | None:
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidate = sys_root / "System32" / "voiceaccess.exe"
    if candidate.exists():
        return str(candidate)
    return shutil.which("voiceaccess.exe")


def list_audio_devices() -> dict[str, list[dict[str, Any]]]:
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    try:
        import pyaudio

        pa = pyaudio.PyAudio()
        try:
            for idx in range(pa.get_device_count()):
                info = pa.get_device_info_by_index(idx)
                rec = {
                    "index": idx,
                    "name": info.get("name", "Unknown"),
                    "sample_rate": int(info.get("defaultSampleRate", 0)),
                    "input_channels": int(info.get("maxInputChannels", 0)),
                    "output_channels": int(info.get("maxOutputChannels", 0)),
                }
                if rec["input_channels"] > 0:
                    inputs.append(rec)
                if rec["output_channels"] > 0:
                    outputs.append(rec)
        finally:
            pa.terminate()
    except Exception as exc:
        inputs.append({"error": str(exc)})
    return {"inputs": inputs, "outputs": outputs}


class _OfflineSAPI5Fallback:
    def __init__(self, rate: int = 185):
        self.rate = rate
        self._queue: queue.Queue[tuple[str | None, threading.Event | None]] = queue.Queue()
        self._ready = threading.Event()
        self.init_error: Exception | None = None
        self.selected_voice_name: str = ""
        self._thread = threading.Thread(target=self._worker, daemon=True, name="SpriteSAPI5Fallback")
        self._thread.start()
        self._ready.wait(timeout=5.0)

    def _worker(self) -> None:
        com_ok = False
        try:
            import pythoncom

            pythoncom.CoInitialize()
            com_ok = True
        except Exception:
            pass

        engine = None
        try:
            engine = pyttsx3.init()
            engine.setProperty("rate", self.rate)
            voices = engine.getProperty("voices") or []
            female = next(
                (v for v in voices if any(k in v.name.lower() for k in ("zira", "heera", "female", "neerja", "pallavi"))),
                voices[0] if voices else None,
            )
            if female is not None:
                engine.setProperty("voice", female.id)
                self.selected_voice_name = female.name
        except Exception as exc:
            self.init_error = exc
        finally:
            self._ready.set()

        while True:
            text, done = self._queue.get()
            if text is None:
                if done:
                    done.set()
                break
            try:
                if engine is not None and text.strip():
                    engine.say(text)
                    engine.runAndWait()
            except Exception as exc:
                print(f"[SAPI5 Fallback Error] {exc}", file=sys.stderr)
            finally:
                if done:
                    done.set()

        if com_ok:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass

    def speak(self, text: str) -> None:
        if self.init_error is not None:
            return
        evt = threading.Event()
        self._queue.put((text, evt))
        evt.wait(timeout=60.0)

    def close(self) -> None:
        evt = threading.Event()
        self._queue.put((None, evt))
        evt.wait(timeout=2.0)


_TTS_GATE_LOCK = threading.Lock()
_TTS_ACTIVE_EVENT = threading.Event()
_TTS_COOLDOWN_UNTIL = 0.0
_ACTIVE_MOUTH_REF: Any = None


def set_tts_active(active: bool, cooldown_sec: float = 0.4) -> None:
    """Track live TTS playback state & echo cooldown so microphone capture avoids self-cancellation."""
    global _TTS_COOLDOWN_UNTIL
    with _TTS_GATE_LOCK:
        if active:
            _TTS_ACTIVE_EVENT.set()
        else:
            _TTS_ACTIVE_EVENT.clear()
            _TTS_COOLDOWN_UNTIL = time.monotonic() + max(0.0, float(cooldown_sec))


def is_tts_speaking() -> bool:
    """Return True while Sprite is outputting TTS or within the post-speech echo cooldown window."""
    if _TTS_ACTIVE_EVENT.is_set():
        return True
    with _TTS_GATE_LOCK:
        return time.monotonic() < _TTS_COOLDOWN_UNTIL


def barge_in_stop_tts() -> bool:
    """Immediately stop active Sprite TTS playback on hotkey or deliberate voice barge-in."""
    mouth = _ACTIVE_MOUTH_REF
    set_tts_active(False, cooldown_sec=0.05)
    if mouth is not None:
        try:
            return bool(mouth.stop_speaking())
        except Exception:
            pass
    return False


class SpriteMouth:
    """Expressive 5-language & Tenglish speaker with Audition & multi-backend waterfall."""

    def __init__(
        self,
        active_language: str = "en",
        speed: float | None = None,
        pause_scale: float | None = None,
        offline_rate: int = 185,
        enable_tts: bool | None = None,
    ):
        global _ACTIVE_MOUTH_REF
        self.active_language = normalize_lang_code(active_language)
        self.tts_enabled = bool(enable_tts if enable_tts is not None else (os.environ.get("SPRITE_ENABLE_TTS", "1") == "1"))
        self.speed = speed if speed is not None else float(os.environ.get("SPRITE_SPEECH_SPEED", "1.02"))
        self.pause_scale = pause_scale if pause_scale is not None else float(os.environ.get("SPRITE_PAUSE_SCALE", "1.0"))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self.is_speaking: bool = False
        self.on_amplitude: Callable[[float], None] | None = None
        self._mixer_ready = False
        self.last_voice_used: str = ""
        self.last_notice: str = ""
        self._sarvam_auth_failed = False
        self._fallback = _OfflineSAPI5Fallback(rate=offline_rate) if self.tts_enabled else None
        _ACTIVE_MOUTH_REF = self
        if self.tts_enabled:
            self._init_mixer()

    def set_amplitude_callback(self, cb: Callable[[float], None] | None) -> None:
        self.on_amplitude = cb

    def stop_speaking(self) -> bool:
        """Instant barge-in interrupt: halt pygame/winsound playback cleanly and reset speaking state."""
        was_speaking = self.is_speaking
        self._stop_event.set()
        self.is_speaking = False
        if pygame is not None and self._mixer_ready:
            try:
                pygame.mixer.music.stop()
                pygame.mixer.music.unload()
            except Exception:
                pass
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        if self.on_amplitude:
            try:
                self.on_amplitude(0.0)
            except Exception:
                pass
        return was_speaking

    def set_language(self, lang: str) -> str:
        self.active_language = normalize_lang_code(lang)
        return self.active_language

    def set_tuning(self, speed: float | None = None, pause_scale: float | None = None) -> None:
        if speed is not None:
            self.speed = max(0.85, min(1.20, float(speed)))
        if pause_scale is not None:
            self.pause_scale = max(0.8, min(1.5, float(pause_scale)))

    def _edge_rate_str(self) -> str:
        pct = int(round((self.speed - 1.0) * 100))
        return f"+{pct}%" if pct >= 0 else f"{pct}%"

    def _init_mixer(self) -> None:
        if pygame is None:
            return
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            self._mixer_ready = True
        except Exception:
            self._mixer_ready = False

    def _play_audio_file(self, audio_path: str) -> None:
        assert pygame is not None
        if not self._mixer_ready:
            self._init_mixer()
        if not self._mixer_ready:
            raise RuntimeError("pygame.mixer unavailable.")
        if self._stop_event.is_set():
            return
        self.is_speaking = True
        try:
            pygame.mixer.music.load(audio_path)
            pygame.mixer.music.play()
            phase = 0.0
            play_start = time.monotonic()
            while pygame.mixer.music.get_busy():
                if self._stop_event.is_set() or (time.monotonic() - play_start) > 25.0:
                    pygame.mixer.music.stop()
                    break
                if self.on_amplitude:
                    try:
                        # Smooth cadence envelope (0.28..0.95) for live wireframe plasma mouth sync
                        phase += 0.55
                        level = min(1.0, max(0.22, 0.58 + 0.34 * math.sin(phase) + 0.10 * math.cos(phase * 2.3)))
                        self.on_amplitude(round(level, 3))
                    except Exception:
                        pass
                time.sleep(0.04)
        finally:
            self.is_speaking = False
            if self.on_amplitude:
                try:
                    self.on_amplitude(0.0)
                except Exception:
                    pass
            try:
                pygame.mixer.music.unload()
            except Exception:
                pass

    def _try_gemini_tts(self, text: str, voice_name: str = "Aoede") -> str | None:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key or pygame is None:
            return None
        payload = {
            "contents": [{"parts": [{"text": text[:1600]}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_name}}},
            },
        }
        tmp_path = ""
        try:
            resp = requests.post(f"{GEMINI_TTS_URL}?key={api_key}", json=payload, timeout=20.0)
            resp.raise_for_status()
            inline = resp.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
            pcm_bytes = base64.b64decode(inline["data"])
            mime = inline.get("mimeType", "")
            rate_m = re.search(r"rate=(\d+)", mime)
            sample_rate = int(rate_m.group(1)) if rate_m else 24000
            with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp:
                tmp_path = tmp.name
            with wave.open(tmp_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(pcm_bytes)
            self._play_audio_file(tmp_path)
            return f"gemini:{voice_name}"
        except Exception as exc:
            self.last_notice = f"Gemini TTS fallback: {exc}"
            return None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _try_google_chirp3_tts(self, text: str, lang_code: str) -> str | None:
        api_key = os.environ.get("GOOGLE_TTS_API_KEY", "").strip()
        if not api_key or pygame is None:
            return None
        bcp47, voice_name = CHIRP3_VOICES.get(lang_code, CHIRP3_VOICES["en"])
        payload = {
            "input": {"text": text[:2000]},
            "voice": {"languageCode": bcp47, "name": voice_name},
            "audioConfig": {"audioEncoding": "MP3", "speakingRate": self.speed},
        }
        tmp_path = ""
        try:
            resp = requests.post(f"{GOOGLE_TTS_URL}?key={api_key}", json=payload, timeout=15.0)
            resp.raise_for_status()
            audio_b64 = resp.json().get("audioContent", "")
            if not audio_b64:
                return None
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp:
                tmp.write(base64.b64decode(audio_b64))
                tmp_path = tmp.name
            self._play_audio_file(tmp_path)
            return voice_name
        except Exception as exc:
            self.last_notice = f"Chirp3 fallback: {exc}"
            return None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _try_sarvam_tts(self, text: str, lang_code: str, speaker_override: str | None = None) -> str | None:
        if self._sarvam_auth_failed or os.environ.get("SARVAM_ENABLED", "1").strip() == "0":
            return None
        api_key = os.environ.get("SARVAM_API_KEY", "").strip()
        if not api_key or pygame is None:
            return None
        bcp47 = LANGUAGE_BCP47.get(lang_code, "en-IN")
        model = os.environ.get("SARVAM_TTS_MODEL", "bulbul:v3")
        speaker = speaker_override or os.environ.get("SARVAM_SPEAKER", "ritu")
        headers = {"api-subscription-key": api_key, "Content-Type": "application/json"}
        tmp_path = ""
        try:
            payload = {
                "text": text[:1400],
                "target_language_code": bcp47,
                "speaker": speaker,
                "model": model,
                "pace": round(self.speed, 2),
                "enable_preprocessing": True,
            }
            resp = requests.post(SARVAM_TTS_URL, json=payload, headers=headers, timeout=15.0)
            if resp.status_code in (401, 403):
                self._sarvam_auth_failed = True
                self.last_notice = "Sarvam key invalid/expired — update in API Vault"
                return None
            if resp.status_code == 400 and speaker != "ritu":
                # bulbul:v3 uses ritu/priya/neha while v2 used anushka/aparna
                payload["speaker"] = "ritu"
                speaker = "ritu"
                resp = requests.post(SARVAM_TTS_URL, json=payload, headers=headers, timeout=15.0)
            resp.raise_for_status()
            audios = resp.json().get("audios") or []
            if not audios:
                return None
            raw_audio = base64.b64decode(audios[0])
            suffix = ".mp3" if raw_audio[:3] == b"ID3" else ".wav"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(raw_audio)
                tmp_path = tmp.name
            self._play_audio_file(tmp_path)
            return f"sarvam:{model}:{speaker}:{bcp47}"
        except Exception as exc:
            self.last_notice = f"Sarvam fallback: {exc}"
            return None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _try_elevenlabs_tts(self, text: str, lang_code: str) -> str | None:
        api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
        if not api_key or pygame is None:
            return None
        voice_id = os.environ.get("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM").strip()
        model_id = os.environ.get("ELEVENLABS_MODEL_ID", "eleven_flash_v2_5").strip()
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
        headers = {"xi-api-key": api_key, "Accept": "audio/mpeg", "Content-Type": "application/json"}
        payload = {
            "text": text[:2000],
            "model_id": model_id,
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.80, "style": 0.35},
        }
        tmp_path = ""
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=15.0)
            resp.raise_for_status()
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp:
                tmp.write(resp.content)
                tmp_path = tmp.name
            self._play_audio_file(tmp_path)
            return f"elevenlabs:{model_id}:{voice_id}:{lang_code}"
        except Exception as exc:
            self.last_notice = f"ElevenLabs fallback: {exc}"
            return None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    async def _synthesize_edge_tts(
        self,
        text: str,
        voice: str,
        out_path: str,
        rate: str | None = None,
        pitch: str = "+2Hz",
    ) -> None:
        assert edge_tts is not None
        communicate = edge_tts.Communicate(
            text=text,
            voice=voice,
            rate=rate or self._edge_rate_str(),
            pitch=pitch,
        )
        await communicate.save(out_path)

    @staticmethod
    def build_chime_chord_wav(out_path: str, duration_sec: float = 9.0, sample_rate: int = 22050) -> str:
        """Synthesize a soft pentatonic chime/bell chord bed cleanly in pure Python + NumPy."""
        freqs = (523.25, 659.25, 783.99, 987.77, 1046.50)  # C5-E5-G5-B5-C6 gentle bell arpeggio
        total_samples = max(1, int(sample_rate * duration_sec))
        t_all = np.linspace(0.0, duration_sec, total_samples, endpoint=False)
        mix = np.zeros(total_samples, dtype=np.float64)

        note_step = 0.75
        t_cursor = 0.0
        idx = 0
        while t_cursor < duration_sec:
            freq = freqs[idx % len(freqs)]
            start = int(t_cursor * sample_rate)
            note_len = min(int(1.6 * sample_rate), total_samples - start)
            if note_len > 0:
                lt = t_all[:note_len]
                env = np.exp(-3.4 * lt) * np.minimum(1.0, lt / 0.015)
                tone = (0.65 * np.sin(2.0 * math.pi * freq * lt) + 0.25 * np.sin(2.0 * math.pi * (freq * 2.0) * lt)) * env
                mix[start : start + note_len] += tone
            t_cursor += note_step
            idx += 1

        peak = float(np.max(np.abs(mix))) or 1.0
        pcm = np.clip((mix / peak) * 0.22 * 32767.0, -32767.0, 32767.0).astype("<i2")
        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm.tobytes())
        return out_path

    @staticmethod
    def build_purr_chime_wav(out_path: str, duration_sec: float = 1.4, sample_rate: int = 22050) -> str:
        """Synthesize a gentle cyber-cat purr + warm bell chime cleanly in pure Python + NumPy."""
        total = max(1, int(sample_rate * duration_sec))
        t = np.linspace(0.0, duration_sec, total, endpoint=False)
        # Warm cat purr LFO (26 Hz fundamental) modulated by gentle breathing envelope
        purr_mod = 0.55 + 0.45 * np.sin(2.0 * math.pi * 26.0 * t)
        purr_body = (
            0.35 * np.sin(2.0 * math.pi * 130.81 * t)
            + 0.22 * np.sin(2.0 * math.pi * 196.00 * t)
        ) * purr_mod * np.sin(math.pi * np.minimum(1.0, t / duration_sec))
        # Two soft bell sparkle notes (E5 -> B5)
        bell1 = 0.45 * np.sin(2.0 * math.pi * 659.25 * t) * np.exp(-4.2 * t)
        t2 = np.maximum(0.0, t - 0.16)
        bell2 = np.where(t >= 0.16, 0.40 * np.sin(2.0 * math.pi * 987.77 * t2) * np.exp(-3.8 * t2), 0.0)
        mix = purr_body + bell1 + bell2
        peak = float(np.max(np.abs(mix))) or 1.0
        pcm = np.clip((mix / peak) * 0.20 * 32767.0, -32767.0, 32767.0).astype("<i2")
        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm.tobytes())
        return out_path

    @classmethod
    def play_purr_chime(cls) -> bool:
        """Play the gentle purr chime asynchronously via winsound without blocking UI."""
        try:
            tmp_dir = Path(tempfile.gettempdir()) / "sprite_tts_cache"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            wav_path = str(tmp_dir / "sprite_purr_chime.wav")
            if not Path(wav_path).exists():
                cls.build_purr_chime_wav(wav_path)
            winsound.PlaySound(wav_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
        except Exception:
            return False

    @staticmethod
    def compose_song_lyrics(topic_or_lyrics: str = "", lang: str = "en-IN", use_llm: bool = True) -> list[str]:
        """Generate 4-to-6 melodic rhyming lines in English, Telugu/Tenglish, Tamil, Malayalam, or Kannada."""
        norm = normalize_lang_code(lang)
        raw = topic_or_lyrics.strip()
        low = raw.lower()

        if "\n" in raw and len([ln for ln in raw.splitlines() if ln.strip()]) >= 3:
            return [ln.strip() for ln in raw.splitlines() if ln.strip()][:6]

        if "birthday" in low:
            return [
                "Happy birthday to you, shining bright today!",
                "May joy and laughter guide every step you take!",
                "Make a bright wish now as the candles glow,",
                "Happy birthday dear friend, let the good times flow!",
            ]
        if "lullaby" in low:
            return [
                "Soft starlight shimmers across the quiet night,",
                "Rest your tired eyes in warm and gentle light.",
                "Breeze hums a silver tune to carry dreams away,",
                "Sleep safe and peaceful till the golden break of day.",
            ]
        if norm == "te" or "telugu" in low:
            return [
                "చిరునవ్వు పూలై విరిసే వేళ,",
                "తెలుగు పాటలా సాగే ఈ కాలం!",
                "సరదాగా సాగే మన ప్రయాణం,",
                "నీ కోసం స్ప్రైట్ పాడే మధుర గానం!",
            ]
        if norm == "ta" or "tamil" in low:
            return [
                "தென்றல் வீசும் இனிய நேரம் இது,",
                "தேன் போல் இனிக்கும் தமிழ் பாட்டு இது!",
                "மின்னல் போல் மின்னும் புது கனவுகள்,",
                "ஸ்பிரைட் பாடும் அழகான இசை துளிகள்!",
            ]
        if norm == "ml" or "malayalam" in low:
            return [
                "നിലാവു പെയ്യും മധുര രാവിൽ,",
                "തെന്നൽ പാടും സ്നേഹ ഗാനം!",
                "പുഞ്ചിരി വിടരും പൊൻ പുലരിയിൽ,",
                "സ്പ്രൈറ്റ് പാടുന്ന സുന്ദര രാഗം!",
            ]
        if norm == "kn" or "kannada" in low:
            return [
                "ತಂಗಾಳಿ ಬೀಸೋ ಈ ಸುಂದರ ವೇಳೆ,",
                "ಕನ್ನಡದ ಹಾಡಿನ ಮಧುರ ಮಾಲೆ!",
                "ನಗುವಿನ ಹೂಗಳು ಅರಳುವ ಸಮಯ,",
                "ಸ್ಪ್ರೈಟ್ ಹಾಡುವ ಸುಮಧುರ ಗಾನ!",
            ]

        if use_llm and raw and not any(k == low for k in ("sing", "sing a song", "sing for me", "sing something")):
            try:
                from sprite_brain import OLLAMA_ROOT, probe_ollama

                st = probe_ollama(timeout=0.5)
                if st.live and st.selected_model:
                    resp = requests.post(
                        f"{OLLAMA_ROOT}/api/chat",
                        json={
                            "model": st.selected_model,
                            "messages": [
                                {
                                    "role": "system",
                                    "content": "/no_think\nWrite exactly 4 short rhyming cheerful song lines about the topic. No titles, no numbers, no markdown.",
                                },
                                {"role": "user", "content": raw},
                            ],
                            "stream": False,
                            "think": False,
                            "keep_alive": "3m",
                            "options": {"num_gpu": 99, "num_ctx": 8192, "low_vram": False, "num_predict": 140, "temperature": 0.7},
                        },
                        timeout=4.0,
                    )
                    if resp.ok:
                        lines = [
                            ln.strip("-*0123456789. ").strip()
                            for ln in (resp.json().get("message", {}).get("content") or "").splitlines()
                            if ln.strip()
                        ]
                        if 4 <= len(lines) <= 6:
                            return lines
            except Exception:
                pass

        return [
            "Cyan lights glowing in the midnight air,",
            "Quick as a spark and ready everywhere!",
            "Humming a bright tune just to lift your day,",
            "Sprite is singing softly as we glide away!",
        ]

    def sing_song(self, topic_or_lyrics: str = "", lang: str = "en-IN", play_audio: bool = True, use_llm: bool = True) -> dict[str, Any]:
        """Generate rhythmic lyrics and sing with melodic edge-tts pitch contours + chime chord bed."""
        code = normalize_lang_code(lang)
        lines = self.compose_song_lyrics(topic_or_lyrics=topic_or_lyrics, lang=lang, use_llm=use_llm)
        voice_id = LANGUAGE_VOICES.get(code, LANGUAGE_VOICES["en"])
        pitch_contour = ("+14Hz", "+18Hz", "+12Hz", "+20Hz", "+14Hz", "+10Hz")

        bed_path = ""
        vocal_paths: list[str] = []
        mode = f"edge_sing:{voice_id}"
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as btmp:
                bed_path = btmp.name
            self.build_chime_chord_wav(bed_path, duration_sec=max(6.0, len(lines) * 2.4))

            if play_audio:
                try:
                    winsound.PlaySound(bed_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                except Exception:
                    pass

                played_edge = False
                if edge_tts is not None and pygame is not None:
                    with self._lock:
                        try:
                            for idx, line in enumerate(lines):
                                pitch = pitch_contour[idx % len(pitch_contour)]
                                with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as vtmp:
                                    vp = vtmp.name
                                vocal_paths.append(vp)
                                asyncio.run(
                                    self._synthesize_edge_tts(line, voice_id, vp, rate="-8%", pitch=pitch)
                                )
                                self._play_audio_file(vp)
                            played_edge = True
                        except Exception:
                            played_edge = False
                if not played_edge:
                    mode = "sapi5_sing"
                    self._fallback.speak(" ... ".join(lines))
                try:
                    winsound.PlaySound(None, winsound.SND_PURGE)
                except Exception:
                    pass

            return {
                "ok": True,
                "lyrics": lines,
                "spoken_text": "\n".join(lines),
                "voice": mode,
                "lang": code,
                "chime_wav_bytes": Path(bed_path).stat().st_size if bed_path and os.path.exists(bed_path) else 0,
            }
        finally:
            if bed_path and os.path.exists(bed_path):
                try:
                    os.unlink(bed_path)
                except OSError:
                    pass
            for vp in vocal_paths:
                if vp and os.path.exists(vp):
                    try:
                        os.unlink(vp)
                    except OSError:
                        pass

    @staticmethod
    def _split_speech_chunks(text: str, max_chars: int = 240) -> list[str]:
        parts = [p.strip() for p in re.split(r"(?<=[.!?।])\s+", (text or "").strip()) if p.strip()]
        if not parts:
            return []
        chunks: list[str] = []
        buf = ""
        for p in parts:
            if len(buf) + len(p) + 1 <= max_chars:
                buf = f"{buf} {p}".strip()
            else:
                if buf:
                    chunks.append(buf)
                buf = p[:max_chars]
        if buf:
            chunks.append(buf)
        return chunks

    def _try_edge_tts(self, text: str, lang_code: str, voice_override: str | None = None) -> str | None:
        if edge_tts is None or pygame is None:
            return None
        voice_id = voice_override or LANGUAGE_VOICES.get(lang_code, LANGUAGE_VOICES["en"])
        chunks = self._split_speech_chunks(text, max_chars=240) or [text]
        for chunk in chunks:
            if self._stop_event.is_set():
                return voice_id
            tmp_path = ""
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp:
                    tmp_path = tmp.name
                asyncio.run(asyncio.wait_for(self._synthesize_edge_tts(chunk, voice_id, tmp_path), timeout=12.0))
                self._play_audio_file(tmp_path)
            except Exception as exc:
                self.last_notice = f"EdgeTTS fallback: {exc}"
                return None
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
        return voice_id

    def preview_voice(
        self,
        preset_id: str,
        text: str | None = None,
        speed: float | None = None,
        pause_scale: float | None = None,
    ) -> dict[str, Any]:
        """Play a voice audition sample for any VOICE_PRESETS key."""
        self._stop_event.clear()
        self.set_tuning(speed=speed, pause_scale=pause_scale)
        preset = VOICE_PRESETS.get(preset_id)
        if not preset:
            raise ValueError(f"Unknown voice preset '{preset_id}'.")
        sample = prepare_tenglish_speech(text or preset["sample"], pause_scale=self.pause_scale)
        prov = preset["provider"]
        voice_arg = preset["voice"]

        with self._lock:
            self.last_notice = ""
            used: str | None = None
            if prov == "gemini":
                used = self._try_gemini_tts(sample, voice_name=voice_arg)
            elif prov == "sarvam":
                lang = detect_text_language(sample, active_language="te")
                used = self._try_sarvam_tts(sample, lang, speaker_override=voice_arg)
            elif prov == "edge":
                lang = detect_text_language(sample, active_language="en")
                used = self._try_edge_tts(sample, lang, voice_override=voice_arg)

            if not used:
                lang = detect_text_language(sample, active_language="en")
                used = self._try_edge_tts(sample, lang)
            if not used:
                self._fallback.speak(sample)
                used = f"sapi5:{self._fallback.selected_voice_name or 'default'}"

            self.last_voice_used = used
            return {"ok": True, "preset": preset_id, "voice_used": used, "notice": self.last_notice}

    def speak(self, text: str, wait: bool = True, language: str | None = None) -> str:
        if not self.tts_enabled:
            return ""
        load_dotenv(ENV_PATH, override=False)
        spoken = prepare_tenglish_speech(text, pause_scale=self.pause_scale)
        if not spoken:
            return ""
        self._stop_event.clear()

        resolved_lang = (
            normalize_lang_code(language)
            if language
            else detect_text_language(spoken, active_language=self.active_language)
        )
        preferred_preset = os.environ.get("SPRITE_PREFERRED_VOICE", "").strip()

        def _do_speak() -> str:
            if self._stop_event.is_set():
                return ""
            set_tts_active(True)
            self.is_speaking = True
            try:
                if preferred_preset in VOICE_PRESETS and not language and not any(
                    pat.search(spoken) for _, pat in SCRIPT_RANGES
                ):
                    res = self.preview_voice(preferred_preset, text=spoken)
                    return str(res["voice_used"])

                with self._lock:
                    from sprite_network import allow_outbound_cloud

                    self.last_notice = ""
                    if allow_outbound_cloud():
                        for fn in (
                            lambda t, l: self._try_google_chirp3_tts(t, l),
                            lambda t, l: self._try_sarvam_tts(t, l),
                            lambda t, l: self._try_elevenlabs_tts(t, l),
                            lambda t, l: self._try_edge_tts(t, l),
                        ):
                            if self._stop_event.is_set():
                                return ""
                            used = fn(spoken, resolved_lang)
                            if used:
                                self.last_voice_used = used
                                return used
                    else:
                        self.last_notice = "Offline/LOCAL-ONLY TTS fallback active (SAPI5)."

                    if not self._stop_event.is_set() and self._fallback is not None:
                        self._fallback.speak(spoken)
                        self.last_voice_used = f"sapi5:{self._fallback.selected_voice_name or 'default'}"
                        return self.last_voice_used
                    return ""
            finally:
                self.is_speaking = False
                set_tts_active(False, cooldown_sec=0.45)

        if wait:
            return _do_speak()
        threading.Thread(target=_do_speak, daemon=True).start()
        return LANGUAGE_VOICES.get(resolved_lang, LANGUAGE_VOICES["en"])

    def verify_audio_output(
        self,
        phrase: str = "Vanakkam! Sprite is online and ready to help.",
        language: str | None = None,
    ) -> tuple[bool, str]:
        used = self.speak(phrase, wait=True, language=language)
        return bool(used), used

    @staticmethod
    def toggle_narrator() -> str:
        if pyautogui is None:
            return "pyautogui unavailable; press Win + Ctrl + Enter manually."
        pyautogui.hotkey("win", "ctrl", "enter")
        return "Toggled Windows Narrator."

    @staticmethod
    def launch_voice_access() -> str:
        exe = find_voice_access_path()
        if not exe:
            return "voiceaccess.exe was not found on this Windows system."
        subprocess.Popen([exe], shell=False)
        return f"Launched Windows Voice Access ({exe})."

    def close(self) -> None:
        if self._fallback is not None:
            self._fallback.close()
        if pygame is not None and self._mixer_ready:
            try:
                pygame.mixer.quit()
            except Exception:
                pass


WHISPER_CLI_EXE = BASE_DIR / "bin" / "whisper-cli.exe"
WHISPER_MODELS_DIR = BASE_DIR / "models"
VOSK_MODEL_DIR = BASE_DIR / "models" / "vosk-model-small-en-in-0.4"
SILERO_VAD_ONNX = BASE_DIR / "models" / "silero_vad.onnx"
_VOSK_MODEL_CACHE: Any = None
_SILERO_SESSION_CACHE: Any = None


def silero_vad_score(pcm_bytes: bytes, sample_rate: int = 16000) -> float | None:
    """Evaluate peak voice probability [0.0..1.0] via lazy-loaded Silero VAD ONNX (onnxruntime, 0 PyTorch bloat)."""
    global _SILERO_SESSION_CACHE
    if not SILERO_VAD_ONNX.exists() or not pcm_bytes:
        return None
    try:
        import onnxruntime as ort  # type: ignore

        if _SILERO_SESSION_CACHE is None:
            _SILERO_SESSION_CACHE = ort.InferenceSession(str(SILERO_VAD_ONNX), providers=["CPUExecutionProvider"])
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        chunk_size = 512 if int(sample_rate) == 16000 else 256
        if samples.size < chunk_size:
            return None
        state = np.zeros((2, 1, 128), dtype=np.float32)
        sr_arr = np.array(int(sample_rate), dtype=np.int64)
        peak = 0.0
        for start in range(0, samples.size - chunk_size + 1, chunk_size):
            win = samples[start : start + chunk_size].reshape(1, chunk_size)
            out, state = _SILERO_SESSION_CACHE.run(None, {"input": win, "state": state, "sr": sr_arr})
            prob = float(out[0][0])
            if prob > peak:
                peak = prob
        return round(peak, 4)
    except Exception:
        return None


def check_or_setup_whisper_cpp() -> dict[str, Any]:
    """Verify whisper-cli.exe & multilingual ggml model (not .en) plus Vosk local fallback readiness."""
    exe_ok = WHISPER_CLI_EXE.exists()
    model_path = ""
    multilingual = False
    for cand_name in ("ggml-small.bin", "ggml-base.bin", "ggml-medium.bin", "ggml-tiny.bin"):
        cand = WHISPER_MODELS_DIR / cand_name
        if cand.exists() and cand.stat().st_size > 1_000_000:
            model_path = str(cand)
            multilingual = ".en." not in cand.name
            break
    vosk_ready = VOSK_MODEL_DIR.exists()
    return {
        "ok": (exe_ok and bool(model_path)) or vosk_ready,
        "exe_exists": exe_ok,
        "exe_path": str(WHISPER_CLI_EXE),
        "model_path": model_path,
        "multilingual": multilingual,
        "vosk_ready": vosk_ready,
        "vosk_path": str(VOSK_MODEL_DIR),
        "backend": (
            f"whisper.cpp:{Path(model_path).name}"
            if exe_ok and model_path
            else ("vosk:small-en-in" if vosk_ready else "speech_recognition:google")
        ),
    }


_ALLOWED_SCRIPT_CHAR_RE = re.compile(
    r"^[\x20-\x7e\u0c00-\u0c7f\u0b80-\u0bff\u0d00-\u0d7f\u0c80-\u0cff\s]+$"
)


def clean_whisper_transcript(raw_text: str, allow_non_latin: bool = True) -> str:
    """Filter noise tags, syllable loops, & stray Arabic/Spanish/Cyrillic/CJK hallucinations; allow ONLY Latin + EN/TE/TA/ML/KN."""
    txt = (raw_text or "").strip()
    if not txt:
        return ""
    # Strip bracketed/parenthetical/asterisk sound tags & timestamps
    txt = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if not txt:
        return ""

    # Drop pathological syllable loops like "PàPàPà" or repeated 1-to-3 word phrases ("thank you thank you...")
    if re.search(r"(.{2,8}?)\1{3,}", txt, re.IGNORECASE):
        return ""
    if re.search(r"\b(\w+(?:\s+\w+){0,2})(?:\s+\1){2,}\b", txt, re.IGNORECASE):
        return ""
    tokens = txt.split()
    if len(tokens) >= 6 and len({t.lower().strip(".,!?") for t in tokens}) <= 2:
        return ""

    # Strict script allowlist: ONLY basic ASCII Latin + Telugu + Tamil + Malayalam + Kannada
    # Rejects Arabic, Cyrillic, CJK, Devanagari, and accented Spanish/French hallucinations (e.g., "PàPà", "¡Hola qué tal!")
    if not _ALLOWED_SCRIPT_CHAR_RE.match(txt):
        return ""

    if not allow_non_latin and any(ord(ch) > 127 for ch in txt):
        return ""

    alnum = re.sub(r"[^a-zA-Z0-9\u0c00-\u0c7f\u0b80-\u0bff\u0d00-\u0d7f\u0c80-\u0cff]", "", txt)
    if len(alnum) < 2:
        return ""
    return txt


_WHISPER_LOCK = threading.Lock()
_LAST_WHISPER_MONO = 0.0
WHISPER_COOLDOWN_SEC = 0.75
MIN_SPEECH_CLIP_SEC = 0.35


def transcribe_wav_bytes_local(
    wav_bytes: bytes,
    language: str = "en",
    enforce_guards: bool = True,
) -> tuple[str | None, str]:
    """Unblocked local STT (-l en fast default + EN/TE/TA/ML/KN switching + 0.75s cooldown & >=0.35s clip gate)."""
    global _LAST_WHISPER_MONO
    if not wav_bytes:
        return None, "none"

    if enforce_guards:
        # Check clip duration >= 0.35s so tiny clicks/noise bursts never trigger whisper-cli.exe on GPU 0
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf_chk:
                dur_s = wf_chk.getnframes() / float(max(1, wf_chk.getframerate()))
            if dur_s < MIN_SPEECH_CLIP_SEC:
                return None, "skipped_short"
        except Exception:
            if len(wav_bytes) < 11200:
                return None, "skipped_short"

        # Enforce 0.75s cooldown between consecutive whisper-cli.exe calls
        now_m = time.monotonic()
        with _WHISPER_LOCK:
            if (now_m - _LAST_WHISPER_MONO) < WHISPER_COOLDOWN_SEC:
                return None, "cooldown"
            _LAST_WHISPER_MONO = now_m

    lang_code = (language or "en").strip().lower()
    cli_lang = "en" if lang_code in ("auto", "en", "en-in", "en-us") else lang_code.split("-")[0]

    info = check_or_setup_whisper_cpp()
    if info["exe_exists"] and info["model_path"]:
        tmp_wav = ""
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tf:
                tmp_wav = tf.name
                tf.write(wav_bytes)
            cmd = [
                str(WHISPER_CLI_EXE),
                "-m",
                str(info["model_path"]),
                "-f",
                tmp_wav,
                "-l",
                cli_lang,
                "-nt",
                "--no-timestamps",
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
            raw_joined = " ".join(ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()).strip()
            cleaned = clean_whisper_transcript(raw_joined, allow_non_latin=True)
            if proc.returncode == 0 and cleaned:
                return cleaned, f"whisper.cpp:{Path(info['model_path']).name}({cli_lang})"
        except Exception:
            pass
        finally:
            if tmp_wav and os.path.exists(tmp_wav):
                try:
                    os.unlink(tmp_wav)
                except OSError:
                    pass

    if info["vosk_ready"]:
        global _VOSK_MODEL_CACHE
        try:
            import json as _json
            import vosk  # type: ignore

            vosk.SetLogLevel(-1)
            if _VOSK_MODEL_CACHE is None:
                _VOSK_MODEL_CACHE = vosk.Model(str(VOSK_MODEL_DIR))
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                rec = vosk.KaldiRecognizer(_VOSK_MODEL_CACHE, wf.getframerate() or 16000)
                while True:
                    chunk = wf.readframes(4000)
                    if not chunk:
                        break
                    rec.AcceptWaveform(chunk)
                res = _json.loads(rec.FinalResult() or "{}")
                cleaned_v = clean_whisper_transcript(str(res.get("text") or ""), allow_non_latin=True)
                if cleaned_v:
                    return cleaned_v, "vosk:small-en-in"
        except Exception:
            pass
    return None, "none"


class SpriteEars:
    """5-language microphone listener (en-IN, te-IN, ta-IN, ml-IN, kn-IN)."""

    WAKE_PATTERN = re.compile(
        r"\b(?:(?:hey|hi|ok|okay)\s+)?(?:sprite|spri|bright)\b[\s,:;-]*(.*)",
        re.IGNORECASE,
    )
    ENERGY_MIN = 80.0
    ENERGY_MAX = 450.0
    ONSET_THRESHOLD = 65.0
    SILERO_CUTOFF = 0.50

    def __init__(
        self,
        language: str = "en-IN",
        device_index: int | None = None,
        calibration_sec: float = 0.4,
    ):
        self.language = LANGUAGE_BCP47.get(language.lower(), language)
        self.device_index = device_index
        self.calibration_sec = calibration_sec
        self.recognizer = sr.Recognizer()
        self._configure_recognizer(self.recognizer)
        self._whisper_model: Any = None
        self._whisper_checked = False
        self.stt_backend: str = check_or_setup_whisper_cpp().get("backend", "speech_recognition:google")
        self._last_rms: float = 0.0
        self.on_barge_in: Callable[[], None] | None = None

    @staticmethod
    def _configure_recognizer(rec: sr.Recognizer) -> None:
        rec.pause_threshold = 0.58
        rec.non_speaking_duration = 0.28
        rec.phrase_threshold = 0.22
        rec.dynamic_energy_threshold = False
        rec.energy_threshold = max(SpriteEars.ENERGY_MIN, min(SpriteEars.ENERGY_MAX, float(rec.energy_threshold)))

    def _open_microphone(self) -> sr.Microphone:
        """Open default Windows mic (device_index=None) with automatic working-index fallback."""
        indices: list[int | None] = [self.device_index]
        if self.device_index is not None:
            indices.append(None)
        try:
            count = len(sr.Microphone.list_microphone_names())
            indices.extend(i for i in range(min(count, 16)) if i != self.device_index)
        except Exception:
            count = 0

        last_exc: Exception | None = None
        for idx in indices:
            mic = sr.Microphone(device_index=idx)
            try:
                with mic:
                    pass
                self.device_index = idx
                return sr.Microphone(device_index=idx)
            except Exception as exc:
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        return sr.Microphone(device_index=self.device_index)

    def set_language(self, language_or_name: str) -> str:
        self.language = LANGUAGE_BCP47.get(language_or_name.strip().lower(), "en-IN")
        return self.language

    @staticmethod
    def detect_voice_activity(pcm_bytes: bytes, energy_threshold: float = 80.0) -> tuple[bool, float]:
        """Silero VAD (ONNX cutoff 0.50 on 16 kHz mono PCM) + calibrated NumPy RMS onset (65.0)."""
        if not pcm_bytes:
            return False, 0.0
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float64)
        if samples.size < 16:
            return False, 0.0
        rms = float(np.sqrt(np.mean(np.square(samples))))
        energy_hit = rms >= max(SpriteEars.ONSET_THRESHOLD, min(float(energy_threshold) * 0.60, 95.0))
        sil_prob = silero_vad_score(pcm_bytes)
        if sil_prob is not None and not energy_hit:
            return sil_prob >= SpriteEars.SILERO_CUTOFF, round(rms, 2)
        return energy_hit, round(rms, 2)

    def _get_whisper(self) -> Any:
        if self._whisper_checked:
            return self._whisper_model
        self._whisper_checked = True
        try:
            from faster_whisper import WhisperModel

            for model_name, device, ctype in (
                ("small.en", "cuda", "int8_float16"),
                ("base", "cuda", "int8_float16"),
                ("base", "cpu", "int8"),
            ):
                try:
                    self._whisper_model = WhisperModel(model_name, device=device, compute_type=ctype)
                    self.stt_backend = f"faster-whisper:{model_name}@{device}({ctype})"
                    return self._whisper_model
                except Exception:
                    continue
        except (Exception, OSError):
            self._whisper_model = None
        self.stt_backend = "speech_recognition:google"
        return self._whisper_model

    def calibrate(self) -> float:
        with self._open_microphone() as source:
            self.recognizer.adjust_for_ambient_noise(source, duration=self.calibration_sec)
        capped = max(self.ENERGY_MIN, min(self.ENERGY_MAX, float(self.recognizer.energy_threshold)))
        self.recognizer.energy_threshold = capped
        self.recognizer.dynamic_energy_threshold = False
        self.recognizer.pause_threshold = 0.58
        self.recognizer.non_speaking_duration = 0.28
        return capped

    def measure_mic_rms(self, sample_sec: float = 0.35) -> dict[str, Any]:
        """Sample live microphone RMS energy level and calibrated threshold for /api/mic_test."""
        try:
            mics = sr.Microphone.list_microphone_names()
        except Exception:
            mics = []
        try:
            with self._open_microphone() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=min(0.4, self.calibration_sec))
                self.recognizer.energy_threshold = max(
                    self.ENERGY_MIN, min(self.ENERGY_MAX, float(self.recognizer.energy_threshold))
                )
                self.recognizer.dynamic_energy_threshold = False
                frames = max(1, int((source.SAMPLE_RATE / source.CHUNK) * sample_sec))
                chunks = [source.stream.read(source.CHUNK) for _ in range(frames)]
            raw = b"".join(chunks)
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64)
            rms = round(float(np.sqrt(np.mean(np.square(samples)))) if samples.size else 0.0, 2)
            self._last_rms = rms
            return {
                "ok": True,
                "rms": rms,
                "energy_threshold": round(float(self.recognizer.energy_threshold), 1),
                "dynamic_energy_threshold": bool(self.recognizer.dynamic_energy_threshold),
                "pause_threshold": float(self.recognizer.pause_threshold),
                "non_speaking_duration": float(self.recognizer.non_speaking_duration),
                "device_index": self.device_index,
                "mic_count": len(mics),
            }
        except Exception as exc:
            return {
                "ok": False,
                "rms": 0.0,
                "energy_threshold": round(float(self.recognizer.energy_threshold), 1),
                "dynamic_energy_threshold": bool(self.recognizer.dynamic_energy_threshold),
                "pause_threshold": float(self.recognizer.pause_threshold),
                "non_speaking_duration": float(self.recognizer.non_speaking_duration),
                "device_index": self.device_index,
                "mic_count": len(mics),
                "error": str(exc),
            }

    def _transcribe(self, audio: sr.AudioData) -> str | None:
        wav_bytes = audio.get_wav_data(convert_rate=16000, convert_width=2)
        has_voice, _rms = SpriteEars.detect_voice_activity(wav_bytes[44:], energy_threshold=self.recognizer.energy_threshold)
        if not has_voice:
            return None
        lang_hint = "en" if self.language.lower() in ("auto", "en", "en-in", "en-us") else self.language.split("-")[0]

        # 1 & 2. Unblocked local STT (-l en fast default + EN/TE/TA/ML/KN switch + 0.75s cooldown): whisper.cpp -> Vosk
        local_txt, local_backend = transcribe_wav_bytes_local(wav_bytes, language=lang_hint)
        if local_txt:
            self.stt_backend = local_backend
            return local_txt

        # 3. Optional faster-whisper if host allows ctranslate2
        whisper = self._get_whisper()
        if whisper is not None:
            buf = io.BytesIO(wav_bytes)
            with wave.open(buf, "rb"):
                pass
            buf.seek(0)
            lang_short = self.language.split("-")[0]
            segments, _ = whisper.transcribe(buf, beam_size=1, language=lang_short)
            text = clean_whisper_transcript(" ".join(s.text.strip() for s in segments).strip(), allow_non_latin=True)
            if text:
                return text

        # 4. Online SpeechRecognition fallback when connected
        sr_lang = "en-IN" if self.language.lower() == "auto" else self.language
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                txt = self.recognizer.recognize_google(audio, language=sr_lang)
                cleaned_g = clean_whisper_transcript(str(txt or ""), allow_non_latin=True)
                if cleaned_g:
                    self.stt_backend = "speech_recognition:google"
                    return cleaned_g
                return None
            except sr.UnknownValueError:
                return None
            except sr.RequestError as exc:
                last_err = exc
                time.sleep(0.3 * (attempt + 1))
        if last_err is not None:
            return None
        return None

    def extract_after_wake_word(self, transcript: str) -> str | None:
        match = self.WAKE_PATTERN.search(transcript)
        if not match:
            return None
        rest = match.group(1).strip()
        return rest if rest else "__WAKE_ONLY__"

    def strip_wake_prefix(self, transcript: str) -> str:
        return re.sub(
            r"^(?:(?:hey|hi|ok|okay)\s+)?(?:sprite|spri|bright)\b[\s,:;-]*",
            "",
            transcript.strip(),
            flags=re.IGNORECASE,
        ).strip()

    def listen_once(
        self,
        timeout: float = 6.0,
        phrase_time_limit: float = 12.0,
        require_wake_word: bool = False,
    ) -> str | None:
        with sr.Microphone(device_index=self.device_index) as source:
            audio = self.recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_time_limit)
        transcript = self._transcribe(audio)
        if not transcript:
            return None
        if require_wake_word:
            return self.extract_after_wake_word(transcript)
        return transcript.strip()

    def run_continuous_wake_loop(
        self,
        on_command: Any,
        on_wake_only: Any = None,
        on_state: Any = None,
        is_active: Any = None,
    ) -> None:
        """Always-on background wake-word loop with follow-up window, barge-in, and mic stream recovery."""
        backoff = 0.3
        calibrated = False
        timeout_cycles = 0
        follow_up_until = 0.0
        while is_active is None or is_active():
            try:
                if is_tts_speaking():
                    time.sleep(0.08)
                    continue
                if not calibrated:
                    self.calibrate()
                    calibrated = True
                in_followup = time.monotonic() < follow_up_until
                if on_state:
                    on_state("LISTENING", "Follow-up ready..." if in_followup else "Listening for 'Sprite'...")
                cmd = self.listen_once(timeout=4.0, phrase_time_limit=10.0, require_wake_word=not in_followup)
                backoff = 0.3
                timeout_cycles = 0
                if is_active is not None and not is_active():
                    break
                if cmd and self.on_barge_in:
                    try:
                        self.on_barge_in()
                    except Exception:
                        pass
                if cmd == "__WAKE_ONLY__":
                    follow_up_until = time.monotonic() + 8.0
                    if on_wake_only:
                        on_wake_only()
                elif cmd:
                    follow_up_until = time.monotonic() + 7.0
                    on_command(cmd)
            except sr.WaitTimeoutError:
                backoff = 0.3
                timeout_cycles += 1
                # Periodic lightweight ambient drift check (every ~20 idle cycles) keeping bounds 120..450
                if timeout_cycles >= 20:
                    timeout_cycles = 0
                    calibrated = False
                continue
            except (OSError, AttributeError, RuntimeError) as exc:
                # Stream dropped or mic reset: switch/fallback device_index cleanly and re-calibrate
                calibrated = False
                self.device_index = None
                self.recognizer = sr.Recognizer()
                self._configure_recognizer(self.recognizer)
                if on_state:
                    on_state("LISTENING", f"Recovering mic stream ({exc})...")
                time.sleep(backoff)
                backoff = min(2.0, backoff * 1.5)
            except Exception:
                time.sleep(0.35)


class GlobalHotkeyListener:
    """Registers Windows system-wide Ctrl+Alt+J/S/O/M/X hotkeys via Win32 RegisterHotKey."""

    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    MOD_NOREPEAT = 0x4000
    WM_HOTKEY = 0x0312
    HOTKEY_SPECS: dict[str, tuple[int, int, str]] = {
        "ptt": (1, 0x4A, "Ctrl+Alt+J"),             # Push-to-Talk voice toggle
        "what_i_see": (2, 0x53, "Ctrl+Alt+S"),      # Instant What am I looking at
        "toggle_overlay": (3, 0x4F, "Ctrl+Alt+O"),  # Show/Hide Cyber-Cat Overlay
        "toggle_mute": (4, 0x4D, "Ctrl+Alt+M"),     # Mute/Unmute Sprite voice
        "emergency_stop": (5, 0x58, "Ctrl+Alt+X"),  # Emergency Stop (auto_act=False)
    }

    def __init__(self, callbacks: Any):
        if callable(callbacks):
            self.callbacks: dict[str, Callable[[], None]] = {"ptt": callbacks}
        elif isinstance(callbacks, dict):
            self.callbacks = {str(k): v for k, v in callbacks.items() if callable(v)}
        else:
            self.callbacks = {}
        self._running = False
        self._thread: threading.Thread | None = None
        self.registered_ids: dict[int, str] = {}
        self.active_hotkeys: dict[str, str] = {}
        self._ready_event = threading.Event()

    def start(self, wait_ready: float = 0.0) -> None:
        if self._running:
            return
        self._running = True
        self._ready_event.clear()
        self._thread = threading.Thread(target=self._pump, daemon=True, name="SpriteGlobalHotkeys")
        self._thread.start()
        if wait_ready > 0:
            self._ready_event.wait(timeout=wait_ready)

    def _pump(self) -> None:
        registered: dict[int, str] = {}
        poll_fallbacks: list[tuple[str, int]] = []
        poll_down: set[str] = set()
        active_map: dict[str, str] = {}
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            mods = self.MOD_CONTROL | self.MOD_ALT
            for name, (hid, vk, _label) in self.HOTKEY_SPECS.items():
                if name not in self.callbacks:
                    continue
                ok = user32.RegisterHotKey(None, hid, mods | self.MOD_NOREPEAT, vk)
                if not ok:
                    ok = user32.RegisterHotKey(None, hid, mods, vk)
                if ok:
                    registered[hid] = name
                    active_map[name] = "RegisterHotKey"
                else:
                    poll_fallbacks.append((name, vk))
                    active_map[name] = "GetAsyncKeyState_fallback"
            self.registered_ids = dict(registered)
            self.active_hotkeys = dict(active_map)
            self._ready_event.set()
            if not registered and not poll_fallbacks:
                return
            msg = wintypes.MSG()
            vk_ctrl, vk_alt = 0x11, 0x12
            try:
                while self._running:
                    while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                        if msg.message == self.WM_HOTKEY and int(msg.wParam) in registered:
                            key_name = registered[int(msg.wParam)]
                            cb = self.callbacks.get(key_name)
                            if cb:
                                threading.Thread(target=cb, daemon=True, name=f"SpriteHotkey_{key_name}").start()
                    if poll_fallbacks:
                        ctrl_held = bool(user32.GetAsyncKeyState(vk_ctrl) & 0x8000)
                        alt_held = bool(user32.GetAsyncKeyState(vk_alt) & 0x8000)
                        for fname, fvk in poll_fallbacks:
                            pressed = ctrl_held and alt_held and bool(user32.GetAsyncKeyState(fvk) & 0x8000)
                            if pressed and fname not in poll_down:
                                poll_down.add(fname)
                                cb = self.callbacks.get(fname)
                                if cb:
                                    threading.Thread(target=cb, daemon=True, name=f"SpriteHotkey_{fname}").start()
                            elif not pressed and fname in poll_down:
                                poll_down.discard(fname)
                    time.sleep(0.06)
            finally:
                for hid in registered:
                    try:
                        user32.UnregisterHotKey(None, hid)
                    except Exception:
                        pass
                self.registered_ids = {}
                self.active_hotkeys = {}
        except Exception:
            self._ready_event.set()

    def stop(self) -> None:
        self._running = False
