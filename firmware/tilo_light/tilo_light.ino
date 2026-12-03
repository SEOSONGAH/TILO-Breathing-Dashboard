// TILO light — reference firmware for the dashboard's serial protocol.
// PC sends one line per update at up to 25 Hz:  L<0-255>\n   (115200 baud)
// The dashboard computes the breathing waveform; the board only applies the level.
//
// 이 스케치는 "PWM 핀 하나로 밝기를 조절하는 LED"를 가정한 예시입니다.
// 실제 TILO 조명(NeoPixel 등)에 맞게 applyLevel() 안만 바꿔 주세요.

const int LED_PIN = 9;            // PWM pin
const unsigned long TIMEOUT_MS = 3000;  // PC가 멈추면 마지막 밝기를 유지하다 천천히 기본값으로

int level = 0;
unsigned long lastCommand = 0;

void applyLevel(int value) {
  analogWrite(LED_PIN, value);
  // NeoPixel 예:  strip.setBrightness(value); strip.show();
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  Serial.begin(115200);
  Serial.setTimeout(20);
  applyLevel(0);
}

void loop() {
  if (Serial.available()) {
    String line = Serial.readStringUntil('\n');
    if (line.length() > 1 && line.charAt(0) == 'L') {
      level = constrain(line.substring(1).toInt(), 0, 255);
      applyLevel(level);
      lastCommand = millis();
    }
  }
}
