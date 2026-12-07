@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 폴더 아이콘(TILO 사진): ZIP으로 받으면 폴더 속성이 빠져서 여기서 다시 켭니다
if exist desktop.ini (attrib +h +s desktop.ini >nul 2>nul & attrib +r "%CD%" >nul 2>nul)
echo ============================================
echo  TILO 실험 시스템 설치 (처음 한 번만)
echo ============================================
echo.

rem ---- 1. Python 환경 (.venv)
if exist ".venv\Scripts\python.exe" (
  echo [1/2] Python 환경이 이미 있습니다.
  goto deps
)
set PYEXE=
where py >nul 2>nul && py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set PYEXE=py -3
if not defined PYEXE (
  where python >nul 2>nul && python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set PYEXE=python
)
if defined PYEXE (
  echo [1/2] Python 환경을 만듭니다...
  %PYEXE% -m venv .venv || goto fail
) else (
  echo [1/2] Python이 없어 uv로 Python 3.12를 받습니다...
  where uv >nul 2>nul || powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" || goto fail
  set "PATH=%USERPROFILE%\.local\bin;%PATH%"
  uv venv .venv --python 3.12 || goto fail
  uv pip install --python .venv\Scripts\python.exe pip || goto fail
)
:deps
echo       필요한 패키지를 설치합니다...
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt || goto fail

rem ---- 2. BioSync (이 폴더 안 BioSync\ 에 둡니다)
echo.
if exist "BioSync\BioSync.exe" (
  echo [2/2] BioSync가 이미 있습니다.
  goto done
)
if exist "..\BioSync_E4live\app\BioSync_E4live\BioSync.exe" (
  echo [2/2] 옆 폴더의 BioSync_E4live를 그대로 씁니다.
  goto done
)
echo [2/2] BioSync를 내려받습니다. 약 250MB라 몇 분 걸릴 수 있습니다...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
  "Invoke-WebRequest 'https://github.com/SEOSONGAH/TILO-Breathing-Dashboard/releases/download/biosync-e4live/BioSync_E4live.zip' -OutFile 'BioSync.zip';" ^
  "Expand-Archive 'BioSync.zip' -DestinationPath '_biosync_tmp' -Force;" ^
  "$exe = Get-ChildItem '_biosync_tmp' -Recurse -Filter 'BioSync.exe' | Select-Object -First 1;" ^
  "New-Item -ItemType Directory -Force 'BioSync' | Out-Null;" ^
  "Get-ChildItem $exe.DirectoryName | Move-Item -Destination 'BioSync' -Force;" ^
  "Remove-Item '_biosync_tmp','BioSync.zip' -Recurse -Force" || goto fail

:done
echo.
echo ============================================
echo  설치 완료. run_dashboard.bat 을 실행하세요.
echo  (구글 시트 주소는 관리자 화면 하단 '설정'에서 넣습니다)
echo ============================================
pause
exit /b 0

:fail
echo.
echo 설치 중 문제가 생겼습니다. 위 메시지를 캡처해서 알려 주세요.
pause
exit /b 1
