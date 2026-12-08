"""Project Sprite Main Loop: 5-Language Voice/Text -> Intent & Vision -> EN/TE/TA/ML/KN Knowledge -> Brain -> Speech."""

from __future__ import annotations

import argparse
import re
import sys
import time

import speech_recognition as sr

from sprite_brain import SpriteBrain
from sprite_knowledge import SpriteKnowledge
from sprite_navigator import SpriteNavigator
from sprite_router import SpriteRouter
from sprite_voice import SpriteEars, SpriteMouth, normalize_lang_code


LANGUAGE_SWITCH_ACKS: dict[str, str] = {
    "en": "Got it! I will speak and listen in Indian English.",
    "te": "సరే! ఇకపై నేను తెలుగులో మాట్లాడతాను.",
    "ta": "சரி! இனி நான் தமிழில் பேசுகிறேன்.",
    "ml": "ശരി! ഇനി ഞാൻ മലയാളത്തിൽ സംസാരിക്കാം.",
    "kn": "ಸರಿ! ಇನ್ನು ಮುಂದೆ ನಾನು ಕನ್ನಡದಲ್ಲಿ ಮಾತನಾಡುತ್ತೇನೆ.",
}


class SpriteAssistant:
    """Sharp, warm, multilingual female sprite assistant for daily work and research."""

    def __init__(
        self,
        prefer_llm: str = "auto",
        model_override: str | None = None,
        speak_enabled: bool = True,
        language: str = "en",
    ):
        short_lang = normalize_lang_code(language)
        self.knowledge = SpriteKnowledge()
        self.brain = SpriteBrain(prefer=prefer_llm, model_override=model_override, active_language=short_lang)
        self.nav = SpriteNavigator()
        self.ears = SpriteEars(language=short_lang)
        self.mouth = SpriteMouth(active_language=short_lang) if speak_enabled else None
        self.router = SpriteRouter(brain=self.brain, navigator=self.nav, knowledge=self.knowledge, mouth=self.mouth)

    def say(self, text: str, language: str | None = None) -> None:
        print(f"[Sprite] {text}")
        if self.mouth is not None:
            voice_used = self.mouth.speak(text, wait=True, language=language)
            if voice_used:
                print(f"[Voice] {voice_used}")

    def switch_language(self, lang_name: str) -> tuple[str, str]:
        code = normalize_lang_code(lang_name)
        self.ears.set_language(code)
        self.brain.set_language(code)
        if self.mouth is not None:
            self.mouth.set_language(code)
        return code, LANGUAGE_SWITCH_ACKS.get(code, LANGUAGE_SWITCH_ACKS["en"])

    def try_shortcut(self, raw_text: str) -> tuple[bool, str | None, str | None]:
        text = self.ears.strip_wake_prefix(raw_text)
        if not text:
            return True, "Right here! What can I help you with?", None
        low = text.lower()

        if low in ("exit", "quit", "bye", "goodbye", "stop listening", "go to sleep"):
            return True, "__EXIT__", None

        # Language switching voice commands
        m_lang = re.match(
            r"^(?:speak|talk|switch|listen|reply)\s+(?:to\s+me\s+)?in\s+(telugu|tamil|malayalam|kannada|english)$",
            low,
        )
        if m_lang:
            code, ack = self.switch_language(m_lang.group(1))
            return True, ack, code

        # Explicit language Wikipedia shortcut
        m_lang_wiki = re.match(
            r"^(?:(telugu|tamil|malayalam|kannada|english)\s+wikipedia|wikipedia\s+in\s+(telugu|tamil|malayalam|kannada|english))\s+(?:for\s+|about\s+)?(.+)$",
            text,
            flags=re.IGNORECASE,
        )
        if m_lang_wiki:
            lang_word = (m_lang_wiki.group(1) or m_lang_wiki.group(2) or "en").lower()
            code = normalize_lang_code(lang_word)
            art = self.knowledge.get_wikipedia(m_lang_wiki.group(3).strip(), lang=code)
            return True, f"{art.title}: {art.summary}", art.lang

        # Wikipedia -> Notepad compound shortcut
        m_wiki_note = re.match(
            r"^(?:search\s+wikipedia\s+for|wikipedia|wiki)\s+(.+?)\s+(?:and\s+)?save\s+(?:notes\s+)?to\s+notepad$",
            low,
        )
        if m_wiki_note:
            return True, self.nav.dispatch("wiki_to_notepad", {"topic": m_wiki_note.group(1).strip()}, self.knowledge), None

        return False, None, None

    def handle_input(self, raw_text: str) -> bool:
        if not raw_text.strip():
            return True
        print(f"[You] {raw_text}")

        try:
            handled, res, lang_hint = self.try_shortcut(raw_text)
        except Exception as exc:
            self.say(f"Hit a small snag: {exc}")
            return True

        if handled:
            if res == "__EXIT__":
                self.say("Sprite signing off. Have a great day!")
                return False
            self.say(res or "Done!", language=lang_hint)
            return True

        prompt = self.ears.strip_wake_prefix(raw_text)
        routed = self.router.route(prompt, auto_act=True, speak_enabled=(self.mouth is not None))
        print(f"[{routed.tier} | {routed.latency_ms}ms | {routed.tool_step}]")
        if routed.already_spoken:
            print(f"[Sprite] {routed.reply}")
        else:
            self.say(routed.reply, language=routed.language if routed.language != "en" else None)
        return True

    def run_voice_loop(self, strict_wake: bool = False, with_voice_access: bool = False) -> None:
        if with_voice_access:
            print(f"[Voice Access] {SpriteMouth.launch_voice_access()}")
        try:
            self.ears.calibrate()
        except Exception as exc:
            self.say(f"Mic calibration failed ({exc}). Switching to text mode.")
            self.run_text_loop()
            return

        llm_note = (
            f"Connected to {self.brain.active.provider} ({self.brain.active.selected_model})."
            if self.brain.active
            else "Local language model is offline right now; five-language voice, Wikipedia, and desktop shortcuts are active."
        )
        wake_note = "Say Sprite before a command." if strict_wake else "Listening whenever you are ready."
        self.say(f"Vanakkam! Sprite is online. {llm_note} {wake_note}")

        while True:
            try:
                heard = self.ears.listen_once(require_wake_word=strict_wake)
            except sr.WaitTimeoutError:
                continue
            except KeyboardInterrupt:
                self.say("Sprite paused.")
                break
            except Exception as exc:
                print(f"[Sprite Ear Warning] {exc}", file=sys.stderr)
                time.sleep(0.5)
                continue

            if not heard:
                continue
            if heard == "__WAKE_ONLY__":
                self.say("Yes, I am listening!")
                continue
            if not self.handle_input(heard):
                break

    def run_text_loop(self) -> None:
        llm_note = (
            f"Connected to {self.brain.active.provider} ({self.brain.active.selected_model})."
            if self.brain.active
            else "Local language model offline; five-language voice, Wikipedia, and shortcuts are active."
        )
        self.say(f"Sprite text mode ready! {llm_note}")
        while True:
            try:
                line = input("Sprite> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not self.handle_input(line):
                break

    def close(self) -> None:
        if self.mouth is not None:
            self.mouth.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Project Sprite Assistant")
    parser.add_argument("--text", action="store_true", help="Use keyboard input mode")
    parser.add_argument("--once", type=str, default="", help="Execute a single command and exit")
    parser.add_argument("--strict-wake", action="store_true", help="Require 'Sprite' / 'Hey Sprite' wake word")
    parser.add_argument("--lang", choices=["en", "te", "ta", "ml", "kn"], default="en", help="Initial voice/recognition language")
    parser.add_argument("--prefer", choices=["auto", "ollama", "lmstudio"], default="auto")
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--no-speak", action="store_true")
    parser.add_argument("--with-voice-access", action="store_true")
    args = parser.parse_args()

    sprite = SpriteAssistant(
        prefer_llm=args.prefer,
        model_override=args.model,
        speak_enabled=not args.no_speak,
        language=args.lang,
    )
    try:
        if args.once:
            sprite.handle_input(args.once)
        elif args.text:
            sprite.run_text_loop()
        else:
            sprite.run_voice_loop(strict_wake=args.strict_wake, with_voice_access=args.with_voice_access)
    finally:
        sprite.close()


if __name__ == "__main__":
    main()
