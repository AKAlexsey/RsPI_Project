BOOT_DIR=$(find "/media/$USER" "/run/media/$USER" /mnt -maxdepth 3 -type f -name dietpi.txt 2>/dev/null | while read -r file; do dir=$(dirname "$file"); [ -f "$dir/dietpi-wifi.txt" ] && printf '%s\n' "$dir"; done | head -n 1)

echo "DietPi SD card path found: $BOOT_DIR"

python3 scripts/update_dietpi_config.py config/dietpi.yaml "$BOOT_DIR" --env .env

echo "DietPi config updated successfully."