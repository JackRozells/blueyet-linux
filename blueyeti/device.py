"""
Blue Yeti USB HID + ALSA device communication.

The Blue Yeti exposes controls via two interfaces:
  1. ALSA mixer (snd-usb-audio). On the original Yeti (b58e:9e84):
       Mic Playback Switch/Volume  - hardware loopback to the headphone jack,
                                     i.e. the sidetone you hear yourself through
       Mic Capture Switch/Volume   - recording mute / digital gain
       Speaker Playback Volume     - headphone output level
  2. USB HID: a hidraw node. Its report layout hasn't been verified on real
     hardware, so it is detected and reported but not written (see
     HID_VERIFIED_MODELS).

This module wraps both to provide a unified control surface.
"""

from __future__ import annotations

import os
import re
import math
import subprocess
import logging
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

PROC_ROOT = Path("/proc")
SYS_ROOT = Path("/sys")

# ---------------------------------------------------------------------------
# Known Blue Yeti USB identifiers
# ---------------------------------------------------------------------------
KNOWN_DEVICES = [
    # (vendor_id, product_id, name)
    (0xB58E, 0x9E84, "Blue Yeti"),
    (0xB58E, 0x9E82, "Blue Yeti Nano"),
    (0xB58E, 0x9E8B, "Blue Yeti X"),
    (0xB58E, 0x9E8C, "Blue Yeti X"),
    (0x046D, 0x0AB7, "Blue Yeti (Logitech)"),
    (0x046D, 0x0ABE, "Blue Yeti X (Logitech)"),
    # Not 046d:0ab5: it was listed as a Logitech Yeti Nano but is the
    # Logitech G733 headset.
]

VENDOR_IDS = {vid for vid, _, _ in KNOWN_DEVICES}


class PolarPattern(IntEnum):
    STEREO = 0x00
    CARDIOID = 0x01
    OMNIDIRECTIONAL = 0x02
    BIDIRECTIONAL = 0x03

    @classmethod
    def labels(cls):
        return {
            cls.STEREO: "Stereo",
            cls.CARDIOID: "Cardioid",
            cls.OMNIDIRECTIONAL: "Omnidirectional",
            cls.BIDIRECTIONAL: "Bidirectional",
        }


class BlueYetiError(Exception):
    """A problem to show the user as-is."""


class AlsaError(BlueYetiError):
    """amixer failed."""


class UnsupportedControl(BlueYetiError):
    """The connected mic doesn't expose this control over USB."""


# ---------------------------------------------------------------------------
# HID protocol constants (UNVERIFIED, from community notes)
# ---------------------------------------------------------------------------
# Feature report layout claimed for the standard Blue Yeti (FW-dependent):
#   Byte 0 : Report ID (usually 0x00 on hidraw, or implicit)
#   Byte 1 : Volume / Gain (0–255)
#   Byte 2 : Polar pattern (see PolarPattern)
#   Byte 3 : Mute state (0x00 = unmuted, 0x01 = muted)
#   Byte 4 : Sidetone/monitor level (0–255), not present on all FW
#
# Nobody has confirmed this on real hardware, so HID is read and written only
# for models listed in HID_VERIFIED_MODELS, as (vendor_id, product_id). None
# are listed yet.
HID_VERIFIED_MODELS: set[tuple[int, int]] = set()

# Some variants use a 64-byte feature report; others use shorter ones.
# We try multiple report sizes during probing.

HID_REPORT_SIZES = [64, 16, 8, 5, 4]

# Offsets into the feature report (standard Blue Yeti)
OFF_GAIN = 1
OFF_PATTERN = 2
OFF_MUTE = 3
OFF_SIDETONE = 4  # only on some firmware versions


# ---------------------------------------------------------------------------
# ALSA mixer elements behind each control
# ---------------------------------------------------------------------------
# Full element names; the first one the card has wins. amixer's simple "Mic"
# control spans both the loopback ("Mic Playback ...", the sidetone) and the
# capture path ("Mic Capture ..."), so elements are addressed one at a time.
ALSA_ELEMENTS = {
    "sidetone": ("Mic Playback Switch", "Sidetone Playback Switch"),
    "sidetone_level": ("Mic Playback Volume", "Sidetone Playback Volume"),
    "mute": ("Mic Capture Switch",),
    "gain": ("Mic Capture Volume",),
    "headphones": ("Speaker Playback Volume", "Headphone Playback Volume"),
}

_SWITCHES = ("sidetone", "mute")

_UNSUPPORTED = {
    "sidetone": "This mic has no sidetone switch over USB.",
    "sidetone_level": "This mic has no sidetone level over USB.",
    "mute": "This mic has no mute switch over USB.",
    "gain": "This mic has no gain control over USB.",
    "headphones": "This mic has no headphone volume over USB.",
    "pattern": ("The polar pattern can't be set over USB on this model yet; "
                "use the pattern knob on the mic."),
}

# Presets change only the settings they list. Levels are in dB.
PRESETS = {
    "streaming": {"gain_db": 3.0, "sidetone": False, "headphones_db": -12.0,
                  "pattern": PolarPattern.CARDIOID},
    "podcast": {"gain_db": 6.0, "sidetone": False, "headphones_db": -8.0,
                "pattern": PolarPattern.CARDIOID},
    "interview": {"gain_db": 4.0, "sidetone_db": -20.0, "sidetone": True,
                  "headphones_db": -12.0, "pattern": PolarPattern.BIDIRECTIONAL},
    "conference": {"gain_db": 8.0, "sidetone_db": -18.0, "sidetone": True,
                   "headphones_db": -15.0, "pattern": PolarPattern.OMNIDIRECTIONAL},
    "music": {"gain_db": 1.0, "sidetone_db": -11.0, "sidetone": True,
              "headphones_db": -8.0, "pattern": PolarPattern.STEREO},
    "silent_monitor": {"sidetone": False},
}

# Preset setting -> (control it needs, method that applies it), in the order
# they're applied: the sidetone level goes in before the switch turns it on.
_PRESET_SETTINGS = (
    ("gain_db", "gain", "set_gain"),
    ("sidetone_db", "sidetone_level", "set_sidetone_level"),
    ("sidetone", "sidetone", "set_sidetone"),
    ("headphones_db", "headphones", "set_headphone_volume"),
    ("pattern", "pattern", "set_pattern"),
)


@dataclass
class YetiState:
    """Snapshot of current microphone state. None = unknown/not available."""
    sidetone: Optional[bool] = None         # loopback to the headphones on/off
    sidetone_db: Optional[float] = None     # loopback level
    gain_db: Optional[float] = None         # digital recording gain
    headphones_db: Optional[float] = None   # headphone output level
    muted: Optional[bool] = None            # recording muted
    pattern: Optional[PolarPattern] = None  # only readable over verified HID
    # Device metadata
    device_name: str = ""
    alsa_card: Optional[str] = None
    hid_path: Optional[str] = None
    vid: int = 0
    pid: int = 0


# ---------------------------------------------------------------------------
# ALSA mixer helpers (no dependency on pyalsaaudio — uses amixer CLI)
# ---------------------------------------------------------------------------
@dataclass
class AlsaControl:
    """One element from `amixer contents`."""
    numid: int
    iface: str
    name: str
    type: str = ""
    values: list = field(default_factory=list)
    min: int = 0
    max: int = 0
    db_min: Optional[float] = None
    db_max: Optional[float] = None

    @property
    def has_db(self) -> bool:
        return (self.db_min is not None and self.db_max is not None
                and self.db_max != self.db_min and self.max > self.min)

    def raw_to_db(self, raw: int) -> float:
        per_step = (self.db_max - self.db_min) / (self.max - self.min)
        return round(self.db_min + (raw - self.min) * per_step, 2)

    def db_to_raw(self, db: float) -> int:
        steps = (db - self.db_min) / (self.db_max - self.db_min) * (self.max - self.min)
        return max(self.min, min(self.max, self.min + math.floor(steps + 0.5)))


# amixer adds ",index=N", ",device=N" and ",subdevice=N" after the name only
# when they're nonzero.
_ID_LINE = re.compile(
    r"numid=(\d+),iface=(\w+),name='(.*)'((?:,(?:index|device|subdevice)=\d+)*)\s*$")
_TYPE_LINE = re.compile(r"\s+; type=(\w+),access=[^,]*,values=\d+(?:,min=(-?\d+),max=(-?\d+))?")
_VALUES_LINE = re.compile(r"\s+: values=(.*)")
_DB_MINMAX = re.compile(r"\s+\| dBminmax(?:mute)?-min=(-?[\d.]+)dB,max=(-?[\d.]+)dB")
_DB_SCALE = re.compile(r"\s+\| dBscale-min=(-?[\d.]+)dB,step=([\d.]+)dB")
_DB_RANGE = re.compile(r"\s+\| dBrange-")


def _parse_value(type_: str, text: str):
    if type_ == "BOOLEAN":
        return text == "on"
    if type_ in ("INTEGER", "INTEGER64", "ENUMERATED"):
        try:
            return int(text)
        except ValueError:
            pass
    return text


def parse_amixer_contents(text: str) -> dict[str, AlsaControl]:
    """Parse `amixer -c N contents` into {element name: AlsaControl}.

    Mixer elements are keyed by name, plus the suffix amixer prints for a
    nonzero index, device or subdevice, e.g. "name,index=1". Elements of
    other interfaces get ",iface=X" on top, e.g. "Playback Channel
    Map,iface=PCM", so none can shadow a mixer element.
    """
    controls: dict[str, AlsaControl] = {}
    current: Optional[AlsaControl] = None
    piecewise = False  # the current element's dB scale is a dBrange
    for line in text.splitlines():
        m = _ID_LINE.match(line)
        if m:
            numid, iface, name, suffix = m.groups()
            current = AlsaControl(int(numid), iface, name)
            if iface != "MIXER":
                suffix += f",iface={iface}"
            controls[name + suffix] = current
            piecewise = False
            continue
        if current is None:
            continue
        if _DB_RANGE.match(line):
            # Several dB scales, each over part of the raw range. Read as one
            # linear scale it would put levels in the wrong place, so the
            # element gets no dB scale at all.
            logger.debug("%s: piecewise dB scale, not supported", current.name)
            piecewise = True
            continue
        if piecewise:
            continue
        m = _TYPE_LINE.match(line)
        if m:
            current.type = m.group(1)
            if m.group(2) is not None:
                current.min, current.max = int(m.group(2)), int(m.group(3))
            continue
        m = _VALUES_LINE.match(line)
        if m:
            current.values = [_parse_value(current.type, v) for v in m.group(1).split(",")]
            continue
        m = _DB_MINMAX.match(line)
        if m:
            current.db_min, current.db_max = float(m.group(1)), float(m.group(2))
            continue
        m = _DB_SCALE.match(line)
        if m:
            current.db_min = float(m.group(1))
            current.db_max = current.db_min + float(m.group(2)) * (current.max - current.min)
    return controls


def _alsa_cards() -> dict[str, str]:
    """{card number: its /proc/asound/cards entry}. An entry is the
    " N [id             ]: driver - shortname" line plus the long name under it."""
    try:
        text = (PROC_ROOT / "asound" / "cards").read_text()
    except OSError:
        return {}
    cards: dict[str, str] = {}
    card = None
    for line in text.splitlines():
        match = re.match(r"\s*(\d+) \[", line)
        if match:
            card = match.group(1)
            cards[card] = line
        elif card is not None:
            cards[card] += "\n" + line
    return cards


def _find_alsa_card(cards: dict[str, str]) -> Optional[str]:
    """The first card in `cards` (from _alsa_cards()) whose short or long
    name says "Yeti".

    snd-usb-audio names a card after the mic's USB product and manufacturer
    strings: "Yeti Stereo Microphone", "Blue Microphones Yeti Stereo
    Microphone at usb-...". The name is used rather than the USB ID because
    b58e:9e84 is the only ID in KNOWN_DEVICES that has been confirmed.
    """
    return next((card for card, entry in cards.items() if "yeti" in entry.lower()), None)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    """Run a command and capture its output."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=5)


def _amixer(card: str, *args: str, quiet: bool = False) -> str:
    """Run amixer on a card and return stdout. Raises AlsaError on failure."""
    # amixer's getopt takes options from anywhere on the command line, so
    # without "--" a negative value such as "-5" would be read as an option.
    cmd = ["amixer"] + (["-q"] if quiet else []) + ["-c", card, "--"] + list(args)
    logger.debug("Running: %s", " ".join(cmd))
    try:
        result = _run(cmd)
    except FileNotFoundError as e:
        raise AlsaError("amixer not found; install alsa-utils") from e
    except (OSError, subprocess.TimeoutExpired) as e:
        raise AlsaError(f"Could not run amixer: {e}") from e
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip() or f"exit status {result.returncode}"
        raise AlsaError(f"amixer {' '.join(args)} failed: {detail}")
    return result.stdout


# ---------------------------------------------------------------------------
# HID helpers (uses hidraw directly — no pip dependency needed)
# ---------------------------------------------------------------------------
def _find_hidraw_paths() -> list[tuple[str, int, int, str]]:
    """Scan /sys/class/hidraw/ for Blue Yeti HID devices.
    Returns [(hidraw_path, vid, pid, device_name), ...]
    """
    results = []
    for hidraw in sorted((SYS_ROOT / "class" / "hidraw").glob("hidraw*")):
        # `device` is the HID device, whose uevent has HID_ID. Its parents
        # (the USB interface and device) don't.
        try:
            text = (hidraw / "device" / "uevent").read_text()
        except OSError:
            continue
        # Look for HID_ID line: HID_ID=0003:0000B58E:00009E84
        match = re.search(r"^HID_ID=\w+:([0-9A-Fa-f]+):([0-9A-Fa-f]+)$", text, re.M)
        if match:
            vid = int(match.group(1), 16)
            pid = int(match.group(2), 16)
            for known_vid, known_pid, name in KNOWN_DEVICES:
                if vid == known_vid and pid == known_pid:
                    results.append((f"/dev/{hidraw.name}", vid, pid, name))
                    break
    return results


def _hid_get_feature(path: str, report_id: int = 0x00, size: int = 64) -> Optional[bytes]:
    """Read a HID feature report via ioctl on hidraw."""
    import fcntl
    # HIDIOCGFEATURE(size) = _IOC(_IOC_READ|_IOC_WRITE, 'H', 0x07, size)
    HIDIOCGFEATURE = lambda sz: 0xC0004807 | (sz << 16)
    try:
        fd = os.open(path, os.O_RDWR)
        try:
            buf = bytearray(size)
            buf[0] = report_id
            # ioctl
            fcntl.ioctl(fd, HIDIOCGFEATURE(size), buf)
            return bytes(buf)
        finally:
            os.close(fd)
    except Exception as e:
        logger.debug("HID get_feature(%s, id=%d, sz=%d) failed: %s", path, report_id, size, e)
        return None


def _hid_set_feature(path: str, data: bytes) -> bool:
    """Write a HID feature report via ioctl on hidraw."""
    import fcntl
    # HIDIOCSFEATURE(size) = _IOC(_IOC_READ|_IOC_WRITE, 'H', 0x06, size)
    HIDIOCSFEATURE = lambda sz: 0xC0004806 | (sz << 16)
    try:
        fd = os.open(path, os.O_RDWR)
        try:
            buf = bytearray(data)
            fcntl.ioctl(fd, HIDIOCSFEATURE(len(buf)), buf)
            return True
        finally:
            os.close(fd)
    except Exception as e:
        logger.debug("HID set_feature(%s) failed: %s", path, e)
        return False


def _probe_hid_report(path: str) -> Optional[tuple[bytes, int]]:
    """Try multiple report sizes and return (data, size) for the first that works."""
    for sz in HID_REPORT_SIZES:
        data = _hid_get_feature(path, report_id=0x00, size=sz)
        if data and any(b != 0 for b in data):
            return data, sz
    return None


# ---------------------------------------------------------------------------
# Unified device interface
# ---------------------------------------------------------------------------
class BlueYetiDevice:
    """High-level interface to a Blue Yeti microphone on Linux."""

    def __init__(self):
        self._reset()

    def _reset(self):
        self.state = YetiState()
        self._alsa_card: Optional[str] = None
        self._card_entry: Optional[str] = None  # its /proc/asound/cards entry
        self._controls: dict[str, AlsaControl] = {}
        self._elements: dict[str, Optional[str]] = {}  # control -> element name
        self._hid_path: Optional[str] = None
        self._hid_report_size: int = 64

    # ---- Discovery --------------------------------------------------------
    def detect(self) -> bool:
        """Detect a connected Blue Yeti, configure paths and read its state
        (no refresh() needed straight after)."""
        self._reset()  # forget any earlier mic, e.g. before a replug
        found = False

        # ALSA
        cards = _alsa_cards()
        card = _find_alsa_card(cards)
        if card:
            self._alsa_card = card
            self._card_entry = cards[card]
            self.state.alsa_card = card
            self._read_controls()
            self._elements = {
                control: next((name for name in names if name in self._controls), None)
                for control, names in ALSA_ELEMENTS.items()
            }
            logger.info("ALSA card %s elements: %s", card, self._elements)
            self._update_state()
            found = True

        # HID
        hid_devs = _find_hidraw_paths()
        if hid_devs:
            self._hid_path, vid, pid, name = hid_devs[0]
            self.state.hid_path = self._hid_path
            self.state.vid = vid
            self.state.pid = pid
            self.state.device_name = name
            if self.hid_verified:
                probe = _probe_hid_report(self._hid_path)
                if probe:
                    _, self._hid_report_size = probe
                    logger.info("HID device %s report size: %d",
                                self._hid_path, self._hid_report_size)
                self._read_hid_state()
            else:
                logger.info("HID device %s not used: report layout unverified", self._hid_path)
            found = True
        elif found:
            # ALSA found but no HID — still partially usable
            self.state.device_name = "Blue Yeti (ALSA only)"

        return found

    @property
    def is_connected(self) -> bool:
        return self._alsa_card is not None or self._hid_path is not None

    @property
    def has_hid(self) -> bool:
        return self._hid_path is not None

    @property
    def hid_verified(self) -> bool:
        """Whether HID may be used: the model's report layout is verified."""
        return (self._hid_path is not None
                and (self.state.vid, self.state.pid) in HID_VERIFIED_MODELS)

    @property
    def has_alsa(self) -> bool:
        return self._alsa_card is not None

    @property
    def available_controls(self) -> list[str]:
        return list(self._controls)

    def supports(self, control: str) -> bool:
        """Whether the mic exposes `control` over USB: "sidetone",
        "sidetone_level", "gain", "mute", "headphones" or "pattern"."""
        if control == "pattern":
            return self.hid_verified
        ctl = self._control(control)
        if ctl is None:
            return False
        return ctl.type == "BOOLEAN" if control in _SWITCHES else ctl.has_db

    def db_range(self, control: str) -> Optional[tuple[float, float]]:
        """(min, max) in dB for a level control, or None if unavailable."""
        if not self.supports(control) or control in _SWITCHES:
            return None
        ctl = self._control(control)
        return ctl.db_min, ctl.db_max

    def percent_to_db(self, control: str, percent: float) -> float:
        """Convert a position within a control's range (0–100 %) to dB."""
        db_range = self.db_range(control)
        if db_range is None:
            raise UnsupportedControl(_UNSUPPORTED[control])
        low, high = db_range
        return low + (high - low) * max(0.0, min(100.0, percent)) / 100

    def nearest_db(self, control: str, db: float) -> float:
        """The level the mic actually takes when asked for `db`."""
        ctl = self._require(control)
        return ctl.raw_to_db(ctl.db_to_raw(db))

    # ---- Reading state ----------------------------------------------------
    def refresh(self):
        """Read current state from hardware."""
        if self._alsa_card:
            self._check_card()
            self._read_controls()
            self._update_state()
        self._read_hid_state()

    def _check_card(self):
        """Raise AlsaError unless the card is still the one detect() found.
        Once the Yeti is unplugged, the next USB audio device to arrive can
        take its card number, and must not be read or written as the Yeti."""
        if _alsa_cards().get(self._alsa_card) != self._card_entry:
            raise AlsaError(f"Sound card {self._alsa_card} is no longer the Yeti "
                            "(was it unplugged?)")

    def _read_hid_state(self):
        """Read the pattern from the HID feature report (verified models only)."""
        if not self.hid_verified:
            return
        data = _hid_get_feature(self._hid_path, 0x00, self._hid_report_size)
        if data and len(data) > OFF_PATTERN:
            try:
                self.state.pattern = PolarPattern(data[OFF_PATTERN])
            except ValueError:
                pass

    def _read_controls(self):
        self._controls = parse_amixer_contents(_amixer(self._alsa_card, "contents"))

    def _control(self, control: str) -> Optional[AlsaControl]:
        element = self._elements.get(control)
        return self._controls.get(element) if element else None

    def _update_state(self):
        s = self.state
        s.sidetone = self._switch_value("sidetone")
        s.sidetone_db = self._db_value("sidetone_level")
        s.gain_db = self._db_value("gain")
        s.headphones_db = self._db_value("headphones")
        capture_on = self._switch_value("mute")
        s.muted = None if capture_on is None else not capture_on

    def _switch_value(self, control: str) -> Optional[bool]:
        ctl = self._control(control)
        if not self.supports(control) or not ctl.values:
            return None
        return bool(ctl.values[0])

    def _db_value(self, control: str) -> Optional[float]:
        ctl = self._control(control)
        if not self.supports(control) or not ctl.values:
            return None
        return ctl.raw_to_db(int(ctl.values[0]))

    # ---- Writing ----------------------------------------------------------
    def _require(self, control: str) -> AlsaControl:
        if not self.supports(control):
            raise UnsupportedControl(_UNSUPPORTED[control])
        return self._control(control)

    def _write(self, control: str, value: str):
        """Set an element on every channel, then mirror it into state."""
        ctl = self._require(control)
        self._check_card()
        _amixer(self._alsa_card, "cset", f"numid={ctl.numid}", value, quiet=True)
        if ctl.type == "BOOLEAN":
            ctl.values = [value == "on"] * len(ctl.values)
        else:
            ctl.values = [int(value)] * len(ctl.values)
        self._update_state()

    def _write_db(self, control: str, db: float):
        self._write(control, str(self._require(control).db_to_raw(db)))

    # ---- Sidetone / monitoring --------------------------------------------
    def set_sidetone(self, on: bool):
        """Switch the sidetone (the mic's loopback to the headphones) on or off."""
        self._write("sidetone", "on" if on else "off")

    def set_sidetone_level(self, db: float):
        """Set the sidetone level in dB (snapped to the nearest hardware step)."""
        self._write_db("sidetone_level", db)

    # ---- Gain -------------------------------------------------------------
    def set_gain(self, db: float):
        """Set the digital recording gain in dB."""
        self._write_db("gain", db)

    # ---- Polar pattern ----------------------------------------------------
    def set_pattern(self, pattern: PolarPattern):
        """Set the polar pickup pattern (only with a verified HID layout)."""
        if not self.hid_verified:
            raise UnsupportedControl(_UNSUPPORTED["pattern"])
        if not self._write_hid_field(OFF_PATTERN, int(pattern)):
            raise BlueYetiError(f"Could not set the pattern through {self._hid_path}.")
        self.state.pattern = pattern

    # ---- Mute -------------------------------------------------------------
    def set_mute(self, muted: bool):
        """Mute or unmute recording (the capture switch, not the loopback)."""
        self._write("mute", "off" if muted else "on")

    def toggle_mute(self):
        if self.state.muted is None:
            raise UnsupportedControl(_UNSUPPORTED["mute"])
        self.set_mute(not self.state.muted)

    # ---- Headphone volume -------------------------------------------------
    def set_headphone_volume(self, db: float):
        """Set headphone output volume in dB."""
        self._write_db("headphones", db)

    # ---- HID low-level ----------------------------------------------------
    def _write_hid_field(self, offset: int, value: int) -> bool:
        """Read-modify-write a single byte in the HID feature report.

        Only for verified models, and never from scratch: if the current
        report can't be read, nothing is written.
        """
        if not self.hid_verified:
            return False
        data = _hid_get_feature(self._hid_path, 0x00, self._hid_report_size)
        if data is None or offset >= len(data):
            logger.warning("Could not read the HID report from %s; not writing", self._hid_path)
            return False
        data = bytearray(data)
        data[offset] = value
        return _hid_set_feature(self._hid_path, bytes(data))

    # ---- Presets ----------------------------------------------------------
    def apply_preset(self, name: str) -> list[str]:
        """Apply a named preset. Returns the settings this mic can't take."""
        preset = PRESETS.get(name.lower())
        if preset is None:
            raise ValueError(f"Unknown preset '{name}'. Available: {list(PRESETS)}")
        return self.apply_settings(preset)

    def apply_settings(self, settings: dict) -> list[str]:
        """Apply settings shaped like a preset (keys: gain_db, sidetone_db,
        sidetone, headphones_db, pattern). Returns the keys this mic can't take."""
        skipped = []
        for key, control, method in _PRESET_SETTINGS:
            if key not in settings:
                continue
            if not self.supports(control):
                skipped.append(key)
                continue
            getattr(self, method)(settings[key])
        return skipped

    @staticmethod
    def preset_names() -> list[str]:
        return list(PRESETS)

    # ---- Diagnostics ------------------------------------------------------
    def diagnostics(self) -> dict:
        """Return a dict of diagnostic info for debugging."""
        return {
            "device_name": self.state.device_name,
            "vid": f"0x{self.state.vid:04X}" if self.state.vid else "N/A",
            "pid": f"0x{self.state.pid:04X}" if self.state.pid else "N/A",
            "alsa_card": self._alsa_card,
            "elements": dict(self._elements),
            "alsa_controls": {
                key: {
                    "numid": c.numid,
                    "type": c.type,
                    "values": c.values,
                    "range": [c.min, c.max] if c.type == "INTEGER" else None,
                    "dB": [c.db_min, c.db_max] if c.has_db else None,
                }
                for key, c in self._controls.items() if c.iface == "MIXER"
            },
            "hid_path": self._hid_path,
            "hid_verified": self.hid_verified,
            "hid_report_size": self._hid_report_size if self.hid_verified else None,
        }
