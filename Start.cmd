@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "CHECK=import sys; sys.exit(sys.version_info < (3,12))"
if not exist ".venv\Scripts\python.exe" goto launcher
".venv\Scripts\python.exe" -I -B -c "%CHECK%" <nul >nul 2>&1
if errorlevel 1 goto launcher
set "PYTHON_CMD=.venv\Scripts\python.exe"
goto run

:launcher
py -3 -I -B -c "%CHECK%" <nul >nul 2>&1
if errorlevel 1 goto fallback
set "PYTHON_CMD=py -3"
goto run

:fallback
python -I -B -c "%CHECK%" <nul >nul 2>&1
if errorlevel 1 goto missing
set "PYTHON_CMD=python"

:run
%PYTHON_CMD% -B -X utf8 "code\gal_app.py" open %*
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:missing
echo Python 3.12 or later is required. See README.md for setup instructions. 1>&2
if "%~1"=="" pause
popd
exit /b 1
