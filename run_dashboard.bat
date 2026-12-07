@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 폴더 아이콘(TILO 사진): ZIP으로 받으면 폴더 속성이 빠져서 여기서 다시 켭니다
if exist desktop.ini (attrib +h +s desktop.ini >nul 2>nul & attrib +r "%CD%" >nul 2>nul)
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
if not exist ".venv\Scripts\python.exe" echo [안내] 처음이면 install.bat 을 먼저 실행하세요.
"%PY%" -X utf8 dashboard_server.py --participant-screen
if errorlevel 1 pause
