@echo off
cd /d "%~dp0"
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
"%PY%" -X utf8 dashboard_server.py --participant-screen
if errorlevel 1 pause
