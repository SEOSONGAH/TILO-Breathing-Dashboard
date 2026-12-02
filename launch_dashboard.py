"""Double-click launcher: selects its own directory, checks runtime and reuses server."""
import pathlib,sys,urllib.request,json,subprocess,time,webbrowser,importlib.util
ROOT=pathlib.Path(__file__).resolve().parent
URL='http://127.0.0.1:5173'
def active():
    try:
        with urllib.request.urlopen(URL+'/api/state',timeout=1) as response:
            return json.load(response).get('app')=='tilo-dashboard'
    except Exception:return False
if active():
    webbrowser.open(URL);print('이미 실행 중인 대시보드를 열었습니다.');sys.exit(0)
missing=[name for name in ('numpy','scipy','websockets','serial') if importlib.util.find_spec(name) is None]
if missing:
    print('필요한 라이브러리가 없습니다: '+', '.join(missing));print('requirements.txt 설치가 필요합니다.');sys.exit(1)
simulation='--simulate' in sys.argv
command=[sys.executable,str(ROOT/'dashboard_server.py')]
if simulation:command.append('--simulate')
print('TILO 대시보드를 시작합니다. 이 창을 닫으면 서버도 종료됩니다.')
try:sys.exit(subprocess.call(command,cwd=str(ROOT)))
except KeyboardInterrupt:pass
