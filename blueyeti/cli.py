#!/usr/bin/env python3
"""
blueyeti-cli — Command-line control for the Blue Yeti microphone on Linux.

Usage:
  blueyeti-cli status              Show current microphone state
  blueyeti-cli sidetone <0-255>    Set sidetone (0 = off, disables audio feedback)
  blueyeti-cli sidetone off        Shortcut: disable sidetone completely
  blueyeti-cli gain <0-255>        Set microphone gain
  blueyeti-cli pattern <name>      Set polar pattern: stereo|cardioid|omni|bidirectional
  blueyeti-cli mute                Toggle mute
  blueyeti-cli mute on|off         Set mute state
  blueyeti-cli volume <0-255>      Set headphone output volume
  blueyeti-cli preset <name>       Apply a preset (streaming, podcast, interview, ...)
  blueyeti-cli presets              List available presets
  blueyeti-cli diag                Show diagnostic info
  blueyeti-cli monitor             Live-monitor state changes (Ctrl+C to exit)
"""

import argparse
import json
import sys
import time
import logging

from blueyeti.device import BlueYetiDevice, PolarPattern


def get_device() -> BlueYetiDevice:
    dev = BlueYetiDevice()
    if not dev.detect():
        print("ERROR: No Blue Yeti detected.", file=sys.stderr)
        print("Make sure the microphone is plugged in and udev rules are installed.", file=sys.stderr)
        print("Run:  sudo cp 70-blueyeti.rules /etc/udev/rules.d/", file=sys.stderr)
        print("      sudo udevadm control --reload-rules", file=sys.stderr)
        sys.exit(1)
    dev.refresh()
    return dev


def cmd_status(args):
    dev = get_device()
    s = dev.state
    pattern_name = PolarPattern.labels().get(s.pattern, "Unknown")
    print(f"Device:      {s.device_name}")
    print(f"ALSA Card:   {s.alsa_card or 'N/A'}")
    print(f"HID Path:    {s.hid_path or 'N/A'}")
    print(f"─────────────────────────────")
    print(f"Sidetone:    {s.sidetone:3d}/255  {'(OFF)' if s.sidetone == 0 else ''}")
    print(f"Gain:        {s.gain:3d}/255")
    print(f"HP Volume:   {s.headphone_vol:3d}/255")
    print(f"Pattern:     {pattern_name}")
    print(f"Muted:       {'YES 🔇' if s.muted else 'No  🔊'}")


def cmd_sidetone(args):
    dev = get_device()
    if args.value.lower() == "off":
        val = 0
    else:
        val = int(args.value)
    dev.set_sidetone(val)
    print(f"Sidetone set to {val}" + (" (OFF)" if val == 0 else ""))


def cmd_gain(args):
    dev = get_device()
    dev.set_gain(int(args.value))
    print(f"Gain set to {args.value}")


def cmd_pattern(args):
    mapping = {
        "stereo": PolarPattern.STEREO,
        "cardioid": PolarPattern.CARDIOID,
        "omni": PolarPattern.OMNIDIRECTIONAL,
        "omnidirectional": PolarPattern.OMNIDIRECTIONAL,
        "bidirectional": PolarPattern.BIDIRECTIONAL,
        "bi": PolarPattern.BIDIRECTIONAL,
    }
    key = args.name.lower()
    if key not in mapping:
        print(f"Unknown pattern '{args.name}'. Options: {list(mapping.keys())}",
              file=sys.stderr)
        sys.exit(1)
    dev = get_device()
    dev.set_pattern(mapping[key])
    print(f"Pattern set to {PolarPattern.labels()[mapping[key]]}")


def cmd_mute(args):
    dev = get_device()
    if args.state:
        muted = args.state.lower() in ("on", "true", "yes", "1")
        dev.set_mute(muted)
    else:
        dev.toggle_mute()
    print(f"Mute: {'ON 🔇' if dev.state.muted else 'OFF 🔊'}")


def cmd_volume(args):
    dev = get_device()
    dev.set_headphone_volume(int(args.value))
    print(f"Headphone volume set to {args.value}")


def cmd_preset(args):
    dev = get_device()
    try:
        dev.apply_preset(args.name)
        print(f"Applied preset: {args.name}")
        cmd_status(args)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_presets(args):
    print("Available presets:")
    for name in BlueYetiDevice.preset_names():
        print(f"  • {name}")


def cmd_diag(args):
    dev = get_device()
    print(json.dumps(dev.diagnostics(), indent=2, default=str))


def cmd_monitor(args):
    dev = get_device()
    print("Monitoring Blue Yeti state (Ctrl+C to stop)…")
    print()
    try:
        while True:
            dev.refresh()
            s = dev.state
            pat = PolarPattern.labels().get(s.pattern, "?")
            mute_icon = "🔇" if s.muted else "🔊"
            line = (f"\r  Sidetone: {s.sidetone:3d}  │  "
                    f"Gain: {s.gain:3d}  │  "
                    f"HP Vol: {s.headphone_vol:3d}  │  "
                    f"Pattern: {pat:<16s}  │  "
                    f"{mute_icon}  ")
            sys.stdout.write(line)
            sys.stdout.flush()
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopped.")


def main():
    parser = argparse.ArgumentParser(
        prog="blueyeti-cli",
        description="Blue Yeti Microphone Control for Linux",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Enable debug logging")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("status", help="Show current microphone state")

    p = sub.add_parser("sidetone", help="Set sidetone level (0-255 or 'off')")
    p.add_argument("value", help="0-255 or 'off'")

    p = sub.add_parser("gain", help="Set microphone gain (0-255)")
    p.add_argument("value", type=int)

    p = sub.add_parser("pattern", help="Set polar pattern")
    p.add_argument("name", help="stereo|cardioid|omni|bidirectional")

    p = sub.add_parser("mute", help="Toggle or set mute state")
    p.add_argument("state", nargs="?", help="on|off (omit to toggle)")

    p = sub.add_parser("volume", help="Set headphone volume (0-255)")
    p.add_argument("value", type=int)

    p = sub.add_parser("preset", help="Apply a preset configuration")
    p.add_argument("name", help="Preset name")

    sub.add_parser("presets", help="List available presets")
    sub.add_parser("diag", help="Show diagnostic information")
    sub.add_parser("monitor", help="Live-monitor state changes")

    args = parser.parse_args()

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG,
                            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    else:
        logging.basicConfig(level=logging.WARNING)

    commands = {
        "status": cmd_status,
        "sidetone": cmd_sidetone,
        "gain": cmd_gain,
        "pattern": cmd_pattern,
        "mute": cmd_mute,
        "volume": cmd_volume,
        "preset": cmd_preset,
        "presets": cmd_presets,
        "diag": cmd_diag,
        "monitor": cmd_monitor,
    }

    if args.command in commands:
        commands[args.command](args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
