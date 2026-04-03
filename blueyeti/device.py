"""
Blue Yeti USB HID + ALSA device communication.

The Blue Yeti exposes controls via two interfaces:
  1. ALSA mixer: Sidetone (monitoring), Speaker (headphone vol), PCM/Mic (gain)
  2. USB HID: Polar pattern, mute LED state, gain knob readback

This module wraps both to provide a unified control surface.
"""

import os
import re
import glob
import struct
import subprocess
import logging
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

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
    (0x046D, 0x0AB5, "Blue Yeti Nano (Logitech)"),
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


# ---------------------------------------------------------------------------
# HID protocol constants (from reverse-engineering community)
# ---------------------------------------------------------------------------
# Feature report layout for the standard Blue Yeti (FW-dependent):
#   Byte 0 : Report ID (usually 0x00 on hidraw, or implicit)
#   Byte 1 : Volume / Gain (0–255)
#   Byte 2 : Polar pattern (see PolarPattern)
#   Byte 3 : Mute state (0x00 = unmuted, 0x01 = muted)
#   Byte 4 : Sidetone/monitor level (0–255), not present on all FW

# Some variants use a 64-byte feature report; others use shorter ones.
# We try multiple report sizes during probing.

HID_REPORT_SIZES = [64, 16, 8, 5, 4]

# Offsets into the feature report (standard Blue Yeti)
OFF_GAIN = 1
OFF_PATTERN = 2
OFF_MUTE = 3
OFF_SIDETONE = 4  # only on some firmware versions


@dataclass
class YetiState:
    """Snapshot of current microphone state."""
    gain: int = 128            # 0–255
    pattern: PolarPattern = PolarPattern.CARDIOID
    muted: bool = False
    sidetone: int = 0          # 0–255 (0 = off)
    headphone_vol: int = 128   # 0–255, from ALSA
    # Device metadata
    device_name: str = ""
    alsa_card: Optional[str] = None
    hid_path: Optional[str] = None
    vid: int = 0
    pid: int = 0


# ---------------------------------------------------------------------------
# ALSA mixer helpers (no dependency on pyalsaaudio — uses amixer CLI)
# ---------------------------------------------------------------------------
def _find_alsa_card() -> Optional[str]:
    """Find the ALSA card name/number for a Blue Yeti device."""
    try:
        cards_path = Path("/proc/asound/cards")
        if not cards_path.exists():
            return None
        text = cards_path.read_text()
        for line in text.splitlines():
            lower = line.lower()
            if "yeti" in lower or "blue" in lower:
                match = re.match(r"\s*(\d+)\s", line)
                if match:
                    return match.group(1)
    except Exception as e:
        logger.warning("ALSA card detection failed: %s", e)
    return None


def _amixer(card: str, *args) -> str:
    """Run amixer and return stdout."""
    cmd = ["amixer", "-c", card] + list(args)
    logger.debug("Running: %s", " ".join(cmd))
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    return result.stdout


def _parse_volume(output: str) -> Optional[int]:
    """Extract first percentage value from amixer output."""
    match = re.search(r"\[(\d+)%\]", output)
    if match:
        return int(match.group(1))
    return None


def _set_alsa_control(card: str, control: str, value: int):
    """Set an ALSA mixer control to a percentage value."""
    _amixer(card, "sset", control, f"{value}%")


def _get_alsa_control(card: str, control: str) -> Optional[int]:
    """Get an ALSA mixer control's percentage value."""
    out = _amixer(card, "sget", control)
    return _parse_volume(out)


def list_alsa_controls(card: str) -> list[str]:
    """List available ALSA mixer control names for a card."""
    out = _amixer(card, "scontrols")
    controls = []
    for line in out.splitlines():
        match = re.search(r"'(.+?)'", line)
        if match:
            controls.append(match.group(1))
    return controls


# ---------------------------------------------------------------------------
# HID helpers (uses hidraw directly — no pip dependency needed)
# ---------------------------------------------------------------------------
def _find_hidraw_paths() -> list[tuple[str, int, int, str]]:
    """Scan /sys/class/hidraw/ for Blue Yeti HID devices.
    Returns [(hidraw_path, vid, pid, device_name), ...]
    """
    results = []
    for hidraw in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        dev_name = os.path.basename(hidraw)
        dev_path = f"/dev/{dev_name}"
        # Walk up sysfs to find the USB device
        uevent_paths = glob.glob(f"{hidraw}/device/../uevent") + \
                       glob.glob(f"{hidraw}/device/../../uevent")
        for ue in uevent_paths:
            try:
                text = Path(ue).read_text()
            except Exception:
                continue
            # Look for HID_ID line: HID_ID=0003:0000B58E:00009E84
            match = re.search(r"HID_ID=\w+:([0-9A-Fa-f]+):([0-9A-Fa-f]+)", text)
            if match:
                vid = int(match.group(1), 16)
                pid = int(match.group(2), 16)
                for known_vid, known_pid, name in KNOWN_DEVICES:
                    if vid == known_vid and pid == known_pid:
                        results.append((dev_path, vid, pid, name))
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
        self.state = YetiState()
        self._alsa_card: Optional[str] = None
        self._hid_path: Optional[str] = None
        self._hid_report_size: int = 64
        self._alsa_controls: list[str] = []
        self._sidetone_control: Optional[str] = None
        self._speaker_control: Optional[str] = None
        self._mic_control: Optional[str] = None

    # ---- Discovery --------------------------------------------------------
    def detect(self) -> bool:
        """Detect a connected Blue Yeti and configure paths."""
        found = False

        # ALSA
        card = _find_alsa_card()
        if card:
            self._alsa_card = card
            self.state.alsa_card = card
            self._alsa_controls = list_alsa_controls(card)
            logger.info("ALSA card %s controls: %s", card, self._alsa_controls)
            # Map well-known control names
            for c in self._alsa_controls:
                cl = c.lower()
                if "sidetone" in cl or "monitor" in cl:
                    self._sidetone_control = c
                elif "speaker" in cl or "headphone" in cl or "pcm playback" in cl:
                    self._speaker_control = c
                elif "mic" in cl or "capture" in cl:
                    self._mic_control = c
            # If no sidetone found, try "Speaker" — some Yeti firmware
            # exposes sidetone as the speaker control
            if not self._sidetone_control and self._speaker_control:
                logger.info("No dedicated sidetone control; using '%s'", self._speaker_control)
            found = True

        # HID
        hid_devs = _find_hidraw_paths()
        if hid_devs:
            self._hid_path, vid, pid, name = hid_devs[0]
            self.state.hid_path = self._hid_path
            self.state.vid = vid
            self.state.pid = pid
            self.state.device_name = name
            # Probe report size
            probe = _probe_hid_report(self._hid_path)
            if probe:
                _, self._hid_report_size = probe
                logger.info("HID device %s report size: %d", self._hid_path, self._hid_report_size)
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
    def has_alsa(self) -> bool:
        return self._alsa_card is not None

    @property
    def available_controls(self) -> list[str]:
        return list(self._alsa_controls)

    # ---- Reading state ----------------------------------------------------
    def refresh(self):
        """Read current state from hardware."""
        # ALSA controls
        if self._alsa_card:
            if self._sidetone_control:
                v = _get_alsa_control(self._alsa_card, self._sidetone_control)
                if v is not None:
                    self.state.sidetone = int(v * 2.55)  # pct -> 0-255
            if self._speaker_control:
                v = _get_alsa_control(self._alsa_card, self._speaker_control)
                if v is not None:
                    self.state.headphone_vol = int(v * 2.55)
            if self._mic_control:
                v = _get_alsa_control(self._alsa_card, self._mic_control)
                if v is not None:
                    self.state.gain = int(v * 2.55)

        # HID feature report
        if self._hid_path:
            data = _hid_get_feature(self._hid_path, 0x00, self._hid_report_size)
            if data and len(data) > OFF_MUTE:
                self.state.gain = data[OFF_GAIN] if data[OFF_GAIN] else self.state.gain
                try:
                    self.state.pattern = PolarPattern(data[OFF_PATTERN])
                except ValueError:
                    pass
                self.state.muted = bool(data[OFF_MUTE])
                if len(data) > OFF_SIDETONE and data[OFF_SIDETONE]:
                    self.state.sidetone = data[OFF_SIDETONE]

    # ---- Sidetone / monitoring --------------------------------------------
    def set_sidetone(self, level: int):
        """Set sidetone (audio monitoring feedback) 0-255. 0 = off."""
        level = max(0, min(255, level))
        self.state.sidetone = level
        pct = int(level / 2.55)
        # ALSA path (most reliable)
        if self._alsa_card:
            ctrl = self._sidetone_control or self._speaker_control
            if ctrl:
                _set_alsa_control(self._alsa_card, ctrl, pct)
                return
        # HID fallback
        if self._hid_path:
            self._write_hid_field(OFF_SIDETONE, level)

    def get_sidetone(self) -> int:
        self.refresh()
        return self.state.sidetone

    # ---- Gain -------------------------------------------------------------
    def set_gain(self, level: int):
        """Set microphone gain 0-255."""
        level = max(0, min(255, level))
        self.state.gain = level
        pct = int(level / 2.55)
        if self._alsa_card and self._mic_control:
            _set_alsa_control(self._alsa_card, self._mic_control, pct)
        if self._hid_path:
            self._write_hid_field(OFF_GAIN, level)

    # ---- Polar pattern ----------------------------------------------------
    def set_pattern(self, pattern: PolarPattern):
        """Set the polar pickup pattern."""
        self.state.pattern = pattern
        if self._hid_path:
            self._write_hid_field(OFF_PATTERN, int(pattern))

    # ---- Mute -------------------------------------------------------------
    def set_mute(self, muted: bool):
        """Set mute state."""
        self.state.muted = muted
        if self._hid_path:
            self._write_hid_field(OFF_MUTE, 0x01 if muted else 0x00)
        # Also set ALSA capture switch if available
        if self._alsa_card:
            try:
                val = "off" if muted else "on"
                _amixer(self._alsa_card, "sset", "Mic", val)
            except Exception:
                pass

    def toggle_mute(self):
        self.set_mute(not self.state.muted)

    # ---- Headphone volume -------------------------------------------------
    def set_headphone_volume(self, level: int):
        """Set headphone output volume 0-255."""
        level = max(0, min(255, level))
        self.state.headphone_vol = level
        pct = int(level / 2.55)
        if self._alsa_card and self._speaker_control:
            _set_alsa_control(self._alsa_card, self._speaker_control, pct)

    # ---- HID low-level ----------------------------------------------------
    def _write_hid_field(self, offset: int, value: int):
        """Read-modify-write a single byte in the HID feature report."""
        if not self._hid_path:
            return
        data = _hid_get_feature(self._hid_path, 0x00, self._hid_report_size)
        if data is None:
            # Build from scratch
            data = bytearray(self._hid_report_size)
        else:
            data = bytearray(data)
        if offset < len(data):
            data[offset] = value
            _hid_set_feature(self._hid_path, bytes(data))

    # ---- Presets ----------------------------------------------------------
    def apply_preset(self, name: str):
        """Apply a named preset configuration."""
        presets = {
            "streaming": {
                "gain": 128, "pattern": PolarPattern.CARDIOID,
                "sidetone": 0, "headphone_vol": 180,
            },
            "podcast": {
                "gain": 160, "pattern": PolarPattern.CARDIOID,
                "sidetone": 0, "headphone_vol": 200,
            },
            "interview": {
                "gain": 140, "pattern": PolarPattern.BIDIRECTIONAL,
                "sidetone": 64, "headphone_vol": 180,
            },
            "conference": {
                "gain": 180, "pattern": PolarPattern.OMNIDIRECTIONAL,
                "sidetone": 80, "headphone_vol": 160,
            },
            "music": {
                "gain": 100, "pattern": PolarPattern.STEREO,
                "sidetone": 128, "headphone_vol": 200,
            },
            "silent_monitor": {
                "gain": 128, "pattern": PolarPattern.CARDIOID,
                "sidetone": 0, "headphone_vol": 128,
            },
        }
        p = presets.get(name.lower())
        if not p:
            raise ValueError(f"Unknown preset '{name}'. Available: {list(presets.keys())}")
        self.set_gain(p["gain"])
        self.set_pattern(p["pattern"])
        self.set_sidetone(p["sidetone"])
        self.set_headphone_volume(p["headphone_vol"])

    @staticmethod
    def preset_names() -> list[str]:
        return ["streaming", "podcast", "interview", "conference", "music", "silent_monitor"]

    # ---- Diagnostics ------------------------------------------------------
    def diagnostics(self) -> dict:
        """Return a dict of diagnostic info for debugging."""
        return {
            "device_name": self.state.device_name,
            "vid": f"0x{self.state.vid:04X}" if self.state.vid else "N/A",
            "pid": f"0x{self.state.pid:04X}" if self.state.pid else "N/A",
            "alsa_card": self._alsa_card,
            "alsa_controls": self._alsa_controls,
            "sidetone_control": self._sidetone_control,
            "speaker_control": self._speaker_control,
            "mic_control": self._mic_control,
            "hid_path": self._hid_path,
            "hid_report_size": self._hid_report_size,
        }
