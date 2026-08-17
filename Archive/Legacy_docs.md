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