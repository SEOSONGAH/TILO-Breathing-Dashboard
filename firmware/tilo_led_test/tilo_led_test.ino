// LED 배선 테스트: LED가 앞에서부터 하나씩 켜지고, 다 켜지면 5초 유지 후 반복
// 끝나면 반드시 실험용 펌웨어(v1.0: tilo_light_board_34)를 다시 업로드하세요.
#include <Adafruit_NeoPixel.h>

const int LED_PIN = 3;
const int NUM_LEDS = 34;

Adafruit_NeoPixel strip(NUM_LEDS, LED_PIN, NEO_GRB + NEO_KHZ800);

void setup() {
  strip.begin();
  strip.show();
}

void loop() {
  strip.clear();
  strip.show();
  delay(1000);
  for (int i = 0; i < NUM_LEDS; i++) {
    strip.setPixelColor(i, strip.Color(100, 12, 57));  // TILO 색, 절반 밝기
    strip.show();
    delay(300);
  }
  for (int t = 0; t < 100; t++) {   // 5초 동안 같은 색을 계속 다시 보냄
    strip.show();
    delay(50);
  }
}
