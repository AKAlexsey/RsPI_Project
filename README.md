# Swarm Intelligence Raspberry Pi Tools

Minimal tooling for preparing DietPi boot configuration files.

## Setup Python environment

### Install virtual-environment support

sudo apt update
sudo apt install python3-venv python3-full

### Create a virtual environment inside the project

python3 -m venv .venv

### Activate environment

source .venv/bin/activate

### Upgrade pip inside the environment

python -m pip install --upgrade pip

### Install your project dependencies

python -m pip install -r requirements.txt

## Install

```bash
python3 -m pip install -r requirements.txt
```

## Configure

Create your private files from the examples:

```bash
cp config/dietpi.example.yaml config/dietpi.yaml
cp .env.example .env
```

Edit `.env` with sensitive values:

```env
WIFI_SSID=WLAN-176194
WIFI_PASSWORD=your-secret-password
```

Use `.env` values inside `config/dietpi.yaml`:

```yaml
files:
  - name: dietpi-wifi.txt configuration
    file_name: dietpi-wifi.txt
    variables:
      - name: aWIFI_SSID[0]
        value: ${WIFI_SSID}
      - name: aWIFI_KEY[0]
        value: ${WIFI_PASSWORD}
```

## Run



Mount the DietPi boot partition.

Select path to the SD card

```bash
./find_config.sh
```

It will return "/path/to/boot", then use it it the script:

```bash
python3 scripts/update_dietpi_config.py config/dietpi.yaml /path/to/boot --env .env
```

Preview changes without writing:

```bash
python3 scripts/update_dietpi_config.py config/dietpi.yaml  /path/to/boot --env .env --dry-run
```

The script updates existing `KEY=value` lines only. If a configured variable is missing, it fails instead of silently appending it.



### Ignore packages

Ignore the following packages which prevent from update

```bash
sudo apt-mark hold firmware-atheros firmware-iwlwifi firmware-mediatek
```

For automation - use boot script `Automation_Custom_PreScript.sh`

It's necesary to put it inside `/boot/` folder 

## Debug

### Ensure that setup finished 

```bash
cat /boot/dietpi/.install_stage
```