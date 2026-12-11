# TILO 호흡유도 실험 시스템

> **v1.0 (2026-12-11)** — 전체 구조, 펌웨어, LED 고장 기록, 다음 작업은 [docs/V1.0_SYSTEM_GUIDE.md](docs/V1.0_SYSTEM_GUIDE.md)에 있습니다.

mini PC 한 대에서 **관리자 화면**(실험 진행·장치 조작)과 **참가자 화면**(설문·독해 과제)을 함께 돌리는 로컬 시스템입니다. BioSync가 E4/Zephyr 원본을 기록하고, 이 서버가 그 값을 읽으면서 TILO(모터·조명)를 제어하고 구간별 기록과 설문 응답을 저장합니다.

| 화면 | 주소 | 모니터 |
| --- | --- | --- |
| 관리자 | `http://127.0.0.1:5173` | 연구자 모니터 |
| 참가자 | `http://127.0.0.1:5173/p` | 참가자 모니터 (실행 시 자동으로 전체 화면) |

참가자 화면은 1초마다 서버 상태를 확인해 관리자 조작에 맞춰 자동으로 바뀝니다. 참가자에게는 조건 이름과 남은 과제 시간을 보여 주지 않습니다.

## 실행

Windows 10/11. **새 PC에서는 처음 한 번 `install.bat`** 을 더블클릭하세요.

1. GitHub에서 `Code → Download ZIP` 으로 받아 원하는 곳에 압축을 풉니다.
2. `install.bat` 더블클릭 (1~3분): Python 환경(`.venv`)과 패키지를 설치하고, Python이 없으면 uv로 Python 3.12를 받습니다. 수정 BioSync(Release `biosync-e4live`, 약 250MB)를 이 폴더 안 `BioSync/`에 내려받습니다.
3. `run_dashboard.bat` 실행 → 관리자 화면 하단 `설정`에서 Google Sheets 주소를 넣습니다(PC마다 한 번, `tilo_config.json`에 저장).

관리자 화면의 `BioSync 열기`는 이 폴더의 `BioSync/BioSync.exe`(또는 옆 폴더 `BioSync_E4live`)를 자동으로 찾아 바로 엽니다. recordings 폴더도 그 BioSync가 저장하는 곳으로 자동 설정됩니다.

- 실험: `run_dashboard.bat` 더블클릭
- 연습(장비 없이, 가짜 센서 값): `run_simulation.bat` — 결과는 `results_simulation/`에 따로 저장됩니다. 화면 오른쪽 위에 SIMULATION 표시가 뜹니다.

두 bat 파일 모두 서버를 켠 뒤 관리자 화면은 기본 브라우저로, 참가자 화면은 두 번째 모니터에 Edge 키오스크(주소창·탭 없는 전체 화면)로 엽니다. 참가자 화면은 세션 시작 전 "곧 사용자 평가가 시작됩니다"를 보여 줍니다.

- 끝낼 때: 세션 종료 뒤 화면의 `프로그램 종료`를 누르면 서버와 참가자 화면이 함께 닫힙니다. 계속하려면 `다음 참가자`.
- 키오스크 창 닫기: 참가자 모니터에서 `Alt+F4`
- 엉뚱한 모니터에 떴을 때: 그 창을 클릭하고 `Win+Shift+←/→`
- 모니터가 하나뿐이면(노트북 연습) 참가자 화면을 일반 창으로 엽니다.
- 키오스크용 브라우저 프로필은 `.participant_profile/`에 따로 저장됩니다(GitHub에 올라가지 않음).

화면은 빌드가 필요 없는 HTML/JS(`ui/`)입니다. 수정 후 새로고침하면 반영됩니다.

## 실험 진행 순서 (User Eval)

1. **참가자 정보 입력** — ID(P01…)를 넣고 세션 시작. 조건 순서는 무작위 배정(기본) 또는 직접 지정. 참가자 화면에 사전 설문(PSS-10, 연령·성별은 사전 신청에서 수집)이 뜹니다.
2. **장치 연결 및 테스트** — U2D2(모터)·Arduino(조명) 포트를 골라 연결하고 10초 테스트. BioSync를 열어 ● Start를 누르면 호흡 파형·호흡수·심박수·EDA가 들어오는지 항목별로 표시됩니다.
3. **베이스라인 측정** — Start를 누르면 5:00 뒤 자동 종료. 평균 호흡수(MBR)와 목표 호흡수(MBR × 70%)를 계산합니다.
4. **본실험 진행** — 조건마다:
   - 관리자 `START` → 참가자 화면에 **`과제 시작` 버튼**이 뜹니다(관리자 버튼은 `취소`로 바뀜). 참가자가 누르는 순간 기록·TILO·5분 타이머가 함께 시작됩니다.
   - 5:00에 자동 종료 → 참가자 화면에 "과제 시간이 끝났습니다" 5초 → 조건 설문(스트레스 NRS + NASA-TLX).
   - 설문 제출 → 휴식. 관리자 화면에 1:00 타이머(계획서의 기본 휴식)가 돌고, 버튼이 **`대기 종료`** 로 바뀝니다. 1분이 지나도 저절로 넘어가지 않으니 참가자가 안정되면 `대기 종료` → `START`로 다음 조건. 1분 전에 누르면 한 번 확인을 묻습니다. 실제 휴식 시간은 `session.json`의 `rest_after_s`에 남습니다.
   - 네 조건이 끝나면 사후 설문이 자동으로 뜹니다. 마지막에 `세션 종료`.

| 조건 | 모터 | 조명 |
| --- | --- | --- |
| Static | 정지 | 기본 밝기로 고정 |
| Lighting | 정지 | 목표 리듬으로 밝기 변화 |
| Motion | 목표 리듬으로 팽창·수축 | 기본 밝기로 고정 |
| Lighting+Motion | 목표 리듬 | 같은 위상으로 밝기 변화(최대 팽창 = 최대 밝기) |

## 테스트 ID (리허설·저장 점검)

참가자 ID에 **`0000`**을 넣고 세션을 시작하면 테스트 세션이 됩니다(`tilo_config.json`의 `test_participant_id`로 바꿀 수 있음).

- 상단에 빨간 `TEST · 임의 데이터` 표시가 뜨고, 장치·BioSync가 없어도 진행됩니다. 측정(베이스라인·과제)은 **임의 센서 값**으로 기록됩니다.
- 왼쪽 아래 빨간 버튼 하나로 다음 단계로 넘어갑니다: 설문은 임의 응답으로 저장, 베이스라인·과제는 시작/끝내기(참가자 대신 과제 시작 포함), 휴식은 대기 종료, 마지막에 세션 종료. 참가자 화면에서 직접 응답해도 됩니다.
- 과제에서 아무도 답하지 않았으면 끝낼 때 임의 답 5개를 넣습니다(`auto_filled: true`).
- 저장: `results/_test/0000_<시각>/`(매번 새 폴더). Google Sheets는 `test_pre_survey`, `test_blocks`, `test_physio_1hz` 처럼 **`test_` 탭에 따로** 올라가고 행마다 `test: true`가 붙습니다. 실제 참가자 탭은 건드리지 않습니다.
- 실제 ID(P01…)에서는 건너뛰기 버튼이 나오지 않고 서버도 거부합니다.

## 과제 테스트 (과제 난이도 비교)

User Eval 1단계에서 **세션 종류 → 과제 테스트**를 고르고 ID를 넣어 시작합니다. 본실험과 같은 화면·같은 측정으로 진행하되 다음이 다릅니다.

- 사전·사후 설문이 없습니다. 장치 연결 → 베이스라인 → 과제 세 개(무작위 순서, 각 `task_seconds`) → 과제마다 스트레스·NASA-TLX 설문 → 휴식(대기 종료) 순서입니다.
- TILO는 모든 과제에서 **Static**입니다(모터·조명 없이도 진행 가능). 센서와 BioSync는 본실험처럼 필요합니다.
- 과제는 `tasks/task_test_sets.json`에서 읽습니다. 직접 고치지 말고 `tasks/build_task_test_sets.py`를 고친 뒤 `.venv\Scripts\python.exe tasks\build_task_test_sets.py`로 다시 만드세요.
  - **암산 과제**: 경민 님 `arithmetic_adaptive_25sec.html`의 문제 형식입니다. 두 자리 수 세 개 덧셈·뺄셈, 4지선다(키보드 1~4). **제한시간과 정답/오답·정답률 표시는 없습니다**(정답 여부는 서버에서만 채점). 처음 20문항은 원본과 같고, 이어지는 280문항은 같은 형식을 고정 시드로 만든 것이라 모든 참가자가 같은 순서로 풉니다.
  - **독해 과제 (어려움)**: 한국어 위키백과 알찬 글 「주계열」(CC BY-SA 4.0)을 줄여 고친 과학 지문 한 편과 20문항(추론 문항 위주)입니다.
  - **메일 과제**: `tasks/email_set.json`(독해 세트와 같은 형식)을 넣고 위 스크립트를 다시 실행하면 세 번째 과제로 들어갑니다.
- 저장: `results/_tasktest/<ID>_<시각>/`(매번 새 폴더, 본실험 ID와 섞이지 않음). Google Sheets는 `tasktest_blocks`, `tasktest_task_answers`, `tasktest_block_survey`처럼 **`tasktest_` 탭**으로 올라갑니다. 설문 행에는 `task_set`(ARITH / WIKI / EMAIL)이 붙습니다.
- 테스트 ID `0000`으로 시작하면 임의 센서 값과 건너뛰기 버튼으로 리허설할 수 있습니다(저장은 `results/_test/_tasktest/`).

## Pilot (후보 설정 비교)

Tilo Control → **Pilot**. 참가자 ID로 시작 → 장치 연결 → 베이스라인 측정(또는 직접 입력) → 후보 설정(움직임 각도, 빛 밝기 범위)을 하나씩 ▶ 재생 → 끝나면 눈에 띔·편안함·방해감(1–7)과 메모를 입력합니다.

- 재생은 본실험과 같은 파형·목표 리듬(베이스라인 × 목표 %)을 씁니다.
- "보는 방식"(직접 보기 / 독해 중)과 "조명 톤"은 재생마다 함께 기록됩니다.
- 저장: `results/pilot/참가자ID/` — `trials.csv`(재생별 설정·평균 호흡수·평가), 재생별 10 Hz 로그 CSV, 베이스라인 폴더.

## Tilo Control (센서·기록 없이 장치만)

- **Parameter Change** — 목표 비율(기본 70%), 최대 팽창 각도, 조명 밝기, 베이스라인/과제/휴식 시간. 저장하면 본실험에 그대로 적용됩니다(`tilo_config.json`).
- **Motion / Lighting / Motion+Lighting** — 임의의 베이스라인 호흡수와 목표 비율로 바로 움직여 봅니다.

## 저장과 백업

모든 기록은 **먼저 이 PC에** 저장되고, 그다음 Google Sheets로 올라갑니다.

```
results/P01/
  session.json            조건 순서, 단계, 블록별 요약 (단계가 바뀔 때마다 덮어쓰기)
  events.jsonl            단계 전환 시각
  surveys.jsonl           사전·조건별·사후 설문 응답 (제출 즉시 디스크에 기록 후 참가자에게 완료 표시)
  <시각>_P01_baseline/    baseline_log.csv, baseline_metadata.json
  <시각>_P01_b1_<조건>/   test_log.csv(약 10 Hz), metadata.json, task_answers.jsonl
results/_cloud/outbox/    아직 시트에 못 올린 묶음 (인터넷이 돌아오면 자동 재전송)
results/_cloud/sent/      올라간 묶음
```

- 서버가 꺼졌다 켜져도 **같은 ID로 세션 시작**을 누르면 이어서 진행합니다. 중단된 블록은 "aborted"로 남고 같은 조건을 다시 시작합니다.
- 측정 중 센서 값이 5초 넘게 끊기면 화면에 "신호 끊김"이 뜨고 로그의 `sensor_valid`가 False로 남습니다.
- 고주파 원본(ECG, PPG, E4 raw.sqlite)은 BioSync `recordings/`에 그대로 있습니다. 실험 끝에 BioSync에서 ■ Stop을 눌러야 저장이 끝납니다.

### Google Sheets 연결

1. 새 Google 스프레드시트 → 확장 프로그램 → Apps Script → `cloud/Code.gs` 내용을 붙여넣고 저장.
2. 배포 → 새 배포 → 유형 **웹 앱**, 실행 **나**, 액세스 **모든 사용자** → `/exec` 주소 복사.
3. 관리자 화면 1단계 아래 "Google Sheets" 설정에 붙여넣고 `연결 테스트`.

시트 탭: `pre_survey`, `block_survey`, `post_survey`, `baseline`, `blocks`(조건별 생리·과제 요약), `physio_1hz`(초당 호흡수·심박수·EDA), `task_answers`, `sessions`. 식별코드(P01…)만 올라가며 이름·연락처는 다루지 않습니다.

`results/`와 `tilo_config.json`은 `.gitignore`에 들어 있어 GitHub에 올라가지 않습니다. 참가자 데이터는 공개 저장소에 올리지 마세요.

## 실험 전에 교체·확인할 것

- `tasks/arith_sets.json` — 본실험 과제입니다. 암산 4세트(A1~A4, 각 300문항)가 조건마다 하나씩 무작위로 붙습니다. 경민 님 형식으로 고정 시드에서 만들었고, 세트끼리·과제 테스트·경민 님 원본 20문항과 겹치는 문제가 없습니다. 제한시간·정답 표시 없이 `task_seconds` 동안 풉니다. `tasks/build_task_test_sets.py`로 다시 만듭니다. (이전 독해 샘플은 `tasks/reading_sets.json`에 남아 있습니다.)
- `firmware/tilo_light_board_34/` — 지금 Uno에 쓰는 조명 펌웨어(D3)입니다. `firmware/tilo_light/`와 `firmware/tilo_breath_standalone/`은 핀이 다른 예전 예시이니 올리지 마세요. 명령과 LED 교체 방법은 설명서 3·5장을 보세요.
- 화면은 Figma 시안(992×719)을 기준으로 만들었고 창 크기에 맞춰 통째로 확대됩니다. 글꼴(Matemasie, Londrina Shadow, Lilita One, Pretendard — 모두 OFL)은 `ui/fonts/`에, 카드 사진과 화살표는 `ui/assets/`에 들어 있어 인터넷 없이도 같은 모습으로 보입니다.
- 모터 각도: 음수 = 팽창, 0° = 연결 순간의 위치. 기본값은 0°↔−40°, 조명은 평소(Static) 60%·호흡 40~100%입니다. **본실험은 Static 40%** 이므로 새 PC에서는 `tilo_config.example.json`을 `tilo_config.json`으로 복사해 쓰세요. 새 기구에서는 −10°부터 확인하세요.
- **EDA**: 원본 BioSync는 E4 `gsr.csv`를 ■ Stop 때에야 만들기 때문에 측정 중 EDA가 비어 있습니다. **수정 BioSync**(GitHub Release `biosync-e4live`의 `BioSync_E4live.zip`, 파일럿 때 쓴 버전)를 쓰면 측정 중 `e4/live_status.json`을 쓰고, 이 서버가 그 값을 읽어 화면과 로그(`eda_us`, `eda_source=live_status`)에 기록합니다. 원본 BioSync에서는 지금처럼 비어 있으므로 "EDA가 들어와야만 측정 시작 허용"은 기본으로 꺼 두었습니다. BioSync 화면도 EDA를 "rough µS"로 표기하며, 파일럿 기록의 EDA는 약 0.025 µS 단위로만 변합니다. EDA를 분석에 쓰려면 `raw.sqlite`를 보관해 두고 재디코딩을 검토하세요.
- **구간별 원본 복사**: 베이스라인·과제가 끝나면 그 구간의 BioSync 원본(`hr.csv`, `ecg.csv`, `breathing.csv`, E4 `live_samples.jsonl`)을 `wall_time` 기준으로 잘라 해당 결과 폴더의 `sensor_segments/`에 복사합니다(`interval.json`에 행 수 기록). 로그에는 각 센서 샘플의 원래 시각(`*_source_time`)도 함께 남습니다.
- **센서 확인**: 측정 시작 조건에 Zephyr ECG 수신도 포함됩니다. BioSync에서 새로 ● Start하면 최신 세션에 자동으로 연결됩니다.

## 구성

- `dashboard_server.py` — 장치 루프(BioSync CSV 읽기, Dynamixel, 조명), WebSocket(관리자)
- `tilo_hub.py` — 세션 흐름, 참가자 API, 로컬 저장, Sheets 업로드 대기열
- `ui/` — 관리자(`admin.*`)·참가자(`participant.html`) 화면
- `web/` — 이전 React 화면(더 이상 쓰지 않음)
- `tests/` — `python -m unittest discover -s tests`
