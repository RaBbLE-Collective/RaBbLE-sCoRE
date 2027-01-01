@echo off
rem start.cmd: open rabble in its own work folder, so a first try cannot touch other files.
setlocal
title rabble
call "%~dp0env.cmd"
set "WORK=%USERPROFILE%\RaBbLE-Work"
if not exist "%WORK%" mkdir "%WORK%"

if not defined PY (
    echo Run "rabble setup" from the Start menu first.
    pause
    exit /b 1
)
%PY% "%~dp0..\rabble_chat.py" start --folder "%WORK%"
rem keep the window open when something failed, so the message can be read
if errorlevel 1 pause
