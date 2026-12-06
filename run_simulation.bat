@echo off
cd /d "%~dp0"
rem Rehearsal mode: fake motor, fake light, fake sensor values. Never use for real data.
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
"%PY%" -X utf8 dashboard_server.py --simulate --simulate-sensors --results-dir results_simulation --participant-screen
if errorlevel 1 pause
