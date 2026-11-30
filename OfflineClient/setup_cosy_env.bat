@echo off
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
    echo [ERROR] uv not found in PATH. Install uv first.
    pause
    exit /b 1
)

echo ============================================
echo CosyVoice runtime setup for OfflineClient
echo Python 3.10 + CUDA 12.1 torch
echo ============================================
echo.

uv python install 3.10
uv venv --python 3.10 .venv-cosy
uv pip install --python .venv-cosy\Scripts\python.exe -r CosyVoice\requirements.txt

if errorlevel 1 (
    echo [WARN] Some packages may have failed to install.
    pause
    exit /b 1
)

echo.
echo Done.
pause
