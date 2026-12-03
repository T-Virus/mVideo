@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ============================================================
rem  One-click packaging for OfflineVideoClient (Windows)
rem  Steps: kill running instances -> PyInstaller -> assemble
rem         release\OfflineVideoClient-Windows -> zip
rem ============================================================

set "PY=.venv-cosy\Scripts\python.exe"
set "DIST=dist\OfflineVideoClient"
set "REL=release\OfflineVideoClient-Windows"
set "CDDIR=%REL%\client_data"

echo ============================================
echo   OfflineVideoClient one-click packaging
echo ============================================
echo.

if not exist "%PY%" (
    echo [ERROR] .venv-cosy not found. Run setup_cosy_env.bat first.
    pause
    exit /b 1
)

echo [1/5] Closing running OfflineVideoClient instances...
taskkill /im OfflineVideoClient.exe /t /f >nul 2>nul

echo [2/5] PyInstaller build ^(may take a few minutes^)...
"%PY%" -m PyInstaller client_app.spec --noconfirm
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed, see output above.
    pause
    exit /b 1
)

echo [3/5] Syncing exe and _internal into release...
rem /XD and /XF protect client_data and 使用说明.txt from /MIR deletion
robocopy "%DIST%" "%REL%" /MIR /XD client_data storage /XF client_start.log 使用说明.txt /NFL /NDL /NJH /NJS >nul
if errorlevel 8 (
    echo [ERROR] Copying dist to release failed.
    pause
    exit /b 1
)

echo [4/5] Updating client_data assets...
if not exist "%CDDIR%" mkdir "%CDDIR%"
copy /y config.toml "%CDDIR%\config.toml" >nul
copy /y requirements.txt "%CDDIR%\requirements.txt" >nul
copy /y setup_cosy_env.bat "%CDDIR%\setup_cosy_env.bat" >nul
rem CosyVoice source only; models (~10GB) and caches are downloaded on target machine
robocopy "CosyVoice" "%CDDIR%\CosyVoice" /MIR /XD pretrained_models .venv-cosy .git __pycache__ /NFL /NDL /NJH /NJS >nul
if errorlevel 8 (
    echo [ERROR] Copying CosyVoice source failed.
    pause
    exit /b 1
)
rem /XD cannot delete stale __pycache__ already present in destination; sweep them
for /d /r "%CDDIR%\CosyVoice" %%d in (__pycache__) do if exist "%%d" rmdir /s /q "%%d"
rem Remove runtime leftovers so the release stays clean
del /q "%CDDIR%\client_start.log" 2>nul
if exist "%CDDIR%\storage" rmdir /s /q "%CDDIR%\storage"
rem Keep existing uv.exe in release; locate one from PATH only when missing
if not exist "%CDDIR%\uv.exe" (
    for /f "delims=" %%i in ('where uv 2^>nul') do if not exist "%CDDIR%\uv.exe" copy /y "%%i" "%CDDIR%\uv.exe" >nul
)

echo [5/5] Creating zip archive...
del /q "release\OfflineVideoClient-Windows.zip" 2>nul
tar -a -c -f "release\OfflineVideoClient-Windows.zip" -C "release" "OfflineVideoClient-Windows"
if errorlevel 1 (
    echo [ERROR] Zipping failed. Is the zip file open elsewhere?
    pause
    exit /b 1
)

echo.
echo [OK] Packaging complete:
echo   Folder: %REL%
echo   Zip:    release\OfflineVideoClient-Windows.zip
pause
