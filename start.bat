@echo off
rem TOEIC Trainer launcher for Windows. Double-click to start. Options: start.bat --port 8001 / --host 0.0.0.0
rem First run: downloads uv and the official Python (python.org build), then the libraries. Takes a few minutes.
rem Later runs: just starts the app. Nothing needs to be installed beforehand.
rem Keep this file ASCII-only with CRLF line endings: cmd.exe misreads UTF-8 text in batch files.
rem
rem Written to get along with security software:
rem  - No script is downloaded and run (no "irm ... iex"). Only .zip files are downloaded with curl.exe
rem    and unpacked with tar.exe, both built into Windows 10/11.
rem  - Python is the python.org build (signed by the Python Software Foundation), unpacked into .python
rem    in this folder. Security software often blocks unsigned programs, such as the Python that uv
rem    downloads by default, from opening the local port this app uses ("WinError 10013").
rem  - HTTPS uses the Windows certificate store, so it works when security software inspects HTTPS.
setlocal
title TOEIC Trainer
cd /d "%~dp0"
set PYTHONUTF8=1
set UV_SYSTEM_CERTS=1
set UV_NATIVE_TLS=1
set "PY_VERSION=3.14.10"
set "PY_DIR=.python\%PY_VERSION%"

set "ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "ARCH=%PROCESSOR_ARCHITEW6432%"
set "UV_ASSET=uv-x86_64-pc-windows-msvc.zip"
set "PY_PACKAGE=python"
if /i "%ARCH%"=="ARM64" set "UV_ASSET=uv-aarch64-pc-windows-msvc.zip"
if /i "%ARCH%"=="ARM64" set "PY_PACKAGE=pythonarm64"
if /i "%ARCH%"=="x86" set "UV_ASSET=uv-i686-pc-windows-msvc.zip"
if /i "%ARCH%"=="x86" set "PY_PACKAGE=pythonx86"

if defined UV_INSTALL_DIR set "PATH=%UV_INSTALL_DIR%;%PATH%"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul
if errorlevel 1 call :install_uv
where uv >nul 2>nul
if errorlevel 1 goto fail

if not exist "%PY_DIR%\python.exe" call :install_python
set "PY_OPT="
if exist "%PY_DIR%\python.exe" set "PY_OPT=--python %PY_DIR%\python.exe"

echo Preparing - the first run downloads the libraries and takes a few minutes...
uv run --frozen --no-dev %PY_OPT% python -m toeic serve --open %*
if errorlevel 1 goto fail
exit /b 0

:fail
echo.
echo Failed to start. Please check the messages above.
pause
exit /b 1

rem ---- subroutines (no parenthesized blocks: folder names may contain parentheses)

:install_uv
echo Downloading uv (the tool that prepares Python) - first run only...
set "UV_DEST=%USERPROFILE%\.local\bin"
if defined UV_INSTALL_DIR set "UV_DEST=%UV_INSTALL_DIR%"
if not exist "%UV_DEST%" mkdir "%UV_DEST%"
call :download "https://github.com/astral-sh/uv/releases/latest/download/%UV_ASSET%" "%TEMP%\toeic-uv.zip"
if errorlevel 1 exit /b 1
call :unzip "%TEMP%\toeic-uv.zip" "%UV_DEST%"
set "RC=%errorlevel%"
del "%TEMP%\toeic-uv.zip" >nul 2>nul
exit /b %RC%

:install_python
echo Downloading Python %PY_VERSION% (python.org build) - first run only...
if exist ".python\download" rmdir /s /q ".python\download"
mkdir ".python\download"
call :download "https://www.nuget.org/api/v2/package/%PY_PACKAGE%/%PY_VERSION%" ".python\download\python.zip"
if errorlevel 1 goto python_failed
call :unzip ".python\download\python.zip" ".python\download"
if errorlevel 1 goto python_failed
if not exist ".python\download\tools\python.exe" goto python_failed
move ".python\download\tools" "%PY_DIR%" >nul
if errorlevel 1 goto python_failed
rmdir /s /q ".python\download"
exit /b 0
:python_failed
echo Could not get the python.org build. uv will download its own Python instead.
exit /b 1

:download
curl.exe -fsSL --retry 2 -o "%~2" "%~1"
if not errorlevel 1 exit /b 0
echo Retrying the download with PowerShell...
powershell -NoProfile -Command "$ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri '%~1' -OutFile '%~2'"
exit /b %errorlevel%

:unzip
tar.exe -xf "%~1" -C "%~2"
if not errorlevel 1 exit /b 0
powershell -NoProfile -Command "Expand-Archive -LiteralPath '%~1' -DestinationPath '%~2' -Force"
exit /b %errorlevel%
