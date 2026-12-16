const int relayPin = 9;

void setup() {
  pinMode(relayPin, OUTPUT);
  digitalWrite(relayPin, LOW);

  Serial.begin(115200);
  Serial.println("Relay test starting");
  Serial.println("D9 LOW: relay commanded OPEN; fan should be OFF");
  delay(2000);
}

void loop() {
  digitalWrite(relayPin, HIGH);
  Serial.println("D9 HIGH: relay commanded CLOSED (COM to NO); fan should be ON");
  delay(5000);

  digitalWrite(relayPin, LOW);
  Serial.println("D9 LOW: relay commanded OPEN; fan should be OFF");
  delay(5000);
}
