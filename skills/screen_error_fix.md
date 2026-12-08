# Skill: Screen Scan & Error Fix

- **Trigger Phrases:** `"look at my screen and fix this error"`, `"scan screen"`, `"read this error"`
- **Workflow:**
  1. Capture active Windows monitor in RAM (`sprite_vision_act.capture_screen_base64`, max width `1280px` JPEG).
  2. Query multimodal vision router (`Gemini` -> `sprite-fast` Ollama -> `LM Studio`).
  3. Execute safe normalized `0-1000` GUI actions (`pyautogui.FAILSAFE = True`) and summarize concisely aloud.
