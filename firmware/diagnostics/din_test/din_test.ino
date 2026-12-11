// 12V off. Is a chip input hanging on D3? Weak pull-up only (~35k). D5 = empty pin for reference.
// Open wire: rises in a few us and reads 1. Chip attached: clamped low / slow rise.
long rise(int p){ pinMode(p,OUTPUT); digitalWrite(p,LOW); delay(20); noInterrupts(); pinMode(p,INPUT_PULLUP);
  unsigned int n=0; while(!digitalRead(p) && n<3000) n++; interrupts(); if(n<3000) return n*5L;   // ~5 us per loop
  unsigned long t=millis(); while(!digitalRead(p)) if(millis()-t>300) return -1; return 15000+(millis()-t)*1000; }
void setup(){ Serial.begin(115200); pinMode(A0,OUTPUT); digitalWrite(A0,LOW); }
void loop(){ Serial.print("D3_us="); Serial.print(rise(3)); Serial.print(" D5_us="); Serial.print(rise(5)); Serial.print(" D6_us="); Serial.println(rise(6)); pinMode(3,OUTPUT); digitalWrite(3,LOW); delay(150); }
