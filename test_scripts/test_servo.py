import lgpio
import time

# Open GPIO chip
h = lgpio.gpiochip_open(0)

# GPIO18 as output
SERVO_PIN = 18
lgpio.gpio_claim_output(h, SERVO_PIN)

def set_angle(angle):
    """
    Move servo to angle (0-180°)
    Uses software PWM at 50Hz
    """
    # Calculate pulse width
    # 0°=1ms, 90°=1.5ms, 180°=2ms
    pulse_ms = 1.0 + (angle / 180.0)
    duty_us = int(pulse_ms * 1000)  # microseconds

    # Send PWM pulse
    lgpio.tx_servo(h, SERVO_PIN, duty_us)
    time.sleep(0.5)

try:
    print("Servo test starting...")

    print("Open (0°)")
    set_angle(0)
    time.sleep(1)

    print("Center (90°)")
    set_angle(90)
    time.sleep(1)

    print("Closed (180°)")
    set_angle(180)
    time.sleep(1)

    print("Back to open")
    set_angle(0)
    time.sleep(1)

    print("Done!")

except KeyboardInterrupt:
    print("Stopped!")

finally:
    lgpio.tx_servo(h, SERVO_PIN, 0)  # Stop PWM
    lgpio.gpiochip_close(h)
