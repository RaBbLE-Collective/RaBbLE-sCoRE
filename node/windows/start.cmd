@echo off
rem start.cmd: get anything missing, then open RaBbLE in the browser. Closing this window stops it.
setlocal
title RaBbLE (close this window to quit)
set "PY=%~dp0..\..\..\python\python.exe"
"%PY%" "%~dp0..\app_setup.py"
if errorlevel 1 (
    pause
    exit /b 1
)
"%PY%" "%~dp0..\app_server.py"
if errorlevel 1 pause
