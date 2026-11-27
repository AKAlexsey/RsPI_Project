#include <esp_now.h>
#include <WiFi.h>

// Replace with your ESP32 #2 MAC!
uint8_t receiverMAC[] = {0x8C, 0x94, 0xDF,
                          0x60, 0xCD, 0xA4};

typedef struct {
  int drone_id;
  char message[50];
  float value;
} DroneMessage;

DroneMessage outMsg;
esp_now_peer_info_t peerInfo;

// ✓ FIXED callback signature:
void onSent(const wifi_tx_info_t *info,
            esp_now_send_status_t status) {
  Serial.print("Send status: ");
  Serial.println(status == ESP_NOW_SEND_SUCCESS
    ? "SUCCESS ✓" : "FAILED ❌");
}

void setup() {
  Serial.begin(115200);
  Serial2.begin(115200, SERIAL_8N1, 3, 1);
  WiFi.mode(WIFI_STA);

  if (esp_now_init() != ESP_OK) {
    Serial.println("ESP-NOW init failed!");
    return;
  }

  esp_now_register_send_cb(onSent);

  memcpy(peerInfo.peer_addr, receiverMAC, 6);
  peerInfo.channel = 0;
  peerInfo.encrypt = false;

  if (esp_now_add_peer(&peerInfo) != ESP_OK) {
    Serial.println("Failed to add peer!");
    return;
  }

  Serial.println("ESP-NOW Sender ready!");
  Serial2.println("ESP-NOW Sender ready!");
}

void loop() {
  outMsg.drone_id = 1;
  strcpy(outMsg.message, "Hello from Drone 1!");
  outMsg.value = 22.5;

  esp_now_send(receiverMAC,
    (uint8_t *)&outMsg, sizeof(outMsg));

  Serial.println("Message sent!");
  Serial2.println("Sent to ESP32 #2");

  if (Serial2.available()) {
    String cmd = Serial2.readString();
    strcpy(outMsg.message, cmd.c_str());
    esp_now_send(receiverMAC,
      (uint8_t *)&outMsg, sizeof(outMsg));
  }

  delay(2000);
}
