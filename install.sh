#!/usr/bin/env bash
# install.sh — Blue Yeti Control Panel installer for Linux Mint / Ubuntu / Debian
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="/opt/blueyeti"
BIN_CLI="/usr/local/bin/blueyeti-cli"
BIN_GUI="/usr/local/bin/blueyeti-gui"
UDEV_RULE="/etc/udev/rules.d/70-blueyeti.rules"
DESKTOP_FILE="/usr/share/applications/blueyeti.desktop"
SERVICE_DIR="$HOME/.config/systemd/user"

echo "╔══════════════════════════════════════════════╗"
echo "║   Blue Yeti Control Panel — Linux Installer  ║"
echo "╚══════════════════════════════════════════════╝"
echo

# ---- Check deps -----------------------------------------------------------
echo "[1/6] Checking dependencies…"

if ! command -v python3 &>/dev/null; then
    echo "  ERROR: python3 not found. Install with: sudo apt install python3"
    exit 1
fi

PYVER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
echo "  Python: $PYVER"

# Check for tkinter
if ! python3 -c "import tkinter" &>/dev/null; then
    echo "  tkinter not found. Installing…"
    sudo apt install -y python3-tk
fi

# Check for amixer (alsa-utils)
if ! command -v amixer &>/dev/null; then
    echo "  amixer not found. Installing alsa-utils…"
    sudo apt install -y alsa-utils
fi

echo "  ✓ All dependencies satisfied"
echo

# ---- Install application --------------------------------------------------
echo "[2/6] Installing application to $INSTALL_DIR…"
sudo mkdir -p "$INSTALL_DIR"
sudo cp -r "$SCRIPT_DIR/blueyeti" "$INSTALL_DIR/"

# Create CLI launcher
sudo tee "$BIN_CLI" > /dev/null << 'LAUNCHER'
#!/usr/bin/env bash
PYTHONPATH="/opt/blueyeti" exec python3 -m blueyeti.cli "$@"
LAUNCHER
sudo chmod +x "$BIN_CLI"

# Create GUI launcher
sudo tee "$BIN_GUI" > /dev/null << 'LAUNCHER'
#!/usr/bin/env bash
PYTHONPATH="/opt/blueyeti" exec python3 -m blueyeti.gui "$@"
LAUNCHER
sudo chmod +x "$BIN_GUI"

echo "  ✓ Installed"
echo

# ---- udev rules -----------------------------------------------------------
echo "[3/6] Installing udev rules for non-root HID access…"
sudo cp "$SCRIPT_DIR/70-blueyeti.rules" "$UDEV_RULE"
sudo udevadm control --reload-rules
sudo udevadm trigger
echo "  ✓ udev rules installed and reloaded"
echo "    (You may need to unplug and replug the Yeti for rules to take effect)"
echo

# ---- Desktop entry --------------------------------------------------------
echo "[4/6] Creating desktop entry…"
sudo tee "$DESKTOP_FILE" > /dev/null << EOF
[Desktop Entry]
Name=Blue Yeti Control
Comment=Control your Blue Yeti microphone
Exec=$BIN_GUI
Icon=audio-input-microphone
Terminal=false
Type=Application
Categories=AudioVideo;Audio;Settings;
Keywords=microphone;yeti;blue;audio;sidetone;
EOF
echo "  ✓ Desktop entry created (find it in your app menu)"
echo

# ---- Systemd auto-config service (optional) --------------------------------
echo "[5/6] Installing auto-config service (optional)…"
mkdir -p "$SERVICE_DIR"
cp "$SCRIPT_DIR/blueyeti-autoconfig.service" "$SERVICE_DIR/"
echo "  To auto-disable sidetone on login, run:"
echo "    systemctl --user enable blueyeti-autoconfig.service"
echo "    systemctl --user start blueyeti-autoconfig.service"
echo

# ---- Done ------------------------------------------------------------------
echo "[6/6] ✓ Installation complete!"
echo
echo "  Usage:"
echo "    blueyeti-gui              Launch the control panel"
echo "    blueyeti-cli status       Show current mic state"
echo "    blueyeti-cli sidetone off Disable audio feedback"
echo "    blueyeti-cli --help       Full CLI reference"
echo
echo "  Quick fix for audio feedback:"
echo "    blueyeti-cli sidetone off"
echo
