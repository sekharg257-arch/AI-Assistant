"""Project Sprite Terminal Entrypoint (`sprite <command>` / hands-free `sprite listen`)."""

from __future__ import annotations

import os
import sys

# Enforce headless GPU 0 terminal runtime on direct execution
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "0")
os.environ.setdefault("OLLAMA_MAX_LOADED_MODELS", "1")
os.environ.setdefault("OLLAMA_NUM_PARALLEL", "1")
os.environ.setdefault("OLLAMA_FLASH_ATTENTION", "1")
os.environ.setdefault("OLLAMA_KEEP_ALIVE", "2m")
os.environ.setdefault("SPRITE_ENABLE_TTS", "1")

from sprite_cli import main


if __name__ == "__main__":
    raise SystemExit(main())
