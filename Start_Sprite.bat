@echo off
setlocal
cd /d "C:\SpriteAssistant"

set "VENV_PY=C:\SpriteAssistant\.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [ERROR] Virtual environment python not found at "%VENV_PY%".
    pause
    exit /b 1
)

echo ============================================================
echo   Project Sprite - Verification and Voice Launcher
echo ============================================================
"%VENV_PY%" "C:\SpriteAssistant\sprite_verify.py"
if errorlevel 1 (
    echo.
    echo [WARN] Some checks reported [FAIL] above (for example, if Ollama is offline^).
    echo        Shortcuts, Wikipedia, arXiv, and SAPI5/Edge voices still run normally.
)

echo.
echo Launching Sprite Assistant...
echo Tip: Pass --text for keyboard mode or --strict-wake to require saying "Sprite".
echo.
"%VENV_PY%" "C:\SpriteAssistant\sprite_main.py" %*

if errorlevel 1 (
    echo.
    echo [ERROR] sprite_main.py exited unexpectedly.
    pause
)
endlocal
