@echo off
setlocal
REM AI Job Search - server control. The control program is tools\control.py.
REM Every control needs the server root password except Open in browser. The browser is never opened by itself.
REM   server.cmd                                  the control window (state, uptime, time, the live system log and
REM                                               the controls); closing it needs the root password and stops the server
REM   server.cmd terminal                         the same as a live screen in this console window
REM   server.cmd start ^| stop ^| restart ^| status   does that one thing in this console window
cd /d "%~dp0"
set "NAME=AI Job Search server"
set "PY=.venv\Scripts\python.exe"
set "PYW=.venv\Scripts\pythonw.exe"

if not exist manage.py (
  echo The files are still inside the zip. Close this window, right-click the zip, choose Extract All, then open
  echo server.cmd from the extracted folder.
  pause
  exit /b 1
)

REM The first run on a computer installs the system's libraries in its own .venv folder. It runs again after an update that
REM needs other libraries, or when the last setup was interrupted.
fc /b requirements.txt .venv\installed.txt >nul 2>&1
if not errorlevel 1 if exist "%PY%" goto ready
echo Setting up AI Job Search. The first time takes a few minutes and needs the internet...
if exist "%PY%" goto libraries
set "BASE="
for %%P in ("py -3" "python") do if not defined BASE %%~P -c "import sys; sys.exit(sys.version_info[:2] < (3, 12))" >nul 2>&1 && set "BASE=%%~P"
if not defined BASE (
  echo.
  echo Python 3.12 or newer is needed. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
  echo then open server.cmd again.
  pause
  exit /b 1
)
%BASE% -m venv .venv
if errorlevel 1 (echo Python couldn't create the .venv folder here. Move this folder to Documents and try again. & pause & exit /b 1)
:libraries
"%PY%" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (echo The setup didn't finish. Check your internet connection, then open server.cmd again. & pause & exit /b 1)
copy /y requirements.txt .venv\installed.txt >nul
:ready

if "%~1"=="" goto window
if /i "%~1"=="menu" goto terminal
if /i "%~1"=="terminal" goto terminal
if /i "%~1"=="window" goto window
"%PY%" tools\control.py %~1 "%NAME%"
if not defined JOB_SEARCH_NO_PAUSE pause
exit /b

:terminal
REM Windows Terminal (the Windows 11 default) cannot take a tab's close button away, so the control screen opens in
REM a classic console window, whose close button it removes: it is left with 0 and the root password only.
if defined WT_SESSION if not defined JOB_SEARCH_CONSOLE if exist "%SystemRoot%\System32\conhost.exe" (
  start "" "%SystemRoot%\System32\conhost.exe" cmd /c "set JOB_SEARCH_CONSOLE=1&& "%~f0" terminal"
  exit /b
)
title %NAME% - control
"%PY%" tools\control.py terminal "%NAME%"
exit /b

:window
"%PY%" -c "import tkinter" >nul 2>&1
if errorlevel 1 (echo This Python has no tkinter, so the control window cannot open: the console screen opens instead. & goto terminal)
start "" "%PYW%" tools\control.py window "%NAME%"
exit /b
