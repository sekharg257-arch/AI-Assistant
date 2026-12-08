"""Sprite See-and-Act Desktop Takeover Engine.

Captures the active Windows display in RAM (mss + Pillow, max width 1280px JPEG Base64),
routes through Sprite's Hybrid AI Router (Gemini -> fast non-thinking Ollama -> LM Studio)
for a strict JSON plan of normalized (0-1000) GUI/system actions, executes safely
with pyautogui (FAILSAFE=True), and re-verifies multi-step tasks.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from typing import Any, Callable

from sprite_brain import SpriteBrain
from sprite_navigator import SpriteNavigator
from sprite_vision import capture_screen_base64

try:
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08
except Exception:  # pragma: no cover
    pyautogui = None

try:
    import pyperclip
except Exception:  # pragma: no cover
    pyperclip = None


TAKEOVER_SYSTEM_PROMPT = """You are Sprite, an autonomous Windows 11 GUI & desktop control agent.
You will receive a 1280px-wide screenshot of the user's screen and a task or question.
Respond ONLY with a valid JSON object (no markdown fences) matching this exact schema:
{
  "speech": "Concise 1-2 sentence spoken response for the user (no markdown).",
  "actions": [
    {"type": "click", "x": 500, "y": 300},
    {"type": "double_click", "x": 500, "y": 300},
    {"type": "right_click", "x": 500, "y": 300},
    {"type": "type_text", "text": "hello", "press_enter": true},
    {"type": "hotkey", "keys": ["ctrl", "l"]},
    {"type": "scroll", "direction": "down", "amount": 400},
    {"type": "open_app", "app": "chrome"},
    {"type": "open_url", "url": "https://www.youtube.com"},
    {"type": "run_powershell", "command": "Get-ChildItem"},
    {"type": "done"}
  ]
}
Rules:
- Coordinates x and y MUST be normalized integers from 0 to 1000 relative to the screenshot (0,0 = top-left; 1000,1000 = bottom-right).
- If only answering a question ("what's on screen", "read this error"), return {"speech": "...", "actions": [{"type": "done"}]}.
- Include {"type": "done"} as the last action once the goal is complete.
"""


def get_screen_size() -> tuple[int, int]:
    if pyautogui is not None:
        try:
            sz = pyautogui.size()
            return int(sz.width), int(sz.height)
        except Exception:
            pass
    return 1920, 1080


def scale_normalized_coords(nx: float, ny: float, screen_w: int, screen_h: int) -> tuple[int, int]:
    clamped_x = max(0.0, min(1000.0, float(nx)))
    clamped_y = max(0.0, min(1000.0, float(ny)))
    px = max(1, min(screen_w - 2, int(round((clamped_x / 1000.0) * screen_w))))
    py = max(1, min(screen_h - 2, int(round((clamped_y / 1000.0) * screen_h))))
    return px, py


def parse_action_plan(raw_text: str) -> dict[str, Any]:
    candidate = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", candidate)
    if fence:
        candidate = fence.group(1).strip()
    elif not candidate.startswith("{"):
        brace = re.search(r"(\{[\s\S]*\})", candidate)
        if brace:
            candidate = brace.group(1)

    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return {
                "speech": str(parsed.get("speech") or "").strip(),
                "actions": parsed.get("actions") if isinstance(parsed.get("actions"), list) else [],
            }
    except json.JSONDecodeError:
        pass
    return {"speech": raw_text.strip(), "actions": [{"type": "done"}]}


def execute_single_action(
    action: dict[str, Any],
    navigator: SpriteNavigator | None = None,
    dry_run: bool = False,
) -> tuple[str, bool]:
    act_type = str(action.get("type") or action.get("action") or "").strip().lower()
    if not act_type or act_type == "done":
        return "done", True

    if dry_run:
        return f"[dry-run] {act_type}: {action}", False

    nav = navigator or SpriteNavigator()
    screen_w, screen_h = get_screen_size()

    if act_type in ("click", "double_click", "right_click"):
        if pyautogui is None:
            raise RuntimeError("pyautogui is unavailable.")
        px, py = scale_normalized_coords(action.get("x", 500), action.get("y", 500), screen_w, screen_h)
        if act_type == "double_click":
            pyautogui.doubleClick(px, py)
            return f"Double-clicked ({px}, {py})", False
        if act_type == "right_click":
            pyautogui.rightClick(px, py)
            return f"Right-clicked ({px}, {py})", False
        button = str(action.get("button", "left"))
        pyautogui.click(px, py, button=button)
        return f"Clicked {button} at ({px}, {py})", False

    if act_type == "type_text":
        if pyautogui is None:
            raise RuntimeError("pyautogui is unavailable.")
        text = str(action.get("text", ""))
        if pyperclip is not None and (any(ord(c) > 127 for c in text) or "\n" in text):
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
        else:
            pyautogui.write(text, interval=0.01)
        if action.get("press_enter"):
            pyautogui.press("enter")
        return f"Typed text ({len(text)} chars)", False

    if act_type == "hotkey":
        if pyautogui is None:
            raise RuntimeError("pyautogui is unavailable.")
        keys = [str(k).strip().lower() for k in action.get("keys", []) if str(k).strip()]
        if keys:
            pyautogui.hotkey(*keys)
        return f"Pressed hotkey {'+'.join(keys)}", False

    if act_type == "scroll":
        if pyautogui is None:
            raise RuntimeError("pyautogui is unavailable.")
        direction = str(action.get("direction", "down")).lower()
        amount = abs(int(action.get("amount", 400)))
        pyautogui.scroll(-amount if direction == "down" else amount)
        return f"Scrolled {direction} ({amount})", False

    if act_type == "open_app":
        msg = nav.open_app(str(action.get("app", "")))
        time.sleep(0.5)
        return msg, False

    if act_type == "open_url":
        msg = nav.open_url(str(action.get("url") or action.get("target") or ""))
        time.sleep(0.5)
        return msg, False

    if act_type == "run_powershell":
        cmd = str(action.get("command", "")).strip()
        if not cmd:
            return "Empty PowerShell command skipped", False
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=30,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return f"PowerShell (exit {proc.returncode}): {out[:200]}", False

    return f"Ignored unsupported action '{act_type}'", False


def see_and_act(
    goal: str,
    max_steps: int = 3,
    prefer: str = "local",
    model_override: str | None = None,
    dry_run: bool = False,
    speak_cb: Callable[[str], None] | None = None,
    stop_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Capture screen -> plan via local sprite-fast vision -> execute safely -> re-verify."""
    brain = SpriteBrain(prefer=prefer, model_override=model_override)
    navigator = SpriteNavigator()
    executed_logs: list[str] = []
    targets: list[dict[str, Any]] = []
    final_speech = ""
    steps_run = 0
    last_b64 = ""
    used_model = ""

    for step_idx in range(max(1, max_steps)):
        if stop_check and stop_check():
            return {
                "ok": False,
                "speech": "Takeover stopped.",
                "executed": executed_logs,
                "steps_run": steps_run,
                "screenshot_b64": last_b64,
            }

        steps_run = step_idx + 1
        try:
            capture = capture_screen_base64(max_width=1280)
            last_b64 = capture.base64_jpeg
        except Exception as exc:
            err = f"Screen capture failed: {exc}"
            if speak_cb:
                speak_cb(err)
            return {
                "ok": False,
                "speech": err,
                "executed": executed_logs,
                "steps_run": steps_run,
                "screenshot_b64": last_b64,
            }

        prompt_text = f"User goal: {goal}"
        if executed_logs:
            prompt_text += f"\nPrevious actions executed: {executed_logs}\nVerify the screen and continue or return done."

        try:
            raw_reply, used_model = brain.vision_chat(
                system_prompt=TAKEOVER_SYSTEM_PROMPT,
                user_prompt=prompt_text,
                base64_jpeg=capture.base64_jpeg,
            )
        except Exception as exc:
            err = f"Vision request failed: {exc}"
            if speak_cb:
                speak_cb(err)
            return {
                "ok": False,
                "speech": err,
                "executed": executed_logs,
                "steps_run": steps_run,
                "screenshot_b64": last_b64,
            }

        plan = parse_action_plan(raw_reply)
        final_speech = plan["speech"] or final_speech
        saw_done = False

        for act in plan["actions"]:
            if stop_check and stop_check():
                executed_logs.append("Stopped by user.")
                saw_done = True
                break
            if not isinstance(act, dict):
                continue
            if "x" in act and "y" in act:
                sw, sh = get_screen_size()
                px, py = scale_normalized_coords(act["x"], act["y"], sw, sh)
                targets.append({"type": act.get("type", "click"), "nx": act["x"], "ny": act["y"], "px": px, "py": py})
            log_line, is_done = execute_single_action(act, navigator=navigator, dry_run=dry_run)
            executed_logs.append(log_line)
            if is_done:
                saw_done = True
                break

        if saw_done or not plan["actions"]:
            break
        time.sleep(0.5)

    if final_speech and speak_cb:
        speak_cb(final_speech)
    return {
        "ok": True,
        "speech": final_speech or "Done.",
        "executed": executed_logs,
        "targets": targets,
        "steps_run": steps_run,
        "model": used_model,
        "screenshot_b64": last_b64,
    }
