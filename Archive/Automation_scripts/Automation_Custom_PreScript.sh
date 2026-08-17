#!/bin/bash

# Block unused Wi-Fi firmware packages before DietPi runs APT upgrades.
mkdir -p /etc/apt/preferences.d

cat > /etc/apt/preferences.d/99-block-unused-wifi-firmware <<'EOF'
Explanation: Block unused Wi-Fi firmware packages on Raspberry Pi
Package: firmware-atheros firmware-iwlwifi firmware-mediatek
Pin: version *
Pin-Priority: -1
EOF

# Additionally hold them when they already exist in the base image.
for package in \
    firmware-atheros \
    firmware-iwlwifi \
    firmware-mediatek
do
    if dpkg-query -W -f='${Status}' "$package" 2>/dev/null \
        | grep -q 'install ok installed'
    then
        apt-mark hold "$package" || true
    fi
done

exit 0
