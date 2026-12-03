@echo off
cd /d "%~dp0"

set "UV=uv"
if exist "%~dp0uv.exe" set "UV=%~dp0uv.exe"
where %UV% >nul 2>nul
if errorlevel 1 (
    echo [ERROR] %UV% not found. Keep uv.exe next to this script or install %UV% first.
    pause
    exit /b 1
)

echo ============================================
echo CosyVoice runtime setup for OfflineClient
echo Python 3.11 + CUDA 12.1 torch
echo ============================================
echo.

%UV% python install 3.11

dir ".venv-cosy\Scripts\python.exe" >nul 2>nul
if errorlevel 1 goto CREATE_VENV
.venv-cosy\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info[0] == 3 and sys.version_info[1] == 11 else 1)" >nul 2>nul
if not errorlevel 1 goto SKIP_VENV
rmdir /s /q .venv-cosy

:CREATE_VENV
%UV% venv --python 3.11 .venv-cosy

:SKIP_VENV
%UV% pip install --python .venv-cosy\Scripts\python.exe "setuptools==68.2.2" wheel
%UV% pip install --no-build-isolation --index-strategy unsafe-best-match --python .venv-cosy\Scripts\python.exe -r CosyVoice\requirements.txt

if errorlevel 1 (
    echo [WARN] Some CosyVoice packages may have failed to install.
    pause
    exit /b 1
)

echo.
echo Installing client dependencies (requirements.txt) ...
%UV% pip install --python .venv-cosy\Scripts\python.exe -r requirements.txt

if errorlevel 1 (
    echo [ERROR] Client dependencies failed to install.
    pause
    exit /b 1
)

.venv-cosy\Scripts\python.exe -c "import streamlit, loguru, toml, requests, PIL, imageio_ffmpeg, pyautogui, pyperclip; print('[OK] Client dependencies verified')"
if errorlevel 1 (
    echo [ERROR] Client dependencies are still incomplete after installation.
    pause
    exit /b 1
)

echo.
echo Done. Now run the client startup batch file.
pause
