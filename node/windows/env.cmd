@echo off
rem env.cmd: finds the programs setup.cmd and start.cmd need. A program winget has just installed is
rem not on the PATH of a window that was already open, so the usual install folders are added here.
set "PATH=%PATH%;%ProgramFiles%\nodejs;%ProgramFiles%\Git\cmd;%LOCALAPPDATA%\Programs\Python\Launcher;%SystemRoot%"
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=py -3"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
