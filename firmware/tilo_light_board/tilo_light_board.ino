// TILO light firmware — 대시보드 연동판 (원본 tilo_light_board_original 기반)
//
// 빛 자체(색, 감마, Blender 파형, 부드러운 전환)는 원본과 똑같습니다. 바꾼 것은 연동 부분뿐입니다.
//   1. '?' 응답 정밀도: 주기 소수 3자리, 밝기 소수 1자리 (대시보드가 값을 정확히 확인)
//   2. 워치독: 보드가 2초 이상 멈추면 스스로 재시작 -> 기본 리듬으로 다시 숨 쉬고,
//      대시보드가 다음 호흡 때 설정을 다시 맞춤
//   3. 기본값을 대시보드 기본과 맞춤 (12회/분 x 70% = 8.4회/분, 최저 40%, 최대 100%)
//      -> PC 없이 켜지거나 재시작돼도 실험과 같은 리듬
//   4. 명령 줄 길이 여유 (16 -> 24자)
//
// 대시보드가 쓰는 명령 (115200 baud, 한 줄에 하나):
//   D<초>  주기 + 지금부터 새 주기     M<%> 최대 밝기     F<%> 최저 밝기 (F = M 이면 고정 밝기)
//   S      정지(꺼짐)                  ?    상태: "... period 7.143 s ..." / "max 100.0% ... floor 40.0% ..."
// 손으로 쓰는 명령 (시리얼 모니터):
//   1~5 최저 0/20/50/70/80 %   T 최저 밝기 자동 테스트   B14 휴식 호흡수   P70 유도 비율   G 유도 시작
//   L0~L255 밝기 고정 (3초 뒤 꺼짐)
//
// ⚠ 업로드 전에 대시보드를 닫으세요 (COM 포트를 대시보드가 잡고 있으면 업로드 실패).

#include <avr/wdt.h>

#define USE_NEOPIXEL 1

const int LED_PIN    = 3;
const int NUM_PIXELS = 24;

#if USE_NEOPIXEL
  #include <Adafruit_NeoPixel.h>
  const uint8_t COLOR_R = 200, COLOR_G = 25, COLOR_B = 115;  // 노르스름한 흰색 (실제 보이는 색 기준) — 바꾸지 마세요
  Adafruit_NeoPixel strip(NUM_PIXELS, LED_PIN, NEO_GRB + NEO_KHZ800);
#endif

// ===== 유도 리듬 기본값 (대시보드 기본과 같음) =====
float baselineRR   = 12.0;
float ratioPercent = 70.0;
const bool AUTO_START = true;
const float INHALE_RATIO = 1.0 / 2.2;  // 들숨:날숨 = 1:1.2

// ===== 밝기 기본값 =====
float maxPercent   = 100.0;  // 최대 밝기 (255 기준 %)
float floorPercent = 40.0;   // 최저 밝기 (255 기준 %)

// ===== 최저 밝기 선택지 / 자동 테스트 (파일럿용) =====
const float FLOOR_OPTIONS[] = {0, 20, 50, 70, 80};
const int   FLOOR_COUNT = 5;
const unsigned long TEST_STEP_MS = 20000;
int testIndex = -1;
unsigned long testStart = 0;

// ===== 느낌 조절 (원본과 동일) =====
const float GAMMA      = 2.2;
const float SMOOTH_MS  = 80.0;
const unsigned long TIMEOUT_MS = 3000;
const float IDLE_LEVEL = 0;

float target = 0, current = 0;
float period = 0;
unsigned long cycleStart = 0;
unsigned long lastCommand = 0, lastTick = 0, lastChar = 0;
char buf[24];
uint8_t bufLen = 0;

float highLevel() { return 255.0 * maxPercent / 100.0; }
float lowLevel()  { return 255.0 * min(floorPercent, maxPercent) / 100.0; }

void applyLevel(float level) {
  float corrected = pow(constrain(level, 0, 255) / 255.0, GAMMA);
#if USE_NEOPIXEL
  uint32_t c = strip.Color(COLOR_R * corrected, COLOR_G * corrected, COLOR_B * corrected);
  for (int i = 0; i < NUM_PIXELS; i++) strip.setPixelColor(i, c);
  strip.show();
#else
  analogWrite(LED_PIN, (int)(corrected * 255 + 0.5));
#endif
}

// TILO 원본 Blender 궤적 (대시보드 blender_waveform_normalized와 동일)
// 반환: 1 = 수축(초기 위치), 0 = 최대 팽창
float tiloTrajectory(float pos) {
  float t = constrain(pos, 0, 1) * 10.0;
  float w = PI / 5.0;
  float th = -30.874088;
  th += 28.399587 * cos(w * t) - 14.349339 * sin(w * t);
  th +=  0.189372 * cos(2 * w * t) + 2.217746 * sin(2 * w * t);
  th +=  1.718131 * cos(3 * w * t) + 0.141681 * sin(3 * w * t);
  th += -0.036796 * cos(4 * w * t) + 0.534673 * sin(4 * w * t);
  th +=  0.384801 * cos(5 * w * t) + 0.052438 * sin(5 * w * t);
  return constrain((th + 65.0) / 65.0, 0, 1);
}

float rhythmLevel(unsigned long now) {
  float pos = fmod((now - cycleStart) / 1000.0, period) / period;
  const float SPLIT = 0.458;   // Blender 궤적 안의 들숨/날숨 경계
  float traj = (pos < INHALE_RATIO)
    ? (pos / INHALE_RATIO) * SPLIT
    : SPLIT + (pos - INHALE_RATIO) / (1.0 - INHALE_RATIO) * (1.0 - SPLIT);
  float expansion = 1.0 - tiloTrajectory(traj);   // 팽창할수록 밝게
  return lowLevel() + (highLevel() - lowLevel()) * expansion;
}

void printBrightness() {
  Serial.print("max "); Serial.print(maxPercent, 1);
  Serial.print("% (L"); Serial.print(highLevel(), 0);
  Serial.print(") | floor "); Serial.print(floorPercent, 1);
  Serial.print("% (L"); Serial.print(lowLevel(), 0); Serial.println(")");
}

void startGuide() {
  float targetRR = baselineRR * ratioPercent / 100.0;
  period = 60.0 / targetRR;
  cycleStart = millis();
  lastCommand = 0;
  Serial.print("guide: "); Serial.print(targetRR); Serial.print(" /min, ");
  Serial.print(period, 3); Serial.println(" s per breath");
}

void setFloor(float pct) {
  floorPercent = constrain(pct, 0, 100);
  if (period <= 0) startGuide();
  printBrightness();
}

void handleLine(const char *line) {
  char c = line[0];
  if (c >= '1' && c <= '0' + FLOOR_COUNT && line[1] == 0) {   // 1~5 번호 선택
    testIndex = -1;
    setFloor(FLOOR_OPTIONS[c - '1']);
    return;
  }
  switch (c) {
    case 'T':
      testIndex = 0; testStart = millis();
      Serial.println("=== floor test: 0 -> 20 -> 50 -> 70 -> 80 % (20 s each) ===");
      setFloor(FLOOR_OPTIONS[0]);
      break;
    case 'F': testIndex = -1; setFloor(atof(line + 1)); break;
    case 'M': maxPercent = constrain(atof(line + 1), 1, 100); printBrightness(); break;
    case 'L':
      target = constrain(atoi(line + 1), 0, 255);
      lastCommand = millis();
      period = 0; testIndex = -1;
      break;
    case 'B': baselineRR = constrain(atof(line + 1), 3, 40); startGuide(); break;
    case 'P': ratioPercent = constrain(atof(line + 1), 10, 300); startGuide(); break;
    case 'G': startGuide(); break;
    case 'S': period = 0; target = 0; lastCommand = 0; testIndex = -1; Serial.println("stopped"); break;
    case 'D':
      period = atof(line + 1);
      cycleStart = millis(); lastCommand = 0;
      if (period <= 0) { period = 0; target = 0; }
      Serial.print("period (s): "); Serial.println(period, 3);
      break;
    case '?':
      Serial.print("baseline "); Serial.print(baselineRR);
      Serial.print(" | ratio "); Serial.print(ratioPercent);
      Serial.print("% | period "); Serial.print(period, 3);
      Serial.print(" s | test "); Serial.println(testIndex >= 0 ? "on" : "off");
      printBrightness();
      break;
  }
}

void readSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    lastChar = millis();
    if (c == '\n' || c == '\r') {
      if (bufLen) { buf[bufLen] = 0; handleLine(buf); bufLen = 0; }
    } else if (bufLen < sizeof(buf) - 1) {
      buf[bufLen++] = c;
    }
  }
  if (bufLen && millis() - lastChar > 50) { buf[bufLen] = 0; handleLine(buf); bufLen = 0; }
}

void setup() {
  MCUSR = 0;
  wdt_disable();   // 워치독 재시작 직후 다시 걸리지 않게
#if USE_NEOPIXEL
  strip.begin();
  strip.show();
#else
  pinMode(LED_PIN, OUTPUT);
#endif
  Serial.begin(115200);
  for (int i = 0; i <= 255; i += 5) { applyLevel(i); delay(20); }   // 배선 확인 (켜질 때 한 번)
  for (int i = 255; i >= 0; i -= 5) { applyLevel(i); delay(20); }
  applyLevel(0);
  Serial.println("TILO light ready (dashboard build). ?=status");
  if (AUTO_START) startGuide();
  printBrightness();
  lastTick = millis();
  wdt_enable(WDTO_2S);   // 이후 2초 이상 멈추면 자동 재시작
}

void loop() {
  wdt_reset();
  readSerial();
  unsigned long now = millis();
  float dt = now - lastTick;
  if (dt < 5) return;
  lastTick = now;

  if (testIndex >= 0 && now - testStart >= TEST_STEP_MS) {
    testIndex = (testIndex + 1) % FLOOR_COUNT;
    testStart = now;
    Serial.print("--> step "); Serial.print(testIndex + 1); Serial.print(": ");
    setFloor(FLOOR_OPTIONS[testIndex]);
  }

  if (period > 0) target = rhythmLevel(now);
  else if (lastCommand && now - lastCommand > TIMEOUT_MS) target = IDLE_LEVEL;

  current += (target - current) * (1.0 - exp(-dt / SMOOTH_MS));
  applyLevel(current);
}
