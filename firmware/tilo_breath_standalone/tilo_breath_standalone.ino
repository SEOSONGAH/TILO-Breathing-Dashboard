// TILO light — standalone breathing test (no PC, no serial).
// Purpose: check whether the flicker comes from the PC->Arduino serial stream or from the LED/power side.
// If this sketch breathes smoothly, the flicker is caused by the serial protocol; if it still flickers,
// look at power / wiring / the strip itself.
//
// 아래 네 값만 실제 TILO 조명에 맞게 바꿔 주세요.
#include <Adafruit_NeoPixel.h>

const int LED_PIN = 6;          // 스트립 데이터 핀 (DIN)
const int NUM_LEDS = 30;        // LED 개수
const uint8_t BASE_R = 255, BASE_G = 180, BASE_B = 100;  // 정해 둔 따뜻한 흰색 (최대 밝기일 때 색)

// Breathing settings: L1 candidate = 100 % <-> 60 %, 8.4 breaths/min (12 x 70 %)
const float LEVEL_MAX = 1.00;
const float LEVEL_MIN = 0.60;
const float CYCLE_S = 60.0 / 8.4;          // 7.14 s per breath
const float INSPIRATION_FRACTION = 0.458;  // same split as the dashboard's main-study waveform
const float GAMMA = 2.2;

Adafruit_NeoPixel strip(NUM_LEDS, LED_PIN, NEO_GRB + NEO_KHZ800);

// 0 -> 1 -> 0 over one breath, smooth (half-cosine up during inhale, down during exhale)
float breath(float phase) {
  if (phase < INSPIRATION_FRACTION) {
    float t = phase / INSPIRATION_FRACTION;
    return 0.5 - 0.5 * cos(PI * t);
  }
  float t = (phase - INSPIRATION_FRACTION) / (1.0 - INSPIRATION_FRACTION);
  return 0.5 + 0.5 * cos(PI * t);
}

void setup() {
  strip.begin();
  strip.show();
}

void loop() {
  float phase = fmod(millis() / 1000.0, CYCLE_S) / CYCLE_S;
  // interpolate in perceived brightness, then convert to LED duty (same idea as the dashboard)
  float pMin = pow(LEVEL_MIN, 1.0 / GAMMA), pMax = pow(LEVEL_MAX, 1.0 / GAMMA);
  float level = pow(pMin + (pMax - pMin) * breath(phase), GAMMA);
  // scale each channel from the base colour (never strip.setBrightness(), which is lossy)
  uint32_t c = strip.Color((uint8_t)(BASE_R * level + 0.5), (uint8_t)(BASE_G * level + 0.5),
                           (uint8_t)(BASE_B * level + 0.5));
  for (int i = 0; i < NUM_LEDS; i++) strip.setPixelColor(i, c);
  strip.show();
  delay(10);
}
