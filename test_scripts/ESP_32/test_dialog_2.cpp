#include <esp_now.h>
#include <WiFi.h>

// MAC address of ESP32 #1 (sender)
uint8_t senderMAC[] = {0x8C, 0x94, 0xDF,
                        0x8F, 0x36, 0x08};

// Message structure (must match sender!)
typedef struct {
  int drone_id;
  char message[50];
  float value;
} DroneMessage;

DroneMessage inMsg;

// Callback when message received
void onReceive(const esp_now_recv_info_t *info,
               const uint8_t *data, int len) {
  memcpy(&inMsg, data, sizeof(inMsg));

  // Print to Serial Monitor
  Serial.println("=== Message received! ===");
  Serial.print("Drone ID: ");
  Serial.println(inMsg.drone_id);
  Serial.print("Message: ");
  Serial.println(inMsg.message);
  Serial.print("Value: ");
  Serial.println(inMsg.value);

  // Forward to Raspberry Pi via UART
  Serial2.print("DRONE:");
  Serial2.print(inMsg.drone_id);
  Serial2.print("|MSG:");
  Serial2.print(inMsg.message);
  Serial2.print("|VAL:");
  Serial2.println(inMsg.value);
}

void setup() {
  Serial.begin(115200);
  Serial2.begin(115200, SERIAL_8N1, 3, 1);
  WiFi.mode(WIFI_STA);

  // Print own MAC address
  Serial.print("ESP32 #2 MAC: ");
  Serial.println(WiFi.macAddress());

  if (esp_now_init() != ESP_OK) {
    Serial.println("ESP-NOW init failed!");
    return;
  }

  esp_now_register_recv_cb(onReceive);

  Serial.println("ESP-NOW Receiver ready!");
  Serial2.println("ESP-NOW Receiver ready!");
}

void loop() {
  // Forward any Pi commands to Serial Monitor
  if (Serial2.available()) {
    String cmd = Serial2.readString();
    Serial.println("Pi says: " + cmd);
  }
  delay(100);
}
