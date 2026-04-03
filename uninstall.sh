#!/usr/bin/env bash
# uninstall.sh — Remove Blue Yeti Control Panel
set -euo pipefail

echo "Uninstalling Blue Yeti Control Panel…"

sudo rm -rf /opt/blueyeti
sudo rm -f /usr/local/bin/blueyeti-cli
sudo rm -f /usr/local/bin/blueyeti-gui
sudo rm -f /etc/udev/rules.d/70-blueyeti.rules
sudo rm -f /usr/share/applications/blueyeti.desktop
systemctl --user disable blueyeti-autoconfig.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/blueyeti-autoconfig.service"

sudo udevadm control --reload-rules

echo "✓ Uninstalled. Config preserved at ~/.config/blueyeti/"
