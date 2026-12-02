@echo off
chcp 65001 >nul
cd /d "%~dp0"
title TILO Simulation
if exist "C:\Python310\python.exe" (
  "C:\Python310\python.exe" "%~dp0launch_dashboard.py" --simulate
) else (
  python "%~dp0launch_dashboard.py" --simulate
)
if errorlevel 1 pause
