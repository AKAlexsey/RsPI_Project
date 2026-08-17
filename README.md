# Swarm Intelligence Raspberry Pi Tools

Minimal tooling for preparing DietPi boot configuration files.


## Setup Python environment and ToF Sensors.

```
sudo apt update && \
    sudo apt install python3-venv python3-full && \
    python3 -m venv .venv && \
    source .venv/bin/activate && \
    python -m pip install --upgrade pip && \
    pip3 install vl53l5cx-ctypes --break-system-packages && \
    sudo apt install -y i2c-tools
```

### Install virtual-environment support

sudo apt update
sudo apt install python3-venv python3-full

### Create a virtual environment inside the project

python3 -m venv .venv

### Activate environment

source .venv/bin/activate

### Upgrade pip inside the environment

python -m pip install --upgrade pip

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


## helpful commants

### Fix SD card

```
# Snow devices. For eample sda2   -    ext4 
lsblk -f 

# Fix
sudo e2fsck -f -y /dev/sda2
```

## Connect USB ssh

### Find USB

```
ip addr list
```

### Connect dropbear.service

**Run in Root folder**

Add USB network configuration

```
kate ./etc/network/interfaces
```

Add:

```
# Location: /etc/network/interfaces
# Please modify network settings via: dietpi-config
# Or create your own drop-ins in: /etc/network/interfaces.d/

source interfaces.d/*

# Ethernet
# Disabled unless an Ethernet adapter is connected.
iface eth0 inet dhcp

# Wi-Fi
allow-hotplug wlan0
iface wlan0 inet dhcp
    wireless-power off
    wpa-conf /etc/wpa_supplicant/wpa_supplicant.conf

# USB Ethernet gadget
allow-hotplug usb0
iface usb0 inet static
    address 10.42.0.2
    netmask 255.255.255.0
```

Hardcode configuration for SSH

```
sudo tee ./etc/network/interfaces.d/usb0 >/dev/null <<'EOF'
allow-hotplug usb0
iface usb0 inet static
    address 10.42.0.2
    netmask 255.255.255.0
EOF
```

Check service sonfiguration
```
kate  ./usr/lib/systemd/system/dropbear.service  
```

```
sudo ln -s ./usr/lib/systemd/system/dropbear.service ./etc/systemd/system/multi-user.target.wants/dropbear.service
```

Configure default values

sudo tee ./etc/default/dropbear >/dev/null <<'EOF'
DROPBEAR_PORT=22
DROPBEAR_EXTRA_ARGS=""
EOF


Setup startup service 

```
sudo tee ./etc/systemd/system/usb-gadget-network.service >/dev/null <<'EOF'
[Unit]
Description=Configure Raspberry Pi USB gadget network
After=systemd-modules-load.service
Before=dropbear.service
Wants=dropbear.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'for i in $(seq 1 30); do [ -e /sys/class/net/usb0 ] && break; sleep 1; done; /usr/sbin/ip link set usb0 up; /usr/sbin/ip address replace 10.42.0.2/24 dev usb0'
ExecStop=/usr/sbin/ip link set usb0 down

[Install]
WantedBy=multi-user.target
EOF
```

Setup service on RSPI

```
sudo ln -sf \
  ./etc/systemd/system/usb-gadget-network.service \
  ./etc/systemd/system/multi-user.target.wants/usb-gadget-network.service
```

Setup configuration

```
sudo tee ./etc/systemd/syste
m/dropbear.service.d/usb-network.conf >/dev/null <<'EOF'
[Unit]
After=usb-gadget-network.service
Requires=usb-gadget-network.service
EOF
```