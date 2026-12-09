@echo off
rem The espSim desktop app:  espsim.bat [project-dir]
rem A headless run (CI, scripts):  espsim.bat run PROJECT [--expect REGEX]... [--timeout S]
rem Check the installation:  espsim.bat doctor
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
"%~dp0.venv\Scripts\python.exe" -m espsim %*
