@echo off
chcp 65001 >nul
title 离线视频客户端
cd /d "%~dp0"

set PY=D:\Code\MoneyPrinterTurbo-main\.venv\Scripts\python.exe
if not exist "%PY%" set PY=python

echo ============================================
echo   离线视频客户端
echo   豆包 GUI + CosyVoice + FFmpeg
echo ============================================
echo.
echo 启动中，浏览器将打开 http://127.0.0.1:8650
echo 关闭本窗口即停止服务
echo.

"%PY%" -m streamlit run webui.py ^
  --server.port=8650 ^
  --server.address=127.0.0.1 ^
  --browser.gatherUsageStats=False ^
  --client.toolbarMode=minimal ^
  --logger.hideWelcomeMessage=True ^
  --server.showEmailPrompt=False
pause
