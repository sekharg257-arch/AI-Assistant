"""100-Phrase Multilingual (English / Tamil / Tenglish) Utterance Benchmark & Latency Harness for Project Sprite."""

from __future__ import annotations

import time
from typing import Any

from sprite_voice_router import parse_voice_to_cli_argv


BENCHMARK_UTTERANCES: list[tuple[str, str]] = [
    # 1-15 Messaging & status
    ("send a message to Manju saying I'll be late", "msg"),
    ("confirm send a message to Manju saying On my way", "msg"),
    ("send email to arun@example.com with subject Update saying Done", "msg"),
    ("did you send the message or not", "msg"),
    ("was it sent", "msg"),
    ("status of my last email", "msg"),
    ("send a whatsapp to Amma saying reached safely", "msg"),
    ("confirm send whatsapp to Ravi saying meeting at 5", "msg"),
    ("message Karthik saying call me back", "msg"),
    ("text Priya saying bring lab notes", "msg"),
    ("mail dean@college.edu saying project report attached", "msg"),
    ("draft a friendly whatsapp to Suresh saying let's study", "msg"),
    ("reply to Manju saying yes confirmed", "msg"),
    ("did u send it", "msg"),
    ("has the message been sent", "msg"),
    # 16-30 Media & Daily Suite
    ("play Tamil songs", "play"),
    ("play music", "play"),
    ("play Ilayaraja melodies on youtube", "yt"),
    ("weather today", "weather"),
    ("weather in Chennai", "weather"),
    ("what is the weather in Madurai", "weather"),
    ("latest news", "news"),
    ("tech news headlines", "news"),
    ("set a 15 minute timer", "timer"),
    ("start 25 minute pomodoro timer", "timer"),
    ("check timer status", "timer"),
    ("cancel active timer", "timer"),
    ("add jumper wires to my list", "list"),
    ("show my list", "list"),
    ("good morning", "routine"),
    # 31-45 System & Linux/WSL
    ("check RAM and GPU", "sys"),
    ("system vitals", "sys"),
    ("open notepad", "sys"),
    ("open vs code", "sys"),
    ("kill chrome", "sys"),
    ("lock screen", "sys"),
    ("volume 50", "sys"),
    ("mute volume", "sys"),
    ("brightness 75%", "sys"),
    ("ls -la", "sh"),
    ("pwd", "sh"),
    ("df -h", "sh"),
    ("ps aux", "sh"),
    ("grep Sprite AGENTS.md", "sh"),
    ("git status", "sh"),
    # 46-65 Workspace, Engineering, RAG, Sims, ECE
    ("clean workspace", "workspace"),
    ("code workspace", "workspace"),
    ("study mode", "routine"),
    ("find a simulator for ROS 2", "sim"),
    ("best simulator for ESP32", "sim"),
    ("quiz me on my robotics project", "quiz"),
    ("generate quiz on arduino", "quiz"),
    ("search docs for voice access", "rag"),
    ("what is the sensor reading", "ece"),
    ("check serial port for esp32", "ece"),
    ("log that I tested the L298N motor driver", "ece"),
    ("what did I change today", "ece"),
    ("git summary", "ece"),
    ("build firmware", "ece"),
    ("undo that", "undo"),
    ("what do you remember about me", "memory"),
    ("remember that ESP32 ADC pin is GPIO 34", "memory"),
    ("what was that ESP32 pin note", "memory"),
    ("sync presence", "presence"),
    ("am i in a meeting", "presence"),
    # 66-85 Tenglish & Tamil-English code-switched natural speech
    ("Sprite check RAM and GPU", "sys"),
    ("hey Sprite weather today", "weather"),
    ("ok Sprite set a 10 minute timer", "timer"),
    ("Sprite play Anirudh hits", "play"),
    ("Sprite open terminal", "sys"),
    ("Sprite clean workspace", "workspace"),
    ("Sprite show my list", "list"),
    ("Sprite add solder wire to my list", "list"),
    ("Sprite find file README.md", "file"),
    ("Sprite read file MEMORY.md", "file"),
    ("Sprite good night", "routine"),
    ("Sprite start meeting", "presence"),
    ("Sprite summarize meeting", "presence"),
    ("Sprite confirm send a message to Manju saying coming now", "msg"),
    ("Sprite did you send it or not", "msg"),
    ("vanakkam Sprite weather in Madurai", "weather"),
    ("hey Sprite pls play AR Rahman Tamil songs", "play"),
    ("Sprite undo last file action", "undo"),
    ("Sprite hardware note tested ultrasonic sensor at 5V", "ece"),
    ("Sprite what did I change today", "ece"),
    # 86-100 Semantic variations & Clean Exit & Open-ended Ask
    ("check battery and gpu temperature", "sys"),
    ("free up laptop ram right now", "workspace"),
    ("show me available sprite commands", "cheatsheet"),
    ("switch to quiet study mode", "routine"),
    ("did my whatsapp reach yet", "msg"),
    ("revert the last file move", "undo"),
    ("summarize today code commits", "ece"),
    ("check arduino uart output", "ece"),
    ("show top news headlines", "news"),
    ("sync cloud backup now", "presence"),
    ("explain PID controller tuning clearly", "ask"),
    ("how does SPI differ from I2C", "ask"),
    ("exit sprite", "exit"),
    ("stop listening", "exit"),
    ("quit sprite", "exit"),
]


def run_benchmark() -> dict[str, Any]:
    """Score 100 multilingual/Tenglish phrases for deterministic routing latency & accuracy."""
    latencies: list[float] = []
    passed = 0
    misses: list[dict[str, str]] = []

    for phrase, expected_cmd in BENCHMARK_UTTERANCES:
        t0 = time.perf_counter()
        argv = parse_voice_to_cli_argv(phrase)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(dt_ms)
        got_cmd = argv[0] if argv else ""
        if got_cmd == expected_cmd:
            passed += 1
        else:
            misses.append({"phrase": phrase, "expected": expected_cmd, "got": str(argv)})

    total = len(BENCHMARK_UTTERANCES)
    avg_ms = round(sum(latencies) / max(1, len(latencies)), 3)
    p95_ms = round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 3)
    return {
        "ok": passed >= int(total * 0.92),
        "total": total,
        "passed": passed,
        "accuracy_pct": round((passed / max(1, total)) * 100.0, 1),
        "avg_route_ms": avg_ms,
        "p95_route_ms": p95_ms,
        "misses": misses[:10],
        "summary": f"Benchmark {passed}/{total} ({round((passed / max(1, total)) * 100.0, 1)}%) | avg={avg_ms}ms | p95={p95_ms}ms",
    }
