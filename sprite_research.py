"""Lightweight Simulation & Research Guide + Project-Based Quiz Generator for Project Sprite.

Explicitly avoids spawning heavy local Gazebo/Isaac Sim containers on 16 GB RAM / 6 GB VRAM;
instead recommends lightweight browser/cloud simulations and generates clean code, prompts, and project quizzes.
"""

from __future__ import annotations

import json
import re
from typing import Any

from sprite_brain import call_ollama_fast, probe_ollama
from sprite_rag import SpriteLocalRAG


LIGHTWEIGHT_SIM_CATALOG: list[dict[str, Any]] = [
    {
        "id": "wokwi",
        "name": "Wokwi Embedded & IoT Simulator",
        "domains": ["iot", "esp32", "arduino", "stm32", "raspberry", "pico", "sensor", "mqtt", "robotics", "embedded"],
        "url": "https://wokwi.com",
        "ram_footprint": "0 MB local (100% browser WebAssembly)",
        "why": "Runs ESP32, Arduino, STM32, Pi Pico, Wi-Fi/MQTT, servo, IMU, and ultrasonic sensors instantly in Chrome/Edge.",
        "starter_prompt": "Generate an ESP32 MicroPython or C++ sketch for Wokwi reading MPU6050 IMU and publishing telemetry over MQTT.",
    },
    {
        "id": "robotbenchmark",
        "name": "Robotbenchmark (Webots Cloud)",
        "domains": ["robotics", "ros", "ros2", "navigation", "slam", "lidar", "pid", "arm", "kinematics", "inverted pendulum"],
        "url": "https://robotbenchmark.net",
        "ram_footprint": "0 MB local GPU/RAM (browser WebGL Webots)",
        "why": "Zero-install browser robotics challenges with LIDAR navigation, bipedal walking, and robotic arm manipulation.",
        "starter_prompt": "Write a Python controller using LIDAR ranges and PD heading control to navigate obstacles without collisions.",
    },
    {
        "id": "tinkercad",
        "name": "Autodesk Tinkercad Circuits",
        "domains": ["circuit", "breadboard", "iot", "arduino", "servo", "motor", "relay", "electronics"],
        "url": "https://www.tinkercad.com/circuits",
        "ram_footprint": "0 MB local (browser CAD + Arduino sim)",
        "why": "Visual wiring + live current/voltage probes for motor drivers (L298N), sensors, and servo circuits before soldering.",
        "starter_prompt": "Design an Arduino Uno + L298N differential-drive motor wiring diagram and PWM speed control loop.",
    },
    {
        "id": "colab_mujoco",
        "name": "Google Colab + MuJoCo / Isaac Cloud Notebook",
        "domains": ["rl", "reinforcement", "mujoco", "humanoid", "locomotion", "physics", "robotics", "ml", "ai", "simulation"],
        "url": "https://colab.research.google.com",
        "ram_footprint": "0 MB local VRAM (uses cloud T4/L4 GPU)",
        "why": "Keeps your RTX 3050 6 GB VRAM and 16 GB RAM completely free while training robotics physics rollouts in cloud GPUs.",
        "starter_prompt": "Create a Google Colab MuJoCo Cell running a 3-DOF planar arm inverse-kinematics rollout with matplotlib plots.",
    },
    {
        "id": "foxglove_web",
        "name": "Foxglove Studio Web (ROS2 MCAP Visualizer)",
        "domains": ["ros", "ros2", "urdf", "lidar", "pointcloud", "tf", "telemetry", "robotics", "visualization"],
        "url": "https://app.foxglove.dev",
        "ram_footprint": "Lightweight browser WebGL viewer",
        "why": "Inspect URDF robot models, TF frames, odometry, and point clouds in browser without heavy native Rviz/Gazebo builds.",
        "starter_prompt": "Emit a JSON WebSocket telemetry schema for 2D odometry and IMU frames compatible with Foxglove Studio.",
    },
    {
        "id": "localstack_supabase",
        "name": "Supabase Branch + Postman / Mockoon Cloud Sandbox",
        "domains": ["cloud", "backend", "api", "fastapi", "postgres", "supabase", "microservices", "full-stack", "fullstack"],
        "url": "https://supabase.com/dashboard",
        "ram_footprint": "Cloud-hosted Postgres + Edge Functions",
        "why": "Test real Postgres FTS/RLS policies, WebSockets, and serverless Edge Functions without heavy local Docker Desktop.",
        "starter_prompt": "Write a Supabase PostgreSQL schema with FTS index, RLS policy, and FastAPI sync client.",
    },
    {
        "id": "codespaces_stackblitz",
        "name": "StackBlitz / GitHub Codespaces (WebContainers)",
        "domains": ["web", "react", "next", "vite", "node", "full-stack", "fullstack", "frontend", "typescript"],
        "url": "https://stackblitz.com",
        "ram_footprint": "Runs Node.js in browser WebContainers",
        "why": "Spin up full-stack React + API prototypes in seconds without bloating local RAM or Node caches.",
        "starter_prompt": "Scaffold a WebSocket telemetry dashboard connecting React canvas gauges to FastAPI.",
    },
]


def find_lightweight_simulations(query: str, max_results: int = 3) -> dict[str, Any]:
    """Recommend lightweight browser/cloud simulations instead of heavy local RAM-hogging sims."""
    raw = (query or "").strip()
    low = raw.lower()
    tokens = set(re.findall(r"[a-z0-9]+", low))
    scored: list[tuple[int, dict[str, Any]]] = []
    for item in LIGHTWEIGHT_SIM_CATALOG:
        score = sum(3 if t in item["domains"] else 0 for t in tokens)
        if any(d in low for d in item["domains"]):
            score += 2
        if "wokwi" in low and item["id"] == "wokwi":
            score += 5
        if score == 0 and any(k in low for k in ("simulation", "simulator", "sim", "testbed", "sandbox")):
            score = 1
        scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = [it for sc, it in scored if sc > 0][:max_results]
    if not top:
        top = LIGHTWEIGHT_SIM_CATALOG[:max_results]

    lead = top[0]
    summary = (
        f"To protect your 16 GB RAM and RTX 3050 VRAM from heavy local sims, use {lead['name']} ({lead['url']}) — "
        f"{lead['why']} Starter idea: {lead['starter_prompt']}"
    )
    if len(top) > 1:
        others = ", ".join(f"{it['name']} ({it['url']})" for it in top[1:])
        summary += f" Alternatives: {others}."
    return {
        "ok": True,
        "query": raw,
        "recommendations": top,
        "lightweight_only": True,
        "summary": summary,
    }


def generate_project_quiz(
    topic: str = "",
    num_questions: int = 3,
    use_llm: bool = False,
    rag: SpriteLocalRAG | None = None,
) -> dict[str, Any]:
    """Generate targeted technical quiz questions strictly from project docs/repos (excluding ECE textbooks)."""
    engine = rag or SpriteLocalRAG()
    snippets = engine.sample_project_snippets(topic=topic, limit=4)
    files_used = [s["filename"] for s in snippets]

    if use_llm and snippets:
        try:
            st = probe_ollama(timeout=0.5)
            if st.live and st.selected_model:
                context = "\n\n".join(f"[{s['filename']}]: {s['snippet'][:260]}" for s in snippets[:3])
                raw = call_ollama_fast(
                    [
                        {
                            "role": "system",
                            "content": (
                                "You are Sprite, a robotics and full-stack engineering mentor. "
                                "Create concise spoken technical quiz questions STRICTLY from the provided project code/docs "
                                "(never generic ECE textbook trivia). Return plain JSON list of objects: "
                                "[{\"question\": \"...\", \"answer_hint\": \"...\"}]."
                            ),
                        },
                        {
                            "role": "user",
                            "content": f"Topic focus: {topic or 'robotics & full-stack architecture'}\nGenerate {num_questions} questions from:\n{context}",
                        },
                    ],
                    model=st.selected_model,
                    temperature=0.25,
                    timeout=10.0,
                )
                m = re.search(r"\[[\s\S]*\]", raw)
                if m:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed, list) and parsed:
                        qs = [q for q in parsed[:num_questions] if isinstance(q, dict) and q.get("question")]
                        if qs:
                            spoken = "Here is a quick project quiz from your workspace: " + " ".join(
                                f"Question {idx + 1}: {q['question']}" for idx, q in enumerate(qs)
                            )
                            return {
                                "ok": True,
                                "topic": topic or "workspace_projects",
                                "sources": files_used,
                                "questions": qs,
                                "summary": spoken,
                            }
        except Exception:
            pass

    # Deterministic project-specific fallback grounded in indexed workspace modules
    bank: list[dict[str, str]] = [
        {
            "question": "In a hybrid SQLite FTS5 plus Supabase sync pipeline, why do we encrypt payloads before upsert and sync asynchronously in a background thread?",
            "answer_hint": "Zero-latency local offline search with zero plaintext cloud leak.",
        },
        {
            "question": "Why does pinning CUDA_VISIBLE_DEVICES=0, OLLAMA_MAX_LOADED_MODELS=1, and num_gpu=99 keep RTX 3050 inference stable on a 16 GB laptop?",
            "answer_hint": "Prevents simultaneous model weights from spilling into system DDR5 RAM.",
        },
        {
            "question": "How does a bounded send-guard stop UI automation loops when dispatching WhatsApp or Gmail messages by voice?",
            "answer_hint": "Tracks active confirmation/sent state and enforces single-attempt exit rather than re-opening on retry.",
        },
        {
            "question": "In a voice-first robotics or desktop assistant, how does RMS/VAD barge-in improve turn latency during Edge-TTS playback?",
            "answer_hint": "Speech onset halts mixer output immediately and flips back to STT capture.",
        },
    ]
    if topic.strip() and snippets:
        fn = snippets[0]["filename"]
        bank[0] = {
            "question": f"Looking at {fn}, how does its design isolate failure modes and keep local execution responsive for '{topic.strip()}'?",
            "answer_hint": f"Inspect timeout/fallback paths and hardware bounds in {fn}.",
        }
    selected = bank[: max(1, min(num_questions, len(bank)))]
    spoken = "Project quiz based on your codebase: " + " ".join(
        f"Question {i + 1}: {q['question']}" for i, q in enumerate(selected)
    )
    return {
        "ok": True,
        "topic": topic or "robotics_fullstack",
        "sources": files_used,
        "questions": selected,
        "summary": spoken,
    }
