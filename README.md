# 🎙 Blue Yeti Control Panel for Linux

A native control application for the Blue Yeti USB microphone on Linux Mint (and other Debian/Ubuntu-based distros). Controls **sidetone (audio feedback)**, recording gain, mute, and headphone volume — settings normally locked behind Blue's Windows/macOS software.

## The Problem

The Blue Yeti has no official Linux driver or control software. On Linux:
- **Sidetone/audio feedback** can't be turned off through any standard UI
- Polar pattern switching requires the physical knob
- Gain and headphone volume are buried in ALSA mixer commands
- No presets or persistent configuration

This tool solves all of that except the pattern knob: no model's USB pattern control has been verified yet (see [How It Works](#how-it-works)).

## Features

| Feature | GUI | CLI |
|---|---|---|
| Disable sidetone (audio feedback) | ✅ | ✅ |
| Microphone gain control | ✅ | ✅ |
| Headphone volume | ✅ | ✅ |
| Polar pattern selection | — (use the knob) | — (use the knob) |
| Mute toggle | ✅ | ✅ |
| Presets (streaming, podcast, etc.) | ✅ | ✅ |
| Auto-apply settings on login | — | ✅ (systemd) |
| Live state monitoring | — | ✅ |
| Settings persistence | ✅ | — |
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

# Turn sidetone on at a level (dB, or % of its range)
blueyeti-cli sidetone -20dB
blueyeti-cli sidetone 30%
blueyeti-cli sidetone on       # at its current level

# Recording gain (original Yeti: -8 to +14 dB)
blueyeti-cli gain 3dB
blueyeti-cli gain 50%

# Mute recording (sidetone is separate)
blueyeti-cli mute          # toggle
blueyeti-cli mute on
blueyeti-cli mute off

# Headphone volume (original Yeti: -40 to 0 dB)
blueyeti-cli volume -12dB

# Presets
blueyeti-cli presets       # list available, with what each sets
blueyeti-cli preset streaming
blueyeti-cli preset podcast

# Diagnostics
blueyeti-cli diag

# Live monitoring (shows state changes in real-time)
blueyeti-cli monitor
```

Levels need a unit: `dB`, or `%` of the control's range. Plain numbers such as `128` (the old 0–255 scale) are rejected rather than guessed at; `sidetone 0` still means off. The mic snaps each level to its nearest hardware step, and `status` shows the result.

Presets change only the settings they list: `silent_monitor` just turns the sidetone off. When a preset names a polar pattern, the CLI tells you where to turn the knob.

## GUI Settings

The GUI saves your levels to `~/.config/blueyeti/settings.json` and restores them each time it connects to the mic. Mute is not restored. Settings saved by older versions, which used the 0–255 scale, are ignored, so set your levels once after upgrading.

## Auto-Disable Sidetone on Login

To automatically turn off audio feedback every time you log in:

```bash
# Enable the systemd user service
systemctl --user enable blueyeti-autoconfig.service
systemctl --user start blueyeti-autoconfig.service
```

The service runs `blueyeti-cli preset silent_monitor`, which only switches the sidetone off and leaves gain and volume alone. To customize what happens on login, edit `~/.config/systemd/user/blueyeti-autoconfig.service` and change the `ExecStart` line.

## How It Works

The Blue Yeti exposes two control interfaces over USB:

1. **ALSA Mixer** — The Yeti registers as a standard USB Audio Class device, and `amixer` sets its mixer controls. On the original Yeti:

   | Control | ALSA element |
   |---|---|
   | Sidetone on/off | `Mic Playback Switch` (the mic's own loopback to the headphone jack) |
   | Sidetone level | `Mic Playback Volume` (-30 to +7 dB) |
   | Mute | `Mic Capture Switch` |
   | Gain | `Mic Capture Volume` (-8 to +14 dB) |
   | Headphone volume | `Speaker Playback Volume` (-40 to 0 dB) |

   The tool sets each element by its full name, one at a time. amixer's simple `Mic` control covers both the loopback and the capture path, so changing it moves sidetone and gain together. `blueyeti-cli diag` lists the elements it picked on your mic.

   It finds the Yeti's sound card by name: the first card in `/proc/asound/cards` whose name contains "Yeti". Other Blue mics, such as a Snowball, are left alone. If the card stops being the Yeti (unplugged, or another device took its number), the tool stops and reconnects instead of writing to whatever is there.

2. **USB HID** — The Yeti also has a `hidraw` device. Community notes describe a feature-report layout for gain, pattern, and mute, but nobody has confirmed it on real hardware. The tool finds the device and reports it in `diag`, but never writes to it: a wrong guess could change settings unpredictably. A model gets HID control (and with it pattern switching) once its layout is verified and added to `HID_VERIFIED_MODELS` in `blueyeti/device.py`. Even then, the tool only changes one byte of a report it has read back, and never sends a report it built from scratch.

### Protocol Details

The *unverified* HID feature report layout from community notes (not used yet):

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

1. Run diagnostics: `blueyeti-cli diag`. Under `elements`, `sidetone` should name a control such as `Mic Playback Switch`. If it is `null`, your model names its controls differently.
2. List every control your Yeti exposes: `amixer -c <card_num> contents`
3. Try switching it off via ALSA directly: `amixer -c <card> cset name='Mic Playback Switch' off`
4. If your model uses other names, please open an issue with the `amixer contents` output.

### Pattern switching doesn't work

Use the pattern knob on the mic. No model's USB pattern control has been verified yet, so `blueyeti-cli pattern` reports that it can't set it, and the GUI's pattern buttons are disabled.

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
├── tests/                 # Tests against a simulated Yeti (no mic needed)
├── 70-blueyeti.rules      # udev rules for HID access
├── blueyeti-autoconfig.service  # systemd user service
├── install.sh             # Automated installer
├── uninstall.sh           # Automated uninstaller
└── README.md
```

### Running the tests

The tests simulate an original Yeti's mixer and USB devices, so they need no microphone and no extra packages. The GUI tests skip themselves when tkinter or a display isn't available.

```bash
python3 -m unittest discover -s tests -t .
```

## License

MIT
