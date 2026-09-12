# Swarm Intelligence Raspberry Pi Tools

Minimal tooling for preparing DietPi boot configuration files.


## Setup Python environment and ToF Sensors.

Install deps 

```
sudo apt update && \
    sudo apt install python3-venv python3-full && \
    sudo apt install -y i2c-tools && \
    python -m pip install --upgrade pip && \ 
    python3 -m venv .venv && \
    source .venv/bin/activate && \
    pip3 install numpy && \
    pip3 install vl53l5cx-ctypes --break-system-packages
```

Setup i2c interfaces

```
i2cset -y 1 0x70 0x01
i2cset -y 1 0x70 0x02 

# Check they setup
i2cdetect -y 1
```

# Install ToF sensors


sudo raspi-config

Interface Options → I2C → Enable, then reboot.

Bump the I²C speed for the VL53L5CX firmware upload (add to /bootfs/config.txt):

```
dtparam=i2c_arm=on,i2c_arm_baudrate=400000
```

Ensure that it setup

```
grep i2c_arm /boot/firmware/config.txt
```


sudo apt install -y i2c-tools
i2cdetect -y 1

i2cset -y 1 0x70 0x01    # select channel 0
i2cdetect -y 1            # expect 0x29 to appear

i2cset -y 1 0x70 0x02    # channel 1
i2cdetect -y 1


pip3 install vl53l5cx-ctypes --break-system-packages

### Testing

script test_scripts/test_tof.py

Install Numpy as it used to numalize Array of paramters

Inside virtual environment

```
pip3 install numpy
```

Run test 

```
source .venv/bin/activate


timeout --signal=SIGKILL 30 python3 scripts/test_tof.py

timeout --signal=SIGKILL 30 python3 scripts/test_tof_4x4.py 700


timeout --signal=SIGKILL 30 python3 scripts/test_tof_4x4_test.py
```

### Test servo

Install dependencies

```
// Install library specific configuration for Python. To compile C packages
sudo apt update

sudo apt install swig python3-dev python3.13-dev python3-lgpio liblgpio-dev -y 



// Install library

pip3 install lgpio
```

### Test ESP 32

Install dependencies

```
// Install Arduino IDE

// Necessary for running IDE
sudo apt install libfuse2t64
```

Enable UART hardware

```
# Check if UART enabled
sudo raspi-config

# Interface Options
# → Serial Port
# → "Would you like login shell over serial?" → NO
# → "Would you like serial port hardware enabled?" → YES
# → Finish → Reboot

sudo reboot
```

Install libraries for testing

```
# Check if already installed
python3 -c "import serial; print('pyserial OK!')"

# If not installed:
pip3 install pyserial

# Or system-wide:
sudo apt install python3-serial -y
```


