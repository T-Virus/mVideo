@echo off
cd /d "%~dp0"

rem Prefer bundled uv.exe; fall back to a system-wide uv. Verify it actually runs.
set "UV=%~dp0uv.exe"
if exist "%UV%" goto UV_CHECK
set "UV=uv.exe"
where uv.exe >nul 2>nul
if not errorlevel 1 goto UV_CHECK
echo [ERROR] uv not found. Neither client_data\uv.exe nor a system uv.exe is available.
echo         The bundled uv.exe may be missing from your extraction:
echo         1. Re-extract the FULL zip package (do not copy single files).
echo         2. Check Windows Defender quarantine / protection history and restore uv.exe,
echo            then add the client_data folder to the exclusion list.
echo         3. Or install uv once in a terminal:  powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
pause
exit /b 1

:UV_CHECK
"%UV%" --version >nul 2>nul
if not errorlevel 1 goto UV_OK
echo [ERROR] uv.exe exists but cannot be executed: %UV%
echo         Windows may have blocked the downloaded file:
echo         Right-click uv.exe - Properties - tick "Unblock" - OK, then re-run this script.
echo         If it still fails, check Windows Defender quarantine history and restore it.
pause
exit /b 1
:UV_OK

echo ============================================
echo CosyVoice runtime setup for OfflineClient
echo Python 3.11 + CUDA 12.1 torch
echo ============================================
echo.

"%UV%" python install 3.11

dir ".venv-cosy\Scripts\python.exe" >nul 2>nul
if errorlevel 1 goto CREATE_VENV
.venv-cosy\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info[0] == 3 and sys.version_info[1] == 11 else 1)" >nul 2>nul
if not errorlevel 1 goto SKIP_VENV
rmdir /s /q .venv-cosy

:CREATE_VENV
"%UV%" venv --python 3.11 .venv-cosy

:SKIP_VENV
"%UV%" pip install --python .venv-cosy\Scripts\python.exe "setuptools==68.2.2" wheel
"%UV%" pip install --no-build-isolation --index-strategy unsafe-best-match --python .venv-cosy\Scripts\python.exe -r CosyVoice\requirements.txt

if errorlevel 1 (
    echo [WARN] Some CosyVoice packages may have failed to install.
    pause
    exit /b 1
)

echo.
echo Installing client dependencies (requirements.txt) ...
"%UV%" pip install --python .venv-cosy\Scripts\python.exe -r requirements.txt

if errorlevel 1 (
    echo [ERROR] Client dependencies failed to install.
    pause
    exit /b 1
)

rem gradio 5.4.0 needs starlette with on_startup support; newer starlette (1.x)
rem removed it and crashes CosyVoice webui at startup. Force-pin the web stack.
echo.
echo Pinning web stack (fastapi/starlette/uvicorn) for gradio 5.4.0 ...
"%UV%" pip install --python .venv-cosy\Scripts\python.exe "fastapi==0.115.6" "starlette==0.41.3" "uvicorn==0.30.0"
if errorlevel 1 (
    echo [ERROR] Failed to pin fastapi/starlette/uvicorn versions.
    pause
    exit /b 1
)

echo.
echo ============================================
echo Step 2/2: CosyVoice model (~10GB download)
echo ============================================
if exist "CosyVoice\pretrained_models\Fun-CosyVoice3-0.5B\llm.pt" (
    echo [OK] Model already exists, skip download.
    goto MODEL_DONE
)
echo Downloading FunAudioLLM/Fun-CosyVoice3-0.5B-2512 from ModelScope ...
echo This may take a while. Re-run this script anytime to resume.
"%UV%" pip install --python .venv-cosy\Scripts\python.exe modelscope
.venv-cosy\Scripts\python.exe -c "from modelscope import snapshot_download; snapshot_download('FunAudioLLM/Fun-CosyVoice3-0.5B-2512', local_dir='CosyVoice/pretrained_models/Fun-CosyVoice3-0.5B')"
if errorlevel 1 (
    echo [ERROR] Model download failed. Check your network and re-run this script.
    pause
    exit /b 1
)
if not exist "CosyVoice\pretrained_models\Fun-CosyVoice3-0.5B\llm.pt" (
    echo [ERROR] Model files still missing after download. Re-run this script.
    pause
    exit /b 1
)
:MODEL_DONE
echo [OK] Model ready: CosyVoice\pretrained_models\Fun-CosyVoice3-0.5B

.venv-cosy\Scripts\python.exe -c "import streamlit, loguru, toml, requests, PIL, imageio_ffmpeg, pyautogui, pyperclip; print('[OK] Client dependencies verified')"
if errorlevel 1 (
    echo [ERROR] Client dependencies are still incomplete after installation.
    pause
    exit /b 1
)

echo.
echo Done. Now run the client startup batch file.
pause
