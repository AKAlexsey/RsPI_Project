import serial
import time
import threading

uart = serial.Serial(
    port='/dev/serial0',
    baudrate=115200,
    timeout=1
)

def read_loop():
    """Continuously read from ESP32"""
    while True:
        if uart.in_waiting:
            line = uart.readline().decode('utf-8').strip()
            if line:
                print(f"ESP32 → Pi: {line}")

# Start reader in background thread
t = threading.Thread(target=read_loop, daemon=True)
t.start()

print("Type message and press Enter to send to ESP32")
print("Ctrl+C to stop\n")

try:
    while True:
        msg = input("Pi → ESP32: ")
        uart.write((msg + '\n').encode('utf-8'))

except KeyboardInterrupt:
    print("\nDone!")
    uart.close()
