@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
if not exist ".venv\Scripts\python.exe" echo [안내] 처음이면 install.bat 을 먼저 실행하세요.
"%PY%" -X utf8 dashboard_server.py --participant-screen
if errorlevel 1 pause
