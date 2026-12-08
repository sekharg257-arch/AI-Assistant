"""Project Sprite System Tray Daemon — Close-Safe Dell G15 Orange Core Icon & Menu."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import threading
import time
import urllib.request
from typing import Any, Callable

from PIL import Image, ImageDraw
import pystray


BASE_DIR = Path(__file__).resolve().parent
TRAY_PID_PATH = BASE_DIR / "sprite_tray.pid"
HUD_URL = "http://127.0.0.1:8765"
ACCENT_HEX = "#ff5500"

MENU_LABELS: tuple[str, ...] = (
    "Open Full App",
    "Toggle Overlay Pill",
    "Look at Screen (Ctrl+Alt+S)",
    "Toggle Wake Word / Mic (Ctrl+Alt+J)",
    "Run Doctor",
    "Quit Sprite Completely",
)


def create_sprite_tray_image(size: int = 64) -> Image.Image:
    """Render a glowing Dell G15 Orange (#ff5500) Wave-Core badge for Windows System Tray."""
    img = Image.new("RGBA", (size, size), (7, 8, 11, 0))
    draw = ImageDraw.Draw(img)

    # Obsidian base + double concentric thermal-orange wave rings
    cx = size // 2
    draw.ellipse((2, 2, size - 3, size - 3), fill=(7, 8, 11, 255), outline=(255, 85, 0, 240), width=3)
    draw.ellipse((10, 10, size - 11, size - 11), fill=(15, 17, 23, 255), outline=(255, 140, 0, 180), width=2)
    draw.ellipse((20, 20, size - 21, size - 21), fill=(255, 85, 0, 255), outline=(255, 190, 120, 255), width=2)
    draw.ellipse((cx - 5, cx - 5, cx + 5, cx + 5), fill=(255, 236, 214, 255))
    return img


def _post_api(path: str, payload: dict[str, Any] | None = None, timeout: float = 4.0) -> dict[str, Any]:
    try:
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            f"{HUD_URL}{path}",
            data=data,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class SpriteTrayDaemon:
    """Close-safe Windows System Tray daemon keeping Sprite wake word, hotkeys & timers alive."""

    def __init__(
        self,
        on_open_app: Callable[[], Any] | None = None,
        on_toggle_overlay: Callable[[], Any] | None = None,
        on_look_screen: Callable[[], Any] | None = None,
        on_toggle_mic: Callable[[], Any] | None = None,
        on_run_doctor: Callable[[], Any] | None = None,
        on_quit: Callable[[], Any] | None = None,
    ) -> None:
        self.callbacks = {
            "open_app": on_open_app or (lambda: _post_api("/api/app/open", {"focus": True})),
            "toggle_overlay": on_toggle_overlay or (lambda: _post_api("/api/overlay", {"action": "toggle"})),
            "look_screen": on_look_screen or (lambda: _post_api("/api/what_i_see", {"mode": "screen", "speak": True}, timeout=25.0)),
            "toggle_mic": on_toggle_mic or (lambda: _post_api("/api/mic_toggle", {})),
            "run_doctor": on_run_doctor or (lambda: _post_api("/api/doctor", {}, timeout=12.0)),
            "quit": on_quit or (lambda: _post_api("/api/shutdown", {})),
        }
        self._icon: pystray.Icon | None = None
        self._thread: threading.Thread | None = None
        self._running = False

    def _spawn(self, key: str) -> None:
        fn = self.callbacks.get(key)
        if fn:
            threading.Thread(target=fn, daemon=True, name=f"SpriteTray_{key}").start()

    def _quit_action(self, icon: Any = None, _item: Any = None) -> None:
        self._running = False
        try:
            self.callbacks["quit"]()
        except Exception:
            pass
        try:
            if icon is not None:
                icon.stop()
            elif self._icon is not None:
                self._icon.stop()
        except Exception:
            pass

    def build_menu_items(self) -> list[pystray.MenuItem]:
        return [
            pystray.MenuItem(MENU_LABELS[0], lambda _icon, _item: self._spawn("open_app"), default=True),
            pystray.MenuItem(MENU_LABELS[1], lambda _icon, _item: self._spawn("toggle_overlay")),
            pystray.MenuItem(MENU_LABELS[2], lambda _icon, _item: self._spawn("look_screen")),
            pystray.MenuItem(MENU_LABELS[3], lambda _icon, _item: self._spawn("toggle_mic")),
            pystray.MenuItem(MENU_LABELS[4], lambda _icon, _item: self._spawn("run_doctor")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(MENU_LABELS[5], self._quit_action),
        ]

    def build_icon(self) -> pystray.Icon:
        image = create_sprite_tray_image(64)
        menu = pystray.Menu(*self.build_menu_items())
        return pystray.Icon(name="SpriteAIOS", icon=image, title="Sprite AI OS (Always-On)", menu=menu)

    def run_blocking(self) -> None:
        self._running = True
        TRAY_PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
        try:
            self._icon = self.build_icon()
            self._icon.run()
        finally:
            self._running = False
            TRAY_PID_PATH.unlink(missing_ok=True)

    def start_background(self) -> threading.Thread:
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._thread = threading.Thread(target=self.run_blocking, daemon=True, name="SpriteSystemTray")
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._running = False
        try:
            if self._icon is not None:
                self._icon.stop()
        except Exception:
            pass
        TRAY_PID_PATH.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sprite System Tray Daemon")
    parser.add_argument("--dry-run", action="store_true", help="Inspect tray icon & menu configuration without showing")
    args = parser.parse_args()

    tray = SpriteTrayDaemon()
    if args.dry_run:
        items = tray.build_menu_items()
        labels = [getattr(it, "text", "") for it in items if getattr(it, "text", "") and getattr(it, "text", "") != "- - - -"]
        img = create_sprite_tray_image(64)
        print(
            json.dumps(
                {
                    "ok": True,
                    "icon_size": list(img.size),
                    "accent_hex": ACCENT_HEX,
                    "menu_items": labels,
                }
            )
        )
        return 0

    tray.run_blocking()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
