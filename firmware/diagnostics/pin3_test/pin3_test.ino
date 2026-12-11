// D3 health check. Jumper D3-A0. No LED output protocol.
const int P = 3;
int avg(int pin){ long s=0; analogRead(pin); for(int i=0;i<32;i++) s+=analogRead(pin); return s/32; }
void row(const char*n){ delay(20); Serial.print(n); Serial.print(" A0="); Serial.print(avg(A0)*5.0/1023.0,2); Serial.print("V D3read="); Serial.println(digitalRead(P)); }
void setup(){ Serial.begin(115200); }
void loop(){
  pinMode(A0, INPUT);
  pinMode(P, OUTPUT);
  digitalWrite(P, HIGH); row("HIGH        ");
  digitalWrite(P, LOW);  row("LOW         ");
  pinMode(A0, INPUT_PULLUP); row("LOW+A0pullup");   // ~0V only if the jumper is really there
  pinMode(A0, INPUT);
  pinMode(P, INPUT_PULLUP); row("D3 pullup   ");
  pinMode(P, INPUT);
  int bad = 0;                                      // fast toggling, read back 10000 times
  pinMode(P, OUTPUT);
  for (int i=0;i<10000;i++){ digitalWrite(P, i&1); delayMicroseconds(3); if (digitalRead(P)!=(i&1)) bad++; }
  digitalWrite(P, LOW); pinMode(P, INPUT);
  Serial.print("toggle errors="); Serial.println(bad);
  Serial.println("--");
  delay(700);
}
