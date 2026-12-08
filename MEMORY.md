# Sprite Persistent Memory (`MEMORY.md`)

## Environment & Hardware
- **Workspace:** `C:\SpriteAssistant`
- **Desktop Launcher:** `C:\Users\sekha\OneDrive\Documents\Desktop\Start_Sprite.vbs` (silent `pythonw.exe` launch, zero terminal popup)
- **GPU / RAM:** NVIDIA GeForce RTX 3050 6 GB Laptop GPU (6,144 MiB VRAM), ~16 GB RAM
- **Local Fast Model:** `sprite-fast` (`qwen3.5:4b`, non-thinking preset, `num_ctx: 16384`, `num_predict: 512`)

## User Preferences
- **Preferred Languages:** Indian English (`en-IN`), Tenglish / Telugu (`te-IN`), Tamil (`ta-IN`), Malayalam (`ml-IN`), Kannada (`kn-IN`)
- **UI URL:** `http://127.0.0.1:8765` (Sprite Studio HUD)

## Learned Notes
- Use `C:\SpriteAssistant\.venv\Scripts\python.exe -m pip` instead of `.venv\Scripts\pip.exe` on this system (Windows Application Control).
- `pandas` C-extensions may be blocked by Application Control; `sprite_ml_tools.py` includes a zero-dependency stdlib CSV/ML engine.
