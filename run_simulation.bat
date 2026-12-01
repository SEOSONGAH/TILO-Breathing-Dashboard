@echo off
cd /d "%~dp0"
python dashboard_server.py --simulate
if errorlevel 1 pause
