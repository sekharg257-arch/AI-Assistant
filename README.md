# Project Sprite (`C:\SpriteAssistant`)

Multilingual South-Indian & Indian English Windows 11 AI assistant tuned for an **NVIDIA GeForce RTX 3050 Laptop GPU (6 GB VRAM)** and **16 GB RAM**.

## Highlights

- **5-Language Female Voice Engine ([sprite_voice.py](sprite_voice.py)):** Zero-VRAM priority chain: Sarvam AI Bulbul (`SARVAM_API_KEY`) -> ElevenLabs (`ELEVENLABS_API_KEY`) -> native `edge-tts` + `pygame.mixer` (`te-IN-ShrutiNeural`, `ta-IN-PallaviNeural`, `ml-IN-SobhanaNeural`, `kn-IN-SapnaNeural`, `en-IN-NeerjaNeural`, `rate="+2%"`, `pitch="+2Hz"`) -> offline SAPI5 female fallback, plus `humanize_for_speech()` and 5-language STT (`en-IN`, `te-IN`, `ta-IN`, `ml-IN`, `kn-IN`).
- **See-and-Act GUI Takeover ([sprite_vision_act.py](sprite_vision_act.py)):** In-memory `mss` + `Pillow` capture + `qwen2.5vl:3b` JSON planner + `pyautogui` (`FAILSAFE=True`).
- **5-Edition Wikipedia & arXiv ([sprite_knowledge.py](sprite_knowledge.py)):** Live `en`, `te`, `ta`, `ml`, `kn` Wikipedia + arXiv cached in `knowledge_cache\sprite_kb.db`.
- **Single-Model Brain & Daily Work Navigator ([sprite_brain.py](sprite_brain.py), [sprite_navigator.py](sprite_navigator.py)):** Unified `qwen2.5vl:3b` routing and app/window/telemetry automation.
- **MCP & Launcher ([sprite_mcp.py](sprite_mcp.py), [sprite_verify.py](sprite_verify.py), [Start_Sprite.bat](Start_Sprite.bat)):** Registered in `%USERPROFILE%\.gemini\config\mcp_config.json` as `sprite_tools`.
