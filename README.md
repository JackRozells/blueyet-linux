# 🎙 Blue Yeti Control Panel for Linux

A native control application for the Blue Yeti USB microphone on Linux Mint (and other Debian/Ubuntu-based distros). Provides full control over **sidetone (audio feedback)**, gain, polar pattern, mute, and headphone volume — all the features normally locked behind Blue's Windows/macOS software.

## The Problem

The Blue Yeti has no official Linux driver or control software. On Linux:
- **Sidetone/audio feedback** can't be turned off through any standard UI
- Polar pattern switching requires the physical knob
- Gain and headphone volume are buried in ALSA mixer commands
- No presets or persistent configuration

This tool solves all of that.

## Features

| Feature | GUI | CLI |
|---|---|---|
| Disable sidetone (audio feedback) | ✅ | ✅ |
| Microphone gain control | ✅ | ✅ |
| Headphone volume | ✅ | ✅ |
| Polar pattern selection | ✅ | ✅ |
| Mute toggle | ✅ | ✅ |
| Presets (streaming, podcast, etc.) | ✅ | ✅ |
| Auto-apply settings on login | — | ✅ (systemd) |
| Live state monitoring | — | ✅ |
| Settings persistence | ✅ | ✅ |
| Auto-detect device on plug-in | ✅ | — |

## Supported Devices

- Blue Yeti (original, VID `0xB58E`)
- Blue Yeti Nano
- Blue Yeti X
- Logitech-branded Blue Yeti variants (VID `0x046D`, post-acquisition)

## Quick Start

```bash
git clone <this-repo> blueyeti-linux
cd blueyeti-linux
chmod +x install.sh
./install.sh
```

Then immediately disable audio feedback:
```bash
blueyeti-cli sidetone off
```

Or launch the GUI:
```bash
blueyeti-gui
```

## Requirements

- **Linux Mint**, Ubuntu, Debian, or derivatives
- Python 3.8+
- `tkinter` (for GUI — auto-installed by installer)
- `alsa-utils` (for `amixer` — auto-installed by installer)
- No pip packages required — uses only the stdlib + system tools

## Installation

### Automatic

```bash
chmod +x install.sh
./install.sh
```

This installs:
1. Application to `/opt/blueyeti/`
2. CLI at `/usr/local/bin/blueyeti-cli`
3. GUI at `/usr/local/bin/blueyeti-gui`
4. udev rules for non-root HID access
5. Desktop entry (shows up in your app menu)
6. Optional systemd service for auto-config on login

### Manual

If you prefer not to use the installer:

```bash
# 1. Install udev rules (REQUIRED for HID control)
sudo cp 70-blueyeti.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger
# Unplug and replug the Yeti

# 2. Run directly
python3 -m blueyeti.cli status
python3 -m blueyeti.gui
```

## CLI Reference

```bash
# Check connection and current state
blueyeti-cli status

# Disable audio feedback completely
blueyeti-cli sidetone off
blueyeti-cli sidetone 0

# Set sidetone to a specific level (0-255)
blueyeti-cli sidetone 64

# Adjust gain
blueyeti-cli gain 128

# Set polar pattern
blueyeti-cli pattern cardioid
blueyeti-cli pattern stereo
blueyeti-cli pattern omni
blueyeti-cli pattern bidirectional

# Mute control
blueyeti-cli mute          # toggle
blueyeti-cli mute on
blueyeti-cli mute off

# Headphone volume
blueyeti-cli volume 200

# Presets
blueyeti-cli presets       # list available
blueyeti-cli preset streaming
blueyeti-cli preset podcast

# Diagnostics
blueyeti-cli diag

# Live monitoring (shows state changes in real-time)
blueyeti-cli monitor
```

## Auto-Disable Sidetone on Login

To automatically turn off audio feedback every time you log in:

```bash
# Enable the systemd user service
systemctl --user enable blueyeti-autoconfig.service
systemctl --user start blueyeti-autoconfig.service
```

To customize what happens on login, edit `~/.config/systemd/user/blueyeti-autoconfig.service` and change the `ExecStart` line.

## How It Works

The Blue Yeti exposes two control interfaces over USB:

1. **ALSA Mixer** — The Yeti registers as a standard USB Audio Class device. ALSA exposes mixer controls (Sidetone, Speaker, Mic/Capture) that can be set via `amixer`. This is the most reliable path for sidetone and volume control.

2. **USB HID** — The physical knobs and buttons communicate via HID feature reports over a `hidraw` device. This is used for polar pattern switching, mute state, and gain readback. The tool sends/receives raw HID feature reports via `ioctl` on `/dev/hidrawN`.

The application uses ALSA as the primary control path (more reliable across firmware versions) and falls back to HID when ALSA controls aren't available.

### Protocol Details

The HID feature report layout (standard Blue Yeti firmware):

| Byte | Function | Range |
|------|----------|-------|
| 0 | Report ID | 0x00 |
| 1 | Gain | 0–255 |
| 2 | Polar Pattern | 0=Stereo, 1=Cardioid, 2=Omni, 3=Bi |
| 3 | Mute | 0=Unmuted, 1=Muted |
| 4 | Sidetone | 0–255 (not all FW) |

*Note: Report layout can vary by firmware version. The tool probes multiple report sizes during detection.*

## Troubleshooting

### "No Blue Yeti detected"

1. **Check USB connection**: `lsusb | grep -i "blue\|b58e\|046d"`
2. **Install udev rules**: `sudo cp 70-blueyeti.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules`
3. **Replug the microphone** after installing udev rules
4. **Check permissions**: `ls -la /dev/hidraw*` — should show `crw-rw-rw-`

### Sidetone control doesn't work

1. Check which ALSA controls your Yeti exposes: `amixer -c <card_num> scontrols`
2. Run diagnostics: `blueyeti-cli diag`
3. Some firmware versions don't expose a dedicated "Sidetone" ALSA control. The tool falls back to using the "Speaker" control, which affects both sidetone and headphone output on those variants.
4. Try setting via ALSA directly: `amixer -c <card> sset 'Sidetone' 0%`

### Pattern switching doesn't work

Pattern switching requires HID access. Make sure:
1. udev rules are installed
2. You can read the HID device: `cat /dev/hidrawN` (should not give "Permission denied")
3. Run `blueyeti-cli diag` and check that `hid_path` is not null

### Finding your ALSA card number

```bash
cat /proc/asound/cards | grep -i yeti
# or
aplay -l | grep -i yeti
```

## Uninstall

```bash
chmod +x uninstall.sh
./uninstall.sh
```

## Architecture

```
blueyeti-linux/
├── blueyeti/
│   ├── __init__.py        # Package init
│   ├── device.py          # Core: ALSA + HID device communication
│   ├── gui.py             # Tkinter GUI application
│   └── cli.py             # Command-line interface
├── 70-blueyeti.rules      # udev rules for HID access
├── blueyeti-autoconfig.service  # systemd user service
├── install.sh             # Automated installer
├── uninstall.sh           # Automated uninstaller
└── README.md
```

## License

MIT
