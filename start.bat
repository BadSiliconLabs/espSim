@echo off
rem espSim on Windows: the first start installs what is missing (tools\setup.py), then the app opens.
rem   start.bat [project-dir]
setlocal
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python 3.11 or newer is needed: https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^)
  pause
  exit /b 1
)
if not exist ".espsim-setup-done" (
  echo espSim setup: a long first run ^(the ESP32 toolchain is several GB^)
  %PY% tools\setup.py
  if errorlevel 1 (
    echo.
    echo Setup did not finish: see the messages above, then run start.bat again.
    pause
    exit /b 1
  )
)
rem an update added Arduino libraries (a new part's): install them, not the whole setup again
%PY% -c "import os,sys; sys.exit(os.path.getmtime('tools/arduino-libraries.txt') > os.path.getmtime('.espsim-setup-done'))" >nul 2>nul
if errorlevel 1 (
  echo Arduino libraries added in this version: installing them
  %PY% tools\setup.py --libraries && type nul > .espsim-setup-done
)
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
start "" "%~dp0.venv\Scripts\pythonw.exe" -m espsim %*
