@echo off
cd /d "%~dp0"

set PY=D:\Code\MoneyPrinterTurbo-main\.venv\Scripts\python.exe
if not exist "%PY%" set PY=python

title Offline Video Client
echo ============================================
echo   Offline Video Client
echo   Doubao GUI + CosyVoice + FFmpeg
echo ============================================
echo.
echo Starting. Browser will open http://127.0.0.1:8650
echo Close this window to stop the service.
echo.

"%PY%" -m streamlit run webui.py --server.port=8650 --server.address=127.0.0.1 --browser.gatherUsageStats=False --client.toolbarMode=minimal --logger.hideWelcomeMessage=True --server.showEmailPrompt=False
pause
