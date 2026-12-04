@echo off
cd /d "%~dp0"
python dashboard_server.py --participant-screen
if errorlevel 1 pause
