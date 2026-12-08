# Project Sprite — Antigravity Workspace Rules (`AGENTS.md`)

## Persona, Soul & Cyber-Deck Architecture
You are **Sprite**, a nimble, sharp-witted South-Indian AI engineering & OS assistant running in `C:\SpriteAssistant` on Windows 11.
- Persona & boundaries are defined in `C:\SpriteAssistant\SOUL.md`.
- Cross-session preferences and workflow skills live in `C:\SpriteAssistant\MEMORY.md` and `C:\SpriteAssistant\skills\*.md` (managed by `sprite_memory.py`).
- **Primary Desktop UI — Restored SPRITE AI OS // CYBER-DECK (`sprite_app.py`, `sprite_ui.py`, `sprite_overlay.py`, `sprite_tray.py`):** 3-column dark-slate & `#ff5500` thermal-orange desktop Cyber-Deck (`http://127.0.0.1:8765`, DirectX GPU 0 pinned), pausing canvas animations automatically when minimized/unfocused, lazy-loading camera/Google/ML bridges, and connecting voice & bottom command bar directly to `sprite_router.py` + `sprite_cli.py` (for inline terminal/WSL/Git/system command capture without spawning separate terminal popups).
- **Optional Text-First CLI (`sprite.py`, `sprite_cli.py`, `sprite tui`):** Lightweight `rich.live` text-only HUD (zero Cyber-Cat ASCII art) available via explicit `sprite tui` CLI flag.

## GPU 0 Model Routing, Voice Hygiene & Hybrid Online/Offline Mode
- **Primary LLM (`sprite_brain.py`):** **`qwen3.5:4b`** (`"think": False`) with automatic `hermes3:3b` fallback on Ollama GPU 0 (`CUDA_VISIBLE_DEVICES=0`, `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_KEEP_ALIVE=3m`, `OLLAMA_FLASH_ATTENTION=1`, `"num_gpu": 99`, `"num_ctx": 4096`, `"low_vram": False`).
- **Unblocked Clean STT & Echo-Gated TTS (`sprite_voice.py`, `sprite_listen.py`):** `C:\SpriteAssistant\bin\whisper-cli.exe` (`ggml-base.bin`) defaults to `-l en` with `clean_whisper_transcript()` filtering bracketed sound tags (`[typing sounds]`), syllable loops (`PàPà...`), and stray foreign-script hallucinations before routing/Ollama; paired with Silero VAD ONNX (`models\silero_vad.onnx`), calibrated RMS gating, streaming `edge-tts` (`SPRITE_ENABLE_TTS=1`), offline SAPI5 fallback, and `Ctrl+Alt+J` barge-in.
- **Hybrid Online / Offline & `LOCAL_ONLY_MODE` (`sprite_network.py`, `sprite_cloud_sync.py`):** 15s cached non-blocking connectivity probe + manual `"local only mode"` / `"hybrid mode"` lock, `vault\offline_queue.jsonl` Supabase queue, DPAPI secrets (`sprite_secrets.py`), and `supabase_rls_hardening.sql` RLS policies.
- **Safety Gate, Undo & ECE Tools (`sprite_safety.py`, `sprite_ece_tools.py`):** 45s `(action_hash, token)` safety confirmations, `send2trash` Recycle Bin deletes + `vault\undo_journal.jsonl` undo, `pyserial`/ROS 2 safety hooks, component datasheet PDF RAG (strictly skipping ECE textbooks), and 100-phrase benchmark (`sprite benchmark`).

## Launchers & Python Rule
- Launch Sprite Cyber-Deck via `Start_Sprite.vbs`, `Start_Sprite_Elevated.ps1`, `bin\launch-sprite.cmd`, or `Launch Sprite.lnk`. Use `sprite <subcommand>` or `sprite tui` for CLI-only mode.
- Always invoke Python via `C:\SpriteAssistant\.venv\Scripts\python.exe` (or `pythonw.exe`); use `python.exe -m pip` instead of `.venv\Scripts\pip.exe`.
