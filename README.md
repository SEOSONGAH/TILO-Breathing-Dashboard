# TILO 호흡유도 실험 대시보드

제공된 `BioSync.zip`과 `HCI_CA_TILO.zip`을 기준으로 만든 통합 실험용 수정본입니다. BioSync 실행 파일은 수정하지 않습니다. BioSync가 E4/Zephyr 원본 CSV를 기록하고, 이 대시보드는 그 CSV를 실시간으로 읽으면서 baseline/TEST 구간을 표시하고 TILO를 제어하며 통합 로그를 저장합니다.

## 확인된 원본 기능

### BioSync

- 제공물: `BioSync.exe`, `biosync.ini`, `README.txt` (원본 Python 소스는 없음)
- 버튼: `Start`, `Stop`
- 실시간 표시: E4 EDA, E4 PPG 기반 HR, Zephyr HR, Zephyr 호흡수/호흡 파형, Zephyr ECG
- 저장:
  - E4: `raw.sqlite`, `hr_estimated.csv`, `csv/ppg.csv`, `gsr.csv`, `acc.csv`, `temp.csv`
  - Zephyr: `breathing.csv`, `hr.csv`, `rtor.csv`, `ecg.csv`
  - 선택적 USB slider: `slider.csv`
- `Start` 시 `recordings/<날짜_시각>` 세션을 만들고, `Stop` 시 센서를 중지하고 E4 raw를 CSV로 디코딩합니다.
- Zephyr `hr.csv`에는 `heart_rate`, `respiration_rate`가 있고, `breathing.csv`에는 `wall_time`, `lsl_time`, `breathing`이 있습니다.

### HCI_CA_TILO

- Dynamixel: XM540-W270, Protocol 2.0, 1,000,000 baud, Extended Position Control
- 원본 고정 ID는 1이지만 최신 `exhibit_tilo.py`는 ID 0–9를 ping하고 선택합니다.
- U2D2 연결 시 현재 position을 `home_position`으로 저장합니다.
- Blender 동작은 별도 파일이 아니라 Python/React에 같은 Fourier 계수 함수로 들어 있습니다. 한 cycle의 45.8%를 inspiration, 54.2%를 expiration으로 재생합니다.
- 각도→position 변환은 `11.378 pulse/degree`이며 기존 범위는 상대각 `-theta ... 0°`입니다.
- 기존 Python은 ESP32 PPG에서 HR을 구하고 HR에 따라 주기와 진폭을 계속 바꾸는 폐루프 방식입니다. `exhibit_tilo.py`는 저장 기능이 없고, `ver5.1...py`는 ESP32 PPG와 motor CSV만 저장합니다.

## 이 수정본의 동작

1. BioSync 원본 창에서 `Start`를 눌러 센서 원본 녹화를 시작합니다.
2. 대시보드에서 BioSync `recordings` 폴더를 지정하고 최신 세션을 연결합니다.
3. `BASELINE START` → 3~5분 → `BASELINE END`를 누릅니다.
4. 평균 호흡수는 먼저 Zephyr의 `respiration_rate` 평균으로 계산합니다. 해당 필드가 없으면 호흡 파형 peak 간격으로 계산합니다.
5. 느리게/빠르게 할 비율을 breaths/min에 적용합니다. 예: 14.2에서 30% 느리게 → 9.94 breaths/min → 6.04초/cycle.
6. U2D2를 연결하면 현재 위치를 초기 위치로 저장합니다.
7. `TEST START` 시 선택 조건을 기록하고 Motion 계열 조건이면 기존 Blender trajectory를 target cycle에 맞춰 반복합니다.
8. `TEST END` 시 통합 CSV를 닫고 TILO를 초기 위치로 복귀시킵니다.

`results`에는 baseline/test CSV와 JSON metadata가 저장됩니다. TEST CSV에는 timestamp, respiration, respiration rate, EDA, HR, TILO phase/cycle/angle/goal/present position, condition, BioSync session 경로가 포함됩니다. BioSync의 고주파 ECG/PPG 원본은 BioSync 세션에 그대로 유지됩니다.

## 실행

GitHub에서 받은 경우 압축을 모두 푼 뒤 아래 Python 설치 명령을 이 폴더에서 처음 한 번 실행합니다. 빌드된 화면(`web/dist/`)을 포함하므로 실행에 Node.js는 필요하지 않습니다.

Windows 10/11과 Python 3.10 이상을 사용합니다.

```powershell
python -m pip install -r requirements.txt
python dashboard_server.py
```

하드웨어 없이 UI와 모션/로그를 확인하려면:

```powershell
python dashboard_server.py --simulate
```

Baseline 없이 모터 동작만 확인하려면 실험 설정 아래의 `Baseline 없이 장비만 테스트`에서 임시 RR(예: 12)을 입력하고 `임시 RR 적용`을 누릅니다. 변화율까지 적용되므로 12 breaths/min 그대로 시험하려면 변화율을 0%로 설정하세요. 이 값은 `manual_test_value`로 기록되며 정식 참가자 baseline으로 사용하면 안 됩니다.

또는 `run_dashboard.bat`, `run_simulation.bat`을 더블클릭합니다. 브라우저가 자동으로 열리지 않으면 `http://127.0.0.1:5173`에 접속합니다.

## 코드 수정 후 화면 다시 빌드

Python 제어 로직은 `dashboard_server.py`에서, 화면은 `web/src/`에서 수정합니다. 화면을 수정했다면 Node.js를 설치하고 `web/`에서 처음 한 번 `npm ci`를 실행한 뒤 `npm run build`로 `web/dist/`를 갱신합니다. 받은 PC에서 바로 실행할 수 있도록 수정된 소스와 빌드 결과를 함께 커밋합니다.

BioSync 센서 측정을 함께 쓰려면 별도로 받은 BioSync 패키지를 풀고 대시보드에서 해당 `recordings` 폴더를 선택합니다. 참가자 기록은 연구 데이터 저장소에 별도로 보관합니다.

## 센서 없이 TILO만 제어

상단의 `TILO 제어` 탭은 BioSync 측정과 실험 로그 기록을 시작하지 않고 모터만 움직입니다.

1. U2D2의 COM 포트와 motor ID를 입력하고 `모터 연결`을 누릅니다.
2. 1분 기준 Baseline 호흡수(breaths/min)를 직접 입력합니다.
3. 목표 비율 `70%`, `100%`, `120%` 중 하나를 선택합니다.
4. 자동 계산된 목표 호흡수와 cycle을 확인합니다. 필요하면 실행 주기를 직접 수정할 수 있습니다.
5. 최대 팽창 각도와 초기 각도를 입력합니다. 현재 조립 방향은 음수일수록 더 크게 팽창하며 첫 시험은 `-10° ~ 0°`를 권장합니다.
6. `설정대로 움직이기`를 누르면 기존 Fourier trajectory와 원본의 들숨:날숨 `1:1.2` 시간 비율로 계속 반복합니다.
7. `TILO 정지 · 초기 위치 복귀`를 누르면 움직임을 멈추고 연결 시 저장한 위치로 돌아갑니다.

예: Baseline 12회/분에서 70%를 선택하면 목표는 8.4회/분, 한 cycle은 약 7.14초입니다. 직접 주기를 수정하면 실제 목표 호흡수는 `60 / 수정한 주기`로 바뀝니다.

## 실험 순서

1. E4와 Zephyr를 착용하고 BioSync를 실행합니다.
2. BioSync에서 `Start`를 누르고 모든 센서가 streaming인지 확인합니다.
3. 대시보드의 `BioSync recordings 폴더`에 BioSync 옆 `recordings` 경로를 넣고 `적용·연결`을 누릅니다.
4. 호흡 파형/호흡수/EDA/HR 값이 갱신되는지 확인합니다.
5. U2D2 COM 포트와 motor ID(auto 가능)를 입력하고 `모터 연결`을 누릅니다.
6. 참가자, 조건, 변화율, 상대 최소/최대각을 입력합니다.
7. baseline과 TEST를 진행합니다.
8. TEST 종료 후 TILO가 초기 위치로 돌아오는지 확인합니다.
9. 마지막으로 BioSync 원본 창에서 `Stop`을 눌러 원본 저장과 E4 CSV 디코딩을 끝냅니다.

## 현재 한계와 안전 메모

- BioSync의 원본 `.py`가 제공되지 않았고 외부 제어 API/CLI도 없습니다. 따라서 대시보드가 BioSync 창의 Start/Stop 버튼을 대신 누르지는 않습니다. 대시보드의 baseline/TEST 버튼은 이미 실행 중인 BioSync 스트림 안에서 실험 구간을 기록합니다.
- Light/Light+Motion은 조건과 로그 구조만 구현했습니다. 제공 파일에 조명 하드웨어/프로토콜이 없어 실제 조명 출력은 연결하지 않았습니다.
- 실제 모터 시험 전 `--simulate`로 계산과 UI를 먼저 확인하세요. 각도는 절대축이 아니라 연결 시 저장한 초기 위치 기준 상대각입니다.
- 정식 실험 전에 교수님이 말한 “30% slower”가 호흡수 30% 감소인지 주기 30% 증가인지 원 논문으로 확정해야 합니다. 현재 구현은 호흡수(breaths/min) 30% 감소입니다.
