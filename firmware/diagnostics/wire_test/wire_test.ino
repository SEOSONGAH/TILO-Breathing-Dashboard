// Wire continuity D3 -> strip DIN -> A0, sampled ~9 kHz. 12V must be off.
const int P = 3;
void setup(){ Serial.begin(115200); pinMode(P, OUTPUT); pinMode(A0, INPUT_PULLUP); }
void loop(){
  digitalWrite(P, HIGH); delay(2); int hi = analogRead(A0); hi = analogRead(A0);
  digitalWrite(P, LOW);  delay(2); analogRead(A0);
  unsigned long t = millis(); long n=0, open_=0, sum=0; int mx=0;
  while (millis()-t < 400) { int v = analogRead(A0); n++; sum+=v; if (v>mx) mx=v; if (v>200) open_++; }
  Serial.print("HIGH="); Serial.print(hi*5.0/1023,2);
  Serial.print(" LOWavg="); Serial.print(sum/n*5.0/1023,2);
  Serial.print(" LOWmax="); Serial.print(mx*5.0/1023,2);
  Serial.print(" open%="); Serial.println(100.0*open_/n,1);
}
