@echo off
rem setup.cmd: install what rabble needs (Python, Node.js, Git through winget), then download the
rem models. Safe to run again: finished downloads are checked and kept.
setlocal
title rabble setup
call "%~dp0env.cmd"

if not defined PY (
    echo Installing Python...
    winget install -e --id Python.Python.3.12
)
where node >nul 2>&1 || (
    echo Installing Node.js...
    winget install -e --id OpenJS.NodeJS.LTS
)
where git >nul 2>&1 || (
    echo Installing Git...
    winget install -e --id Git.Git
)
call "%~dp0env.cmd"
if not defined PY (
    echo Python is still not found. Restart the computer and run "rabble setup" again.
    pause
    exit /b 1
)

echo.
echo How much memory does your graphics card have, in GB?
echo   6700 XT: 12    GTX 1080: 8
set "VRAM=8"
set /p "VRAM=GPU memory [8]: "

%PY% "%~dp0..\rabble_chat.py" setup --vram %VRAM%
if errorlevel 1 (
    echo.
    echo Setup did not finish. The message above says why.
) else (
    echo.
    echo Ready. Open "rabble" from the desktop or the Start menu.
)
pause
