@echo off
rem TOEIC Trainer launcher for Windows. Double-click to start. Options: start.bat --port 8001 / --host 0.0.0.0
rem First run: installs uv, which then downloads Python and the libraries automatically.
rem Later runs: just starts the app. Python does not need to be installed beforehand.
rem Keep this file ASCII-only: cmd.exe can misread UTF-8 text in batch files.
setlocal
title TOEIC Trainer
cd /d "%~dp0"
set PYTHONUTF8=1
if defined UV_INSTALL_DIR set "PATH=%UV_INSTALL_DIR%;%PATH%"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

where uv >nul 2>nul
if errorlevel 1 (
  echo Installing uv - first run only...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
  if errorlevel 1 goto fail
  where uv >nul 2>nul
  if errorlevel 1 goto fail
)

echo Preparing - the first run downloads Python and libraries and takes a few minutes...
uv run --frozen --no-dev toeic serve --open %*
if errorlevel 1 goto fail
exit /b 0

:fail
echo.
echo Failed to start. Please check the messages above.
pause
exit /b 1
