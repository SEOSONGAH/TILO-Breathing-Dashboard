# 사용자 제공 코드 조사 결과

조사 대상:

- `BioSync.zip` (SHA-256 원본 보존 후 검사)
- `HCI_CA_TILO.zip` (SHA-256 원본 보존 후 검사)

## 1. BioSync

### 제공 파일과 구현 형태

ZIP에는 `BioSync.exe`(PyInstaller 단일 실행 파일), `biosync.ini`, `README.txt`만 있고 수정 가능한 원본 `.py`는 없습니다. 실행 파일의 PyInstaller archive와 진입 모듈 metadata도 확인했습니다. 앱 진입 모듈은 `biosync_gui`이며 내부 구성에는 `E4Recorder`, `ZephyrRecorder`, `SliderRecorder`, `BioSyncApp`가 있습니다.

### 들어오는 센서 데이터

- Empatica E4
  - EDA/GSR
  - PPG/BVP 및 PPG 기반 추정 HR
  - 3축 ACC
  - 피부 온도
- Zephyr BioHarness
  - breathing waveform
  - heart rate
  - respiration rate
  - R-to-R interval
  - ECG 250 Hz
  - ECG amplitude/noise 및 HR low-quality field
- 선택 장치
  - USB slider (`S,<ms>,<value>` 형식)

### 실시간 표시 여부

실시간 표시만 하는 앱이 아닙니다. UI에는 EDA, Zephyr HR, E4 PPG HR, respiration rate, breathing waveform, ECG, 품질 confidence가 표시됩니다.

### Start/Stop과 저장 여부

이미 구현되어 있습니다.

- `Start`
  - `recordings/<YYYY-MM-DD_HH-MM-SS>` 세션 폴더 생성
  - E4, Zephyr, slider recorder 시작
  - Zephyr LSL stream 소비 및 각 CSV flush
- `Stop`
  - recorder 중지
  - Zephyr subprocess 종료
  - E4 raw session을 CSV로 디코딩
  - UI를 `saved` 상태로 갱신

저장 스키마 중 코드에서 확인된 Zephyr CSV:

- `breathing.csv`: `wall_time, lsl_time, breathing`
- `hr.csv`: `wall_time, lsl_time, heart_rate, respiration_rate, ecg_amplitude_v, ecg_noise_v, hr_low_quality`
- `rtor.csv`: `wall_time, lsl_time, rtor_ms`
- `ecg.csv`: `wall_time, lsl_time, ecg_mV`

E4 결과 파일은 `raw.sqlite`, `hr_estimated.csv`, `csv/ppg.csv`, `gsr.csv`, `acc.csv`, `temp.csv`입니다.

### 통합 관련 제약

BioSync에는 외부 앱이 Start/Stop을 호출하는 API나 명령행 recording 옵션이 없습니다. 확인된 명령행 옵션은 self-test뿐입니다. 따라서 원본 실행 파일을 보존하는 최소 변경 방식에서는 BioSync의 Start/Stop은 BioSync 창에서 누르고, 통합 대시보드는 활성 세션 CSV를 tail하여 baseline/TEST 구간과 센서 데이터를 동기화합니다.

## 2. HCI_CA_TILO

### 하드웨어 연결

- U2D2 serial port: 사용자가 COM 포트 입력
- Dynamixel model 상수: `XM540-W270`
- Protocol: 2.0
- baud rate: 1,000,000
- legacy 파일의 기본 ID: 1
- 최신 `exhibit_tilo.py`: ID 0–9 ping 후 발견된 ID 선택
- control table:
  - Operating Mode 11
  - Torque Enable 64
  - Profile Acceleration 108
  - Profile Velocity 112
  - Goal Position 116
  - Present Position 132
- Extended Position Control Mode(4)
- 각도 변환: 11.378 pulse/degree

### 초기 위치

연결 후 torque를 켜고 Present Position을 읽어 `home_position`으로 저장합니다. 기존 코드에도 `move_to_home()`이 있으나 전시용 종료 루틴은 torque를 끄기만 하고 home 복귀를 먼저 보장하지는 않습니다. 수정본은 TEST END에서 home goal을 먼저 보냅니다.

### Blender 모션 데이터 형식

별도 `.blend`, JSON, CSV keyframe 파일이 없습니다. Blender에서 얻은 궤적을 5차 Fourier series 계수로 Python과 React에 하드코딩했습니다. 입력 `t_norm`은 0–1이고, 원본은 0–0.458 구간을 inspiration, 0.458–1 구간을 expiration으로 매핑합니다. 기존 상대각은 `-theta ... 0°`입니다.

### 기존 재생 로직

ESP32 PPG를 250 Hz로 받아 HR을 계산하고, HR 60–100 범위를 다음과 같이 실시간 매핑합니다.

- breathing frequency: 0.25–0.10 Hz
- amplitude: 0–선택 최대 진폭
- inspiration/expiration: 1 : 1.2

따라서 기존 구현은 사용자가 요청한 고정 호흡 유도와 다릅니다. 또한 `exhibit_tilo.py`는 명시적으로 데이터 저장이 없고, `ver5.1...py`는 ESP32 PPG 및 motor log만 저장합니다. BioSync EDA/respiration과의 통합은 없었습니다.

## 3. 수정본에서 바뀐 점

- HR 폐루프를 제거하고 baseline RR 기반 고정 target RR 사용
- `느리게`: `target = baseline × (1 - percent/100)`
- `빠르게`: `target = baseline × (1 + percent/100)`
- `cycle = 60 / target`
- 기존 Fourier motion trajectory와 45.8/54.2% phase split 유지
- 상대 최소/최대각 직접 입력
- U2D2 연결 시 현재 위치 저장, 수동/TEST 종료 home 복귀
- BioSync 최신 세션 자동 연결 및 live CSV tail
- baseline 3–5분 marker, 평균 RR 계산, baseline CSV/metadata 저장
- TEST 중 10 Hz 통합 snapshot log
- 조건을 `Static`, `Light`, `Motion`, `Light+Motion`으로 구조화
- hardware-free simulation mode 제공

## 4. 검증 상태

완료:

- Python compile
- 호흡수 변화율 및 cycle 계산 단위 테스트
- Blender 파형 0–1 범위 및 충분한 진폭 테스트
- 12 breaths/min 합성 파형에서 RR 추정 테스트
- CSV incremental tail 테스트
- mock BioSync session으로 baseline → target → TEST CSV/metadata 저장 통합 테스트
- React production build
- 시뮬레이션 서버 HTTP 200 / WebSocket 상태 수신 / 브라우저 렌더링 확인

실제 장비가 있어야 완료할 수 있는 항목:

- 해당 PC의 실제 E4/Zephyr Bluetooth 연결
- 실제 U2D2 COM 포트와 XM540 motor ID 확인
- TILO 기구물에서 입력 각도의 안전 범위와 회전 방향 확인
- TEST END home 복귀의 실제 기계적 여유 확인
- Light 하드웨어 프로토콜 확정 및 출력 연결
