"""Sprite Screen Vision: In-memory capture (mss + Pillow) routed through SpriteBrain."""

from __future__ import annotations

import base64
import ctypes
from dataclasses import dataclass
import io
import time
from typing import Any

import mss
from PIL import Image, ImageGrab

from sprite_brain import OLLAMA_ROOT, SpriteBrain, call_ollama_fast, probe_ollama


VISION_MODEL = "qwen2.5vl:3b"
_SPRITE_HUD_TITLES = ("SPRITE AI OS", "SPRITE HOLOGRAPHIC HUD", "SPRITE OVERLAY")


def _hide_sprite_hud_temporarily() -> list[int]:
    """Minimize visible Sprite HUD/Overlay windows briefly so screen captures show user's underlying app."""
    hidden: list[int] = []
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            ln = user32.GetWindowTextLengthW(hwnd)
            if ln <= 0:
                return True
            buf = ctypes.create_unicode_buffer(ln + 1)
            user32.GetWindowTextW(hwnd, buf, ln + 1)
            title = str(buf.value or "").upper()
            if any(marker in title for marker in _SPRITE_HUD_TITLES):
                user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                hidden.append(int(hwnd))
            return True

        user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        if hidden:
            time.sleep(0.14)
    except Exception:
        pass
    return hidden


def _restore_sprite_hud(hwnds: list[int]) -> None:
    if not hwnds:
        return
    try:
        user32 = ctypes.windll.user32
        for hwnd in hwnds:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    except Exception:
        pass


@dataclass
class SpriteCaptureResult:
    width: int
    height: int
    jpeg_bytes: int
    base64_jpeg: str


def encode_image_to_base64(img: Image.Image, max_width: int = 1280, quality: int = 82) -> SpriteCaptureResult:
    """Resize a PIL Image to max_width and encode it in memory as JPEG Base64."""
    if img.mode != "RGB":
        img = img.convert("RGB")
    if img.width > max_width:
        ratio = max_width / float(img.width)
        new_height = max(1, int(img.height * ratio))
        img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    raw = buf.getvalue()
    return SpriteCaptureResult(
        width=img.width,
        height=img.height,
        jpeg_bytes=len(raw),
        base64_jpeg=base64.b64encode(raw).decode("ascii"),
    )


def capture_screen_base64(
    max_width: int = 1280,
    monitor_index: int = 1,
    quality: int = 82,
    hide_hud: bool = True,
) -> SpriteCaptureResult:
    """Capture the active Windows monitor in memory via mss (hiding Sprite HUD temporarily so underlying apps render cleanly)."""
    img: Image.Image | None = None
    mss_err: Exception | None = None
    hidden_hwnds = _hide_sprite_hud_temporarily() if hide_hud else []
    try:
        try:
            with mss.mss() as sct:
                monitors = sct.monitors
                idx = monitor_index if 0 <= monitor_index < len(monitors) else (1 if len(monitors) > 1 else 0)
                raw = sct.grab(monitors[idx])
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception as exc:
            mss_err = exc

        if img is None:
            try:
                img = ImageGrab.grab()
            except Exception as grab_err:
                raise RuntimeError(
                    f"Windows display capture unavailable (screen locked or non-interactive session): "
                    f"mss={mss_err}; ImageGrab={grab_err}"
                ) from grab_err
    finally:
        _restore_sprite_hud(hidden_hwnds)

    return encode_image_to_base64(img, max_width=max_width, quality=quality)


def analyze_screen_with_capture(
    question: str = "Briefly describe what is on my screen and spot any key details or errors.",
    prefer: str = "local",
    model_override: str | None = None,
    max_width: int = 1280,
) -> dict[str, Any]:
    """Capture active screen in memory, inspect via qwen2.5vl:3b / sprite-fast, and return image + description."""
    active_win = ""
    try:
        from sprite_copilot import COPILOT

        active_win = COPILOT.poll_once()
    except Exception:
        pass

    try:
        capture = capture_screen_base64(max_width=max_width, hide_hud=True)
    except Exception as exc:
        return {
            "ok": False,
            "description": f"Couldn't peek at your screen right now: {exc}",
            "screenshot_b64": "",
            "width": 0,
            "height": 0,
            "provider": "none",
        }

    sys_prompt = (
        "You are Sprite, a nimble, warm female assistant looking at the user's Windows screen. "
        "Identify the active application or website, visible text, code, or errors clearly in 1-3 crisp spoken sentences without markdown."
    )
    user_q = f"{question}\nActive background window title: {active_win}" if active_win else question
    ollama = probe_ollama(timeout=1.0)
    if ollama.live and prefer in ("auto", "local", "ollama") and not model_override:
        models = ollama.models or []
        chosen = VISION_MODEL if any(m.startswith("qwen2.5vl:3b") for m in models) else None
        if chosen is None:
            chosen = "sprite-fast:latest" if any(m.startswith("sprite-fast") for m in models) else ollama.selected_model
        if chosen:
            try:
                reply = call_ollama_fast(
                    [{"role": "system", "content": f"/no_think\n{sys_prompt}"}, {"role": "user", "content": user_q}],
                    model=chosen,
                    images=[capture.base64_jpeg],
                    temperature=0.15,
                    timeout=35.0,
                )
                if reply:
                    try:
                        from sprite_entity_memory import ENTITY_MEMORY

                        ENTITY_MEMORY.auto_memorize_turn("screen vision", reply, visual_context=reply, write_memory_md=False)
                    except Exception:
                        pass
                    return {
                        "ok": True,
                        "description": reply,
                        "screenshot_b64": capture.base64_jpeg,
                        "width": capture.width,
                        "height": capture.height,
                        "provider": f"ollama:{chosen}",
                    }
            except Exception:
                pass

    brain = SpriteBrain(prefer=prefer, model_override=model_override)
    try:
        reply, model_tag = brain.vision_chat(
            system_prompt=sys_prompt,
            user_prompt=user_q,
            base64_jpeg=capture.base64_jpeg,
        )
        return {
            "ok": True,
            "description": reply,
            "screenshot_b64": capture.base64_jpeg,
            "width": capture.width,
            "height": capture.height,
            "provider": model_tag,
        }
    except Exception as exc:
        return {
            "ok": False,
            "description": f"Snapped screen ({capture.width}x{capture.height}, {capture.jpeg_bytes // 1024} KB), but vision call failed: {exc}",
            "screenshot_b64": capture.base64_jpeg,
            "width": capture.width,
            "height": capture.height,
            "provider": "error",
        }


def analyze_screen(
    question: str = "Briefly describe what is on my screen and spot any key details or errors.",
    prefer: str = "auto",
    model_override: str | None = None,
    max_width: int = 1280,
) -> str:
    """Capture the active screen in memory and inspect it using Sprite's hybrid vision router."""
    res = analyze_screen_with_capture(
        question=question,
        prefer=prefer,
        model_override=model_override,
        max_width=max_width,
    )
    return str(res.get("description") or "")
