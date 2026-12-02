@echo off
chcp 65001 >nul
cd /d "%~dp0"
title TILO Experiment Dashboard
if exist "C:\Python310\python.exe" (
  "C:\Python310\python.exe" "%~dp0launch_dashboard.py"
) else (
  python "%~dp0launch_dashboard.py"
)
if errorlevel 1 pause
