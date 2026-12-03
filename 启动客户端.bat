@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem Portable: always prefer the venv next to this script, never a machine-specific absolute path.
set "PY=%~dp0.venv-cosy\Scripts\python.exe"
if not exist "%PY%" (
    echo [WARN] Local venv not found: .venv-cosy
    echo         Falling back to system Python. Run setup_cosy_env.bat first if dependencies are missing.
    set "PY=python"
)

title Offline Video Client
echo ============================================
echo   Offline Video Client
echo   Doubao GUI + CosyVoice + FFmpeg
echo ============================================
echo.
echo Python: %PY%
echo Starting. Browser will open http://127.0.0.1:8650
echo Close this window to stop the service.
echo.

"%PY%" -c "import streamlit, loguru, toml, requests, PIL, imageio_ffmpeg, pyautogui, pyperclip" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python environment is missing client dependencies.
    echo         Run setup_cosy_env.bat (or: python -m pip install -r requirements.txt) first.
    pause
    exit /b 1
)

"%PY%" -m streamlit run webui.py --server.port=8650 --server.address=127.0.0.1 --browser.gatherUsageStats=False --client.toolbarMode=minimal --logger.hideWelcomeMessage=True --server.showEmailPrompt=False
if errorlevel 1 (
    echo [ERROR] Streamlit exited with an error. See the messages above.
)
pause
