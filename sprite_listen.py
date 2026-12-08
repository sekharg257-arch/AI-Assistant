"""Continuous Hands-Free Two-Way Voice Loop for Project Sprite (whisper.cpp/Vosk + Edge-TTS + Echo Guard)."""

from __future__ import annotations

from datetime import datetime
import io
import json
import os
from pathlib import Path
import signal
import time
from typing import Any, Callable

# Lock GPU 0 & enable streaming Edge-TTS with offline SAPI fallback by default
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "0")
os.environ.setdefault("OLLAMA_MAX_LOADED_MODELS", "1")
os.environ.setdefault("OLLAMA_NUM_PARALLEL", "1")
os.environ.setdefault("OLLAMA_KEEP_ALIVE", "2m")
os.environ.setdefault("SPRITE_ENABLE_TTS", "1")

import speech_recognition as sr

from sprite_cli import run_cli
from sprite_presence import BackgroundPresenceWorker
from sprite_voice import (
    GlobalHotkeyListener,
    SpriteEars,
    SpriteMouth,
    barge_in_stop_tts,
    check_or_setup_whisper_cpp,
    is_tts_speaking,
    transcribe_wav_bytes_local,
)
from sprite_voice_router import parse_voice_to_cli_argv


BASE_DIR = Path(__file__).resolve().parent
REPLAY_LOG = BASE_DIR / "vault" / "replay_log.jsonl"

DEFAULT_VAD_PARAMS: dict[str, Any] = {
    "min_silence_duration_ms": 450,
    "speech_pad_ms": 200,
}


def append_replay_trace(
    *,
    transcript: str,
    argv: list[str],
    reply: str,
    rc: int,
    mic_ms: float = 0.0,
    stt_ms: float = 0.0,
    route_ms: float = 0.0,
    action_ms: float = 0.0,
    tts_ms: float = 0.0,
    backend: str = "",
) -> None:
    """Append per-command timing & replay telemetry to vault/replay_log.jsonl."""
    try:
        REPLAY_LOG.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "transcript": transcript,
            "argv": argv,
            "rc": rc,
            "reply": (reply or "")[:300],
            "backend": backend,
            "mic_ms": round(mic_ms, 1),
            "stt_ms": round(stt_ms, 1),
            "route_ms": round(route_ms, 1),
            "action_ms": round(action_ms, 1),
            "tts_ms": round(tts_ms, 1),
        }
        with open(REPLAY_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def dispatch_voice_transcript(transcript: str, dry_run: bool = False) -> tuple[bool, int, str, list[str]]:
    """Map an unrestricted spoken transcript directly to deterministic CLI execution without wake-word gates."""
    clean = (transcript or "").strip()
    if not clean:
        return True, 0, "", []
    t_route0 = time.perf_counter()
    argv = parse_voice_to_cli_argv(clean)
    route_ms = (time.perf_counter() - t_route0) * 1000.0
    if not argv:
        return True, 0, "", []
    if argv[0] == "exit":
        append_replay_trace(transcript=clean, argv=argv, reply="Sprite listener stopped.", rc=0, route_ms=route_ms)
        return False, 0, "Sprite listener stopped.", argv

    t_act0 = time.perf_counter()
    rc, msg = run_cli(argv, dry_run=dry_run, emit=True)
    action_ms = (time.perf_counter() - t_act0) * 1000.0
    append_replay_trace(
        transcript=clean,
        argv=argv,
        reply=msg,
        rc=rc,
        route_ms=route_ms,
        action_ms=action_ms,
    )
    return True, rc, msg, argv


def _load_whisper_cuda_or_fallback(model_name: str = "base") -> tuple[Any | None, str]:
    info = check_or_setup_whisper_cpp()
    if info.get("exe_exists") and info.get("model_path"):
        return None, str(info.get("backend"))
    if info.get("vosk_ready"):
        return None, "vosk:small-en-in"
    try:
        from faster_whisper import WhisperModel

        for mname, dev, ctype in (
            (model_name, "cuda", "int8_float16"),
            ("base", "cuda", "int8_float16"),
            ("base", "cpu", "int8"),
        ):
            try:
                mdl = WhisperModel(mname, device=dev, compute_type=ctype)
                return mdl, f"faster-whisper:{mname}@{dev}({ctype})"
            except Exception:
                continue
    except (Exception, OSError):
        pass
    return None, "speech_recognition:google_fallback"


def _transcribe_audio_with_vad(
    ears: SpriteEars,
    audio: sr.AudioData,
    whisper_model: Any | None,
) -> str | None:
    wav_bytes = audio.get_wav_data(convert_rate=16000, convert_width=2)
    has_voice, _rms = SpriteEars.detect_voice_activity(wav_bytes[44:], energy_threshold=ears.recognizer.energy_threshold)
    if not has_voice:
        return None

    lang_hint = "en" if ears.language.lower() in ("auto", "en", "en-in", "en-us") else ears.language.split("-")[0]
    local_txt, local_backend = transcribe_wav_bytes_local(wav_bytes, language=lang_hint)
    if local_txt:
        ears.stt_backend = local_backend
        return local_txt

    if whisper_model is not None:
        buf = io.BytesIO(wav_bytes)
        segments, _ = whisper_model.transcribe(
            buf,
            beam_size=1,
            language="en",
            vad_filter=True,
            vad_parameters=DEFAULT_VAD_PARAMS,
        )
        txt = " ".join(s.text.strip() for s in segments).strip()
        if txt:
            return txt
        return None

    return ears._transcribe(audio)


def run_hands_free_listener(
    voice_model: str = "base",
    once: bool = False,
    enable_tts: bool | None = None,
    on_state: Callable[[str, str], None] | None = None,
    on_log: Callable[[str, str], None] | None = None,
    on_amp: Callable[[float], None] | None = None,
    stop_event: Any | None = None,
) -> tuple[int, str]:
    """Run continuous hands-free two-way terminal voice loop with echo gate and instant barge-in."""
    stop_flag = False

    def _sig_handler(_signum: int, _frame: Any) -> None:
        nonlocal stop_flag
        stop_flag = True
        barge_in_stop_tts()

    try:
        signal.signal(signal.SIGINT, _sig_handler)
    except Exception:
        pass

    ears = SpriteEars(language="en-IN")
    tts_on = bool(enable_tts if enable_tts is not None else (os.environ.get("SPRITE_ENABLE_TTS", "1") == "1"))
    mouth = SpriteMouth(enable_tts=tts_on)
    if on_amp is not None:
        mouth.set_amplitude_callback(on_amp)

    def _on_barge_hotkey() -> None:
        barge_in_stop_tts()
        if on_state:
            on_state("LISTENING", "Barge-in interrupt — listening...")

    hotkeys = GlobalHotkeyListener({"ptt": _on_barge_hotkey})
    hotkeys.start(wait_ready=0.5)

    whisper_mdl, backend_lbl = _load_whisper_cuda_or_fallback(model_name=voice_model)
    bg_worker = BackgroundPresenceWorker(check_interval_sec=60.0, sync_interval_sec=600.0)
    bg_worker.start()

    if on_log is None:
        print(
            f"[Sprite] Hands-free Voice online | STT={backend_lbl} | TTS={'on' if mouth.tts_enabled else 'off'} | "
            "EchoGuard=on | Hotkey=Ctrl+Alt+J | Say 'exit sprite' or Ctrl+C to quit.",
            flush=True,
        )
    else:
        on_log("SYSTEM", f"Voice online | STT={backend_lbl} | TTS={'on' if mouth.tts_enabled else 'off'}")

    try:
        try:
            ears.calibrate()
        except Exception as exc:
            if on_log is not None:
                on_log("SYSTEM", f"Mic unavailable ({exc}); waiting for keyboard commands.")
                while not stop_flag and (stop_event is None or not stop_event.is_set()):
                    time.sleep(0.25)
                return 0, "Exited cleanly."
            print(f"[Sprite] Mic unavailable ({exc}); switching to text terminal shell.")
            return run_cli(["shell"], emit=True)

        while not stop_flag and (stop_event is None or not stop_event.is_set()):
            try:
                # Acoustic echo guard: do not capture Sprite's own TTS output
                if is_tts_speaking():
                    time.sleep(0.08)
                    continue

                if on_state:
                    on_state("LISTENING", "Listening...")
                t_mic0 = time.perf_counter()
                with ears._open_microphone() as source:
                    audio = ears.recognizer.listen(source, timeout=4.0, phrase_time_limit=12.0)
                mic_ms = (time.perf_counter() - t_mic0) * 1000.0

                if is_tts_speaking():
                    continue

                if on_state:
                    on_state("THINKING", "Transcribing & routing...")
                t_stt0 = time.perf_counter()
                transcript = _transcribe_audio_with_vad(ears, audio, whisper_mdl)
                stt_ms = (time.perf_counter() - t_stt0) * 1000.0
                if not transcript:
                    if on_state:
                        on_state("IDLE", "Standing by")
                    continue

                if on_log:
                    on_log("YOU", transcript)
                else:
                    print(f"YOU > {transcript}", flush=True)

                t_r0 = time.perf_counter()
                argv = parse_voice_to_cli_argv(transcript)
                route_ms = (time.perf_counter() - t_r0) * 1000.0
                if not argv:
                    continue
                if argv[0] == "exit":
                    append_replay_trace(transcript=transcript, argv=argv, reply="Sprite exited.", rc=0, mic_ms=mic_ms, stt_ms=stt_ms, route_ms=route_ms, backend=ears.stt_backend)
                    break

                t_a0 = time.perf_counter()
                rc, msg = run_cli(argv, dry_run=False, emit=(on_log is None))
                action_ms = (time.perf_counter() - t_a0) * 1000.0
                if on_log and msg:
                    on_log("SPRITE", msg)

                tts_ms = 0.0
                if mouth.tts_enabled and msg:
                    if on_state:
                        on_state("SPEAKING", "Speaking...")
                    t_t0 = time.perf_counter()
                    spoken_line = msg.splitlines()[0][:220]
                    mouth.speak(spoken_line, wait=True)
                    tts_ms = (time.perf_counter() - t_t0) * 1000.0

                append_replay_trace(
                    transcript=transcript,
                    argv=argv,
                    reply=msg,
                    rc=rc,
                    mic_ms=mic_ms,
                    stt_ms=stt_ms,
                    route_ms=route_ms,
                    action_ms=action_ms,
                    tts_ms=tts_ms,
                    backend=ears.stt_backend,
                )
                if on_state:
                    on_state("IDLE", "Ready")
                if once:
                    break
            except sr.WaitTimeoutError:
                if on_state:
                    on_state("IDLE", "Standing by")
                if once:
                    break
                continue
            except KeyboardInterrupt:
                print()
                break
            except Exception as exc:
                if on_log:
                    on_log("SYSTEM", f"Mic notice: {exc}")
                else:
                    print(f"[Sprite] Mic stream notice: {exc}", flush=True)
                time.sleep(0.4)
                if once:
                    break
    finally:
        hotkeys.stop()
        mouth.stop_speaking()
        mouth.close()
        bg_worker.stop()
        if on_log is None:
            print("[Sprite] Listener closed cleanly (0 orphan processes).", flush=True)
    return 0, "Listener exited cleanly."


if __name__ == "__main__":
    raise SystemExit(run_hands_free_listener()[0])
