"""Sprite Live Webcam Capture & Vision Engine (Multi-Backend OpenCV + Pillow -> qwen2.5vl:3b / sprite-fast)."""

from __future__ import annotations

import base64
import io
import threading
import time
from typing import Any
import winreg

import cv2
import numpy as np
from PIL import Image
import requests

from sprite_brain import OLLAMA_ROOT, SpriteBrain, probe_ollama
from sprite_entity_memory import ENTITY_MEMORY


CAMERA_VISION_MODEL = "qwen2.5vl:3b"
DEFAULT_CAMERA_PROMPT = "Describe what you see through the camera clearly and concisely."
CAMERA_PRIVACY_MSG = "Windows Camera privacy toggle is blocking desktop apps — open ms-settings:privacy-webcam"
_CAMERA_LOCK = threading.Lock()
_BACKENDS: list[tuple[int, str]] = [
    (cv2.CAP_DSHOW, "DSHOW"),
    (cv2.CAP_MSMF, "MSMF"),
    (cv2.CAP_ANY, "ANY"),
]


def _is_windows_camera_blocked() -> bool:
    """Inspect Windows HKCU ConsentStore webcam registry flags to spot privacy lockouts."""
    paths = (
        r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam",
        r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam\NonPackaged",
    )
    for sub in paths:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as key:
                val, _ = winreg.QueryValueEx(key, "Value")
                if str(val).strip().lower() == "deny":
                    return True
        except OSError:
            continue
    return False


def _configure_capture(cap: cv2.VideoCapture) -> None:
    """Request MJPG 1280x720 when supported by driver; ignore unsupported properties safely."""
    try:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    except Exception:
        pass
    try:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    except Exception:
        pass


def _is_valid_non_black(ret: bool, frame: Any) -> bool:
    return bool(ret and frame is not None and getattr(frame, "size", 0) > 0 and bool(np.any(frame)))


def probe_camera(device_index: int = 0) -> bool:
    """Probe camera indices (0, 1, 2) across DSHOW / MSMF / ANY for an accessible webcam."""
    if _is_windows_camera_blocked():
        return False
    indices = [device_index] + [i for i in (0, 1, 2) if i != device_index]
    with _CAMERA_LOCK:
        for idx in indices:
            for backend, _name in _BACKENDS:
                cap = None
                try:
                    cap = cv2.VideoCapture(idx, backend)
                    if cap and cap.isOpened():
                        ret, frame = cap.read()
                        if _is_valid_non_black(ret, frame):
                            return True
                except Exception:
                    continue
                finally:
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass
    return False


def capture_camera_frame(device_index: int = 0, max_width: int = 1280) -> tuple[bytes, str, int, int]:
    """Probe (0, 1, 2) x (DSHOW, MSMF, ANY), warm 4 frames, encode JPEG in RAM, and release immediately."""
    if _is_windows_camera_blocked():
        raise RuntimeError(CAMERA_PRIVACY_MSG)

    indices = [device_index] + [i for i in (0, 1, 2) if i != device_index]
    last_err = "No responsive camera index/backend returned a non-black frame."
    with _CAMERA_LOCK:
        for idx in indices:
            for backend, bname in _BACKENDS:
                cap = None
                try:
                    cap = cv2.VideoCapture(idx, backend)
                    if not cap or not cap.isOpened():
                        last_err = f"Index {idx} ({bname}) failed to open."
                        continue
                    _configure_capture(cap)

                    # Warm up 4 frames so Windows webcam auto-exposure settles cleanly
                    frame = None
                    for _ in range(4):
                        ret, cand = cap.read()
                        if _is_valid_non_black(ret, cand):
                            frame = cand
                        time.sleep(0.03)

                    ret_final, final_frame = cap.read()
                    if _is_valid_non_black(ret_final, final_frame):
                        frame = final_frame

                    if frame is None or not _is_valid_non_black(True, frame):
                        last_err = f"Index {idx} ({bname}) returned only blank/black frames."
                        continue

                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    img = Image.fromarray(rgb)
                    if img.width > max_width:
                        ratio = max_width / float(img.width)
                        img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)

                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=85, optimize=True)
                    jpeg_bytes = buf.getvalue()
                    b64_str = base64.b64encode(jpeg_bytes).decode("ascii")
                    return jpeg_bytes, b64_str, img.width, img.height
                except Exception as exc:
                    last_err = f"Index {idx} ({bname}) error: {exc}"
                    continue
                finally:
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass

    if _is_windows_camera_blocked():
        raise RuntimeError(CAMERA_PRIVACY_MSG)
    raise RuntimeError(
        f"Webcam unavailable ({last_err}). If Windows blocks desktop camera access, open ms-settings:privacy-webcam."
    )


def _call_ollama_camera(base64_img: str, prompt: str, model: str, timeout: float = 35.0) -> str:
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "/no_think\n"
                    "You are Sprite, a nimble, warm female assistant looking through the user's webcam. "
                    "Answer in 1-3 clear spoken sentences with zero markdown."
                ),
            },
            {
                "role": "user",
                "content": prompt,
                "images": [base64_img],
            },
        ],
        "stream": False,
        "think": False,
        "keep_alive": "3m",
        "options": {
            "num_gpu": 99,
            "num_ctx": 8192,
            "low_vram": False,
            "num_predict": 256,
            "temperature": 0.2,
        },
    }
    resp = requests.post(f"{OLLAMA_ROOT}/api/chat", json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    return (data.get("message", {}).get("content") or "").strip()


def analyze_camera_view(
    prompt: str = DEFAULT_CAMERA_PROMPT,
    device_index: int = 0,
    active_language: str = "en",
) -> dict[str, Any]:
    """Capture webcam frame, match enrolled faces/entities locally (< 80ms), analyze via qwen2.5vl:3b/sprite-fast, and memorize."""
    started = time.perf_counter()
    clean_prompt = prompt.strip() or DEFAULT_CAMERA_PROMPT
    try:
        raw_bytes, b64_img, _w, _h = capture_camera_frame(device_index=device_index)
    except Exception as exc:
        return {
            "ok": False,
            "description": str(exc),
            "image_b64": "",
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
            "provider": "none",
            "matched_entities": [],
            "faces_detected": 0,
        }

    # Local < 80ms OpenCV Haar cascade + visual signature recognition
    vis_match: dict[str, Any] = {"faces_detected": 0, "matches": [], "latency_ms": 0.0}
    try:
        bgr = cv2.imdecode(np.frombuffer(raw_bytes, np.uint8), cv2.IMREAD_COLOR)
        if bgr is not None:
            vis_match = ENTITY_MEMORY.match_visual_entities(bgr)
    except Exception:
        pass

    matched = vis_match.get("matches") or []
    rec_prefix = ""
    vision_prompt = clean_prompt
    if matched:
        names = ", ".join(f"{m['name']} ({m['category']})" for m in matched[:3])
        vision_prompt = f"{clean_prompt}\nKnown recognized identities/objects in frame: {names}."
        top = matched[0]
        rec_prefix = f"I recognize {top['name']} ({top['category']}). "

    def _finalize(desc_text: str, prov_label: str) -> dict[str, Any]:
        spoken = desc_text.strip()
        if rec_prefix and matched and matched[0]["name"].lower() not in spoken.lower():
            spoken = rec_prefix + spoken
        try:
            ENTITY_MEMORY.auto_memorize_turn("camera vision", spoken, visual_context=spoken)
        except Exception:
            pass
        return {
            "ok": True,
            "description": spoken,
            "image_b64": b64_img,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
            "provider": prov_label,
            "matched_entities": matched,
            "faces_detected": int(vis_match.get("faces_detected", 0)),
        }

    ollama = probe_ollama(timeout=1.0)
    if ollama.live:
        models = ollama.models or []
        chosen = CAMERA_VISION_MODEL if any(m.startswith("qwen2.5vl:3b") for m in models) else None
        if chosen is None:
            chosen = "sprite-fast:latest" if any(m.startswith("sprite-fast") for m in models) else ollama.selected_model
        if chosen:
            try:
                desc = _call_ollama_camera(b64_img, vision_prompt, model=chosen)
                if desc:
                    return _finalize(desc, f"ollama:{chosen}")
            except Exception:
                pass

    brain = SpriteBrain(prefer="auto", active_language=active_language)
    try:
        desc, prov_tag = brain.vision_chat(
            system_prompt=(
                "You are Sprite, a nimble, warm female assistant looking through the user's webcam. "
                "Answer in 1-3 crisp spoken sentences without markdown."
            ),
            user_prompt=vision_prompt,
            base64_jpeg=b64_img,
        )
        return _finalize(desc, prov_tag)
    except Exception as exc:
        return {
            "ok": bool(matched),
            "description": (rec_prefix + f"Captured frame (faces={vis_match.get('faces_detected', 0)}), vision error: {exc}").strip(),
            "image_b64": b64_img,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
            "provider": "local_opencv" if matched else "error",
            "matched_entities": matched,
            "faces_detected": int(vis_match.get("faces_detected", 0)),
        }
