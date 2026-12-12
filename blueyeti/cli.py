#!/usr/bin/env python3
"""
blueyeti-cli — Command-line control for the Blue Yeti microphone on Linux.

Levels are in dB, or in % of the control's range (0% = minimum, 100% = maximum).

Usage:
  blueyeti-cli status              Show current microphone state
  blueyeti-cli sidetone off        Turn off the sidetone (hearing yourself in the headphones)
  blueyeti-cli sidetone on         Turn it back on at its current level
  blueyeti-cli sidetone <level>    Turn it on at a level, e.g. -20dB or 30%
  blueyeti-cli gain <level>        Set recording gain, e.g. 3dB or 50%
  blueyeti-cli volume <level>      Set headphone volume, e.g. -12dB or 70%
  blueyeti-cli mute                Toggle recording mute
  blueyeti-cli mute on|off         Mute or unmute recording
  blueyeti-cli pattern <name>      Set polar pattern (on mics that allow it over USB)
  blueyeti-cli preset <name>       Apply a preset (streaming, podcast, interview, ...)
  blueyeti-cli presets             List presets and what they set
  blueyeti-cli diag                Show diagnostic info
  blueyeti-cli monitor             Live-monitor state changes (Ctrl+C to exit)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import logging
from typing import NamedTuple

from blueyeti.device import PRESETS, BlueYetiDevice, BlueYetiError, PolarPattern

PATTERNS = {
    "stereo": PolarPattern.STEREO,
    "cardioid": PolarPattern.CARDIOID,
    "omni": PolarPattern.OMNIDIRECTIONAL,
    "omnidirectional": PolarPattern.OMNIDIRECTIONAL,
    "bidirectional": PolarPattern.BIDIRECTIONAL,
    "bi": PolarPattern.BIDIRECTIONAL,
}

# Commands whose value may be negative, like `volume -12dB`.
_LEVEL_COMMANDS = {"sidetone", "gain", "volume"}

_LEVEL = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(db|%)", re.IGNORECASE)


class Level(NamedTuple):
    value: float
    percent: bool  # True: % of the control's range; False: dB


def level(text: str) -> Level:
    """argparse type for a level such as -12dB, 3.5dB or 50%."""
    m = _LEVEL.fullmatch(text.strip())
    if not m:
        raise argparse.ArgumentTypeError(
            f"'{text}' needs a unit: dB (e.g. -12dB) or % of the range (e.g. 50%)")
    value, unit = float(m.group(1)), m.group(2)
    if unit == "%" and not 0 <= value <= 100:
        raise argparse.ArgumentTypeError(f"'{text}' is outside 0-100%")
    return Level(value, unit == "%")


def sidetone_value(text: str):
    """argparse type for `sidetone`: off, on, 0 (off) or a level."""
    word = text.strip().lower()
    if word in ("off", "0"):
        return False
    if word == "on":
        return True
    return level(text)


def on_off(text: str) -> bool:
    word = text.strip().lower()
    if word in ("on", "yes", "true", "1"):
        return True
    if word in ("off", "no", "false", "0"):
        return False
    raise argparse.ArgumentTypeError(f"'{text}' should be on or off")


def get_device() -> BlueYetiDevice:
    dev = BlueYetiDevice()
    if not dev.detect():
        print("ERROR: No Blue Yeti detected.", file=sys.stderr)
        print("Make sure the microphone is plugged in and udev rules are installed.", file=sys.stderr)
        print("Run:  sudo cp 70-blueyeti.rules /etc/udev/rules.d/", file=sys.stderr)
        print("      sudo udevadm control --reload-rules", file=sys.stderr)
        sys.exit(1)
    return dev


# ---- Formatting ---------------------------------------------------------------
def _db(value) -> str:
    return "n/a" if value is None else f"{value:+.1f} dB"


def _sidetone_text(s) -> str:
    if s.sidetone is None:
        return "n/a"
    if s.sidetone:
        return "ON" if s.sidetone_db is None else f"ON at {_db(s.sidetone_db)}"
    return "OFF" if s.sidetone_db is None else f"OFF (level {_db(s.sidetone_db)})"


def _muted_text(muted) -> str:
    if muted is None:
        return "n/a"
    return "YES 🔇" if muted else "No  🔊"


def _pattern_text(dev: BlueYetiDevice) -> str:
    if dev.supports("pattern") and dev.state.pattern is not None:
        return PolarPattern.labels()[dev.state.pattern]
    return "set with the knob on the mic"


def _hid_text(dev: BlueYetiDevice) -> str:
    if not dev.has_hid:
        return "N/A"
    if dev.hid_verified:
        return dev.state.hid_path
    return f"{dev.state.hid_path} (not used: report layout unverified for this model)"


def print_status(dev: BlueYetiDevice):
    s = dev.state
    print(f"Device:      {s.device_name}")
    print(f"ALSA Card:   {s.alsa_card or 'N/A'}")
    print(f"HID Path:    {_hid_text(dev)}")
    print("─────────────────────────────")
    print(f"Sidetone:    {_sidetone_text(s)}")
    print(f"Gain:        {_db(s.gain_db)}")
    print(f"Headphones:  {_db(s.headphones_db)}")
    print(f"Muted:       {_muted_text(s.muted)}")
    print(f"Pattern:     {_pattern_text(dev)}")


def describe_preset(preset: dict) -> str:
    parts = []
    if "gain_db" in preset:
        parts.append(f"gain {_db(preset['gain_db'])}")
    if preset.get("sidetone") is False:
        parts.append("sidetone off")
    elif "sidetone_db" in preset:
        parts.append(f"sidetone on at {_db(preset['sidetone_db'])}")
    elif preset.get("sidetone"):
        parts.append("sidetone on")
    if "headphones_db" in preset:
        parts.append(f"headphones {_db(preset['headphones_db'])}")
    if "pattern" in preset:
        parts.append(f"pattern {PolarPattern.labels()[preset['pattern']].lower()}")
    return ", ".join(parts)


def _to_db(dev: BlueYetiDevice, control: str, value: Level) -> float:
    return dev.percent_to_db(control, value.value) if value.percent else value.value


def _print_level(dev: BlueYetiDevice, label: str, control: str, requested: float, actual):
    line = f"{label} set to {_db(actual)}"
    low, high = dev.db_range(control)
    if not low <= requested <= high:
        line += f" (the mic's range is {_db(low)} to {_db(high)})"
    print(line)


# ---- Commands -----------------------------------------------------------------
def cmd_status(args):
    print_status(get_device())


def cmd_sidetone(args):
    dev = get_device()
    if isinstance(args.value, bool):
        dev.set_sidetone(args.value)
    else:
        # Level first, so switching on doesn't play the old level for a moment.
        dev.set_sidetone_level(_to_db(dev, "sidetone_level", args.value))
        dev.set_sidetone(True)
    print(f"Sidetone: {_sidetone_text(dev.state)}")


def cmd_gain(args):
    dev = get_device()
    db = _to_db(dev, "gain", args.value)
    dev.set_gain(db)
    _print_level(dev, "Gain", "gain", db, dev.state.gain_db)


def cmd_volume(args):
    dev = get_device()
    db = _to_db(dev, "headphones", args.value)
    dev.set_headphone_volume(db)
    _print_level(dev, "Headphone volume", "headphones", db, dev.state.headphones_db)


def cmd_pattern(args):
    dev = get_device()
    pattern = PATTERNS[args.name]
    dev.set_pattern(pattern)
    print(f"Pattern set to {PolarPattern.labels()[pattern]}")


def cmd_mute(args):
    dev = get_device()
    if args.state is None:
        dev.toggle_mute()
    else:
        dev.set_mute(args.state)
    print(f"Mute: {'ON 🔇' if dev.state.muted else 'OFF 🔊'}")


def cmd_preset(args):
    dev = get_device()
    try:
        skipped = dev.apply_preset(args.name)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Applied preset: {args.name}")
    preset = PRESETS[args.name.lower()]
    for key in skipped:
        if key == "pattern":
            label = PolarPattern.labels()[preset["pattern"]]
            print(f"  Set the pattern knob on the mic to {label}.")
        else:
            print(f"  Skipped {key}: this mic doesn't have that control over USB.")
    print()
    print_status(dev)


def cmd_presets(args):
    print("Available presets:")
    for name in BlueYetiDevice.preset_names():
        print(f"  • {name:<15s} {describe_preset(PRESETS[name])}")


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
            mute_icon = "🔇" if s.muted else "🔊"
            line = (f"\r  Sidetone: {_sidetone_text(s):<24s}  │  "
                    f"Gain: {_db(s.gain_db):>9s}  │  "
                    f"Headphones: {_db(s.headphones_db):>9s}  │  "
                    f"{mute_icon}  ")
            sys.stdout.write(line)
            sys.stdout.flush()
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopped.")


COMMANDS = {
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


def _allow_negative_levels(argv: list[str]) -> list[str]:
    """argparse reads `volume -12dB` as an unknown option; put -- before the value."""
    argv = list(argv)
    for i, arg in enumerate(argv):
        if arg.startswith("-"):
            continue
        if (arg in _LEVEL_COMMANDS and i + 1 < len(argv)
                and re.match(r"-\.?\d", argv[i + 1])):
            argv.insert(i + 1, "--")
        break
    return argv


def build_parser() -> argparse.ArgumentParser:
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

    p = sub.add_parser("sidetone", help="Hear yourself in the headphones: off, on or a level")
    p.add_argument("value", type=sidetone_value, help="off, on, or a level like -20dB or 30%%")

    p = sub.add_parser("gain", help="Set recording gain")
    p.add_argument("value", type=level, help="level like 3dB or 50%%")

    p = sub.add_parser("pattern", help="Set polar pattern")
    p.add_argument("name", type=str.lower, choices=list(PATTERNS), metavar="name",
                   help="stereo|cardioid|omni|bidirectional")

    p = sub.add_parser("mute", help="Toggle or set recording mute")
    p.add_argument("state", nargs="?", type=on_off, help="on|off (omit to toggle)")

    p = sub.add_parser("volume", help="Set headphone volume")
    p.add_argument("value", type=level, help="level like -12dB or 70%%")

    p = sub.add_parser("preset", help="Apply a preset configuration")
    p.add_argument("name", help="Preset name")

    sub.add_parser("presets", help="List available presets")
    sub.add_parser("diag", help="Show diagnostic information")
    sub.add_parser("monitor", help="Live-monitor state changes")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(_allow_negative_levels(sys.argv[1:] if argv is None else argv))

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG,
                            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    else:
        logging.basicConfig(level=logging.WARNING)

    if args.command not in COMMANDS:
        parser.print_help()
        return
    try:
        COMMANDS[args.command](args)
    except BlueYetiError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
