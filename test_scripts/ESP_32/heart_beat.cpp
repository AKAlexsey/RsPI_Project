// Upload this to ESP32 via Arduino IDE
// Simple UART echo test
// Version for second ESP32

void setup() {
  Serial.begin(115200);  // USB (for monitoring)
  Serial2.begin(115200, SERIAL_8N1, 3, 1);
  // RX=GPIO3, TX=GPIO1

  Serial.println("3# ESP32 ready!");
  Serial2.println("3# Hello from ESP32!");
}

void loop() {
  // Echo anything received from Pi
  if (Serial2.available()) {
    String msg = Serial2.readString();
    Serial.println("3# Pi sent: " + msg);
    Serial2.println("3# ESP32 got: " + msg);
  }

  // Send heartbeat every 2 seconds
  static unsigned long last = 0;
  if (millis() - last > 2000) {
    Serial2.println("3# ESP32 heartbeat");
    last = millis();
  }
}
