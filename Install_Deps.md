# Install ToF sensors


sudo raspi-config

Interface Options → I2C → Enable, then reboot.

Bump the I²C speed for the VL53L5CX firmware upload (add to /boot/firmware/config.txt):

dtparam=i2c_arm=on,i2c_arm_baudrate=1000000


sudo apt install -y i2c-tools
i2cdetect -y 1

i2cset -y 1 0x70 0x01    # select channel 0
i2cdetect -y 1            # expect 0x29 to appear

i2cset -y 1 0x70 0x02    # channel 1
i2cdetect -y 1


pip3 install vl53l5cx-ctypes --break-system-packages


# Install 



