@echo off
rem Double-click to refresh the data on this PC and open Swing Scanner in the browser.
rem Needs Python 3.11 or newer. Options: refresh.bat --history  (see scripts\local_app.py)
setlocal
title Swing Scanner
cd /d "%~dp0"
set "PYTHONUTF8=1"
echo.
echo   Swing Scanner. Educational only, not investment advice.
echo.

if exist ".venv\Scripts\python.exe" goto install
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info[:2] < (3, 11))" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto venv
python -c "import sys; sys.exit(sys.version_info[:2] < (3, 11))" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto venv
echo   Python 3.11 or newer is needed.
echo   Get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
echo   Then double-click this file again.
goto failed

:venv
echo   Setting up, only this once...
%PY% -m venv .venv
if errorlevel 1 goto failed

:install
fc /b pyproject.toml ".venv\installed.toml" >nul 2>&1
if not errorlevel 1 goto run
echo   Installing what the app needs. This takes a few minutes...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -e ".[ml,llm]"
if errorlevel 1 goto failed
copy /y pyproject.toml ".venv\installed.toml" >nul

:run
".venv\Scripts\python.exe" scripts\local_app.py %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
echo   Something went wrong. The message above says what.
pause
exit /b 1
