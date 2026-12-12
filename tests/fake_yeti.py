"""
Stand-ins for the Linux pieces blueyeti talks to, so the tests run anywhere.

FakeAmixer replaces the ``amixer`` binary. It keeps a mixer in memory, prints
``amixer contents`` in amixer's own layout and applies ``cset`` writes the way
alsa-lib parses them: a value without commas goes to every channel, booleans
take on/yes/digits, integers are clamped to the element's range, and anything
unparseable becomes the minimum rather than an error. Like amixer's
getopt_long, it reads any argument starting with "-" as an option unless a
"--" came before it, and it refuses writes to read-only elements.

make_fake_system() builds /proc/asound/cards and a /sys tree whose hidraw
links point where the kernel's do.
"""

from __future__ import annotations

import contextlib
import copy
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from blueyeti import device

# An original Blue Yeti (USB b58e:9e84) in `amixer -c 1 contents` format.
# Element names, ranges, dB limits and values are from the dump posted at
# https://bbs.archlinux.org/viewtopic.php?id=264882; the layout follows
# show_control() and decode_tlv() in alsa-utils' amixer.c.
YETI_CONTENTS = """\
numid=7,iface=MIXER,name='Mic Capture Switch'
  ; type=BOOLEAN,access=rw------,values=1
  : values=on
numid=8,iface=MIXER,name='Mic Capture Volume'
  ; type=INTEGER,access=rw---R--,values=2,min=0,max=22,step=0
  : values=22,22
  | dBminmax-min=-8.00dB,max=14.00dB
numid=3,iface=MIXER,name='Mic Playback Switch'
  ; type=BOOLEAN,access=rw------,values=1
  : values=off
numid=4,iface=MIXER,name='Mic Playback Volume'
  ; type=INTEGER,access=rw---R--,values=2,min=0,max=37,step=0
  : values=26,26
  | dBminmax-min=-30.00dB,max=7.00dB
numid=5,iface=MIXER,name='Speaker Playback Switch'
  ; type=BOOLEAN,access=rw------,values=1
  : values=on
numid=6,iface=MIXER,name='Speaker Playback Volume'
  ; type=INTEGER,access=rw---R--,values=2,min=0,max=40,step=0
  : values=21,21
  | dBminmax-min=-40.00dB,max=0.00dB
numid=2,iface=PCM,name='Capture Channel Map'
  ; type=INTEGER,access=r----R--,values=2,min=0,max=36,step=0
  : values=3,4
  | container
    | chmap-fixed=FL,FR
numid=1,iface=PCM,name='Playback Channel Map'
  ; type=INTEGER,access=r----R--,values=2,min=0,max=36,step=0
  : values=3,4
  | container
    | chmap-fixed=FL,FR
"""


def _element(numid, iface, name, type_, access, values, min_=0, max_=0, tlv=()):
    return {"numid": numid, "iface": iface, "name": name, "type": type_,
            "access": access, "values": list(values), "min": min_,
            "max": max_, "tlv": list(tlv)}


# The same mixer as data, for FakeAmixer.
YETI_ELEMENTS = [
    _element(7, "MIXER", "Mic Capture Switch", "BOOLEAN", "rw------", [True]),
    _element(8, "MIXER", "Mic Capture Volume", "INTEGER", "rw---R--", [22, 22],
             0, 22, ["| dBminmax-min=-8.00dB,max=14.00dB"]),
    _element(3, "MIXER", "Mic Playback Switch", "BOOLEAN", "rw------", [False]),
    _element(4, "MIXER", "Mic Playback Volume", "INTEGER", "rw---R--", [26, 26],
             0, 37, ["| dBminmax-min=-30.00dB,max=7.00dB"]),
    _element(5, "MIXER", "Speaker Playback Switch", "BOOLEAN", "rw------", [True]),
    _element(6, "MIXER", "Speaker Playback Volume", "INTEGER", "rw---R--", [21, 21],
             0, 40, ["| dBminmax-min=-40.00dB,max=0.00dB"]),
    _element(2, "PCM", "Capture Channel Map", "INTEGER", "r----R--", [3, 4],
             0, 36, ["| container", "  | chmap-fixed=FL,FR"]),
    _element(1, "PCM", "Playback Channel Map", "INTEGER", "r----R--", [3, 4],
             0, 36, ["| container", "  | chmap-fixed=FL,FR"]),
]

YETI_CARDS = """\
 0 [PCH            ]: HDA-Intel - HDA Intel PCH
                      HDA Intel PCH at 0xf7f10000 irq 32
 1 [Microphones    ]: USB-Audio - Yeti Stereo Microphone
                      Blue Microphones Yeti Stereo Microphone at usb-0000:00:14.0-1, full speed
"""

YETI_HID_ID = "0003:0000B58E:00009E84"


def _alsa_bool(text):
    """Boolean parsing from alsa-lib's snd_ctl_ascii_value_parse()."""
    lowered = text.lower()
    if lowered.startswith(("on", "up", "yes")):
        return True
    digits = re.match(r"\d+", lowered)
    return bool(digits) and int(digits.group()) > 0


class FakeAmixer:
    """In-memory `amixer` for one card. Call it like subprocess.run(cmd)."""

    def __init__(self, card="1", elements=YETI_ELEMENTS):
        self.card = card
        self.elements = copy.deepcopy(elements)
        self.commands = []      # the arguments after the options, for every call
        self.writes = []        # (element name, value) for every cset
        self.fail_writes = ""   # set to an error text to make cset fail
        self.unplugged = False  # set to make every command fail as if the mic were gone

    def value(self, name):
        return list(self._named(name)["values"])

    def set(self, name, values):
        self._named(name)["values"] = list(values)

    def render(self):
        return "".join(self._render_one(e) for e in self.elements)

    def __call__(self, cmd, **kwargs):
        args = list(cmd)
        if not args or args[0] != "amixer":
            raise AssertionError(f"unexpected command {cmd!r}")
        card, quiet, positional, i = None, False, [], 1
        while i < len(args):
            arg = args[i]
            if arg == "--":
                positional += args[i + 1:]
                break
            if arg.startswith("-") and arg != "-":
                if arg == "-q":
                    quiet = True
                elif arg == "-c" and i + 1 < len(args):
                    card, i = args[i + 1], i + 1
                else:
                    return self._done(cmd, 1, err=f"amixer: invalid option -- '{arg[1:]}'\n")
            else:
                positional.append(arg)
            i += 1
        self.commands.append(positional)
        if self.unplugged or card != self.card:
            return self._done(cmd, 1, err=f"amixer: Control hw:{card} open error: No such device\n")
        command, rest = (positional[0], positional[1:]) if positional else ("", [])

        if command == "contents" and not rest:
            return self._done(cmd, 0, out=self.render())
        if command == "cset" and len(rest) == 2:
            element = self._find(rest[0])
            if element is None:
                return self._done(cmd, 1, err="amixer: Cannot find the given element from control\n")
            if self.fail_writes:
                return self._done(cmd, 1, err=f"amixer: Control hw:{card} {self.fail_writes}\n")
            if element["access"][1] != "w":
                return self._done(cmd, 1, err=f"amixer: Control hw:{card} element write "
                                              "error: Operation not permitted\n")
            self._apply(element, rest[1])
            self.writes.append((element["name"], rest[1]))
            return self._done(cmd, 0, out="" if quiet else self._render_one(element))
        raise AssertionError(f"FakeAmixer does not implement {cmd!r}")

    # ---- internals ----------------------------------------------------------
    def _named(self, name):
        for element in self.elements:
            if element["name"] == name:
                return element
        raise KeyError(name)

    def _find(self, ident):
        numid = re.fullmatch(r"numid=(\d+)", ident)
        if numid:
            return next((e for e in self.elements if e["numid"] == int(numid.group(1))), None)
        named = re.fullmatch(r"name=(['\"]?)(.*)\1", ident)
        if named:
            return next((e for e in self.elements if e["name"] == named.group(2)), None)
        return None

    @staticmethod
    def _apply(element, value):
        count = len(element["values"])
        parts = value.split(",") if "," in value else [value] * count
        for idx, part in enumerate(parts[:count]):
            if not part:
                continue
            if element["type"] == "BOOLEAN":
                element["values"][idx] = _alsa_bool(part)
            else:
                number = re.match(r"\s*([+-]?\d+)", part)
                raw = int(number.group(1)) if number else element["min"]
                element["values"][idx] = max(element["min"], min(element["max"], raw))

    @staticmethod
    def _render_one(element):
        lines = [f"numid={element['numid']},iface={element['iface']},name='{element['name']}'"]
        head = (f"  ; type={element['type']},access={element['access']},"
                f"values={len(element['values'])}")
        if element["type"] == "INTEGER":
            head += f",min={element['min']},max={element['max']},step=0"
        lines.append(head)
        if element["type"] == "BOOLEAN":
            shown = ["on" if v else "off" for v in element["values"]]
        else:
            shown = [str(v) for v in element["values"]]
        lines.append("  : values=" + ",".join(shown))
        lines.extend("  " + line for line in element["tlv"])
        return "\n".join(lines) + "\n"

    @staticmethod
    def _done(cmd, code, out="", err=""):
        return subprocess.CompletedProcess(list(cmd), code, out, err)


def make_fake_system(root, hid_id=YETI_HID_ID, cards=YETI_CARDS):
    """Create root/proc and root/sys like the kernel lays them out.

    /sys/class/hidraw/hidraw3 links to the hidraw node under the HID device,
    and that node's `device` link points back up to the HID device, whose
    parent is the USB interface. Only the HID device's uevent has HID_ID.
    Pass hid_id=None for a system without a hidraw node.
    """
    root = Path(root)
    proc = root / "proc"
    (proc / "asound").mkdir(parents=True)
    (proc / "asound" / "cards").write_text(cards)

    sys_root = root / "sys"
    (sys_root / "class" / "hidraw").mkdir(parents=True)
    if hid_id:
        bus, vid, pid = hid_id.split(":")
        hid_name = f"{bus}:{vid[-4:]}:{pid[-4:]}.0004"
        usb_device = sys_root / "devices/pci0000:00/0000:00:14.0/usb1/1-1"
        usb_interface = usb_device / "1-1:1.3"
        hid_device = usb_interface / hid_name
        hidraw = hid_device / "hidraw" / "hidraw3"
        hidraw.mkdir(parents=True)
        product = f"{int(vid, 16):x}/{int(pid, 16):x}/100"
        (usb_device / "uevent").write_text(
            f"DEVTYPE=usb_device\nDRIVER=usb\nPRODUCT={product}\nBUSNUM=001\nDEVNUM=004\n")
        (usb_interface / "uevent").write_text(
            f"DEVTYPE=usb_interface\nDRIVER=usbhid\nPRODUCT={product}\nINTERFACE=3/0/0\n")
        (hid_device / "uevent").write_text(
            f"DRIVER=hid-generic\nHID_ID={hid_id}\n"
            "HID_NAME=Blue Microphones Yeti Stereo Microphone\n"
            "HID_PHYS=usb-0000:00:14.0-1/input3\n")
        (hidraw / "device").symlink_to(f"../../../{hid_name}")
        (sys_root / "class" / "hidraw" / "hidraw3").symlink_to(
            "../../" + str(hidraw.relative_to(sys_root)))
    return proc, sys_root


class FakeYetiTestCase(unittest.TestCase):
    """Gives each test a FakeAmixer and a temporary /proc and /sys."""

    def setUp(self):
        self._stack = contextlib.ExitStack()
        self.addCleanup(self._stack.close)
        self.tmp = Path(self._stack.enter_context(tempfile.TemporaryDirectory()))
        self.amixer = FakeAmixer()

    def install(self, hid_id=YETI_HID_ID, cards=YETI_CARDS):
        """Point blueyeti.device at the fake amixer, /proc and /sys."""
        proc, sys_root = make_fake_system(self.tmp, hid_id=hid_id, cards=cards)
        self._stack.enter_context(mock.patch.object(device, "_run", self.amixer))
        self._stack.enter_context(mock.patch.object(device, "PROC_ROOT", proc))
        self._stack.enter_context(mock.patch.object(device, "SYS_ROOT", sys_root))

    def connect(self, **kwargs):
        """Install the fakes and return a detected device (as the CLI and GUI
        use it: detect() reads the state, no refresh() after)."""
        self.install(**kwargs)
        dev = device.BlueYetiDevice()
        self.assertTrue(dev.detect(), "fake Yeti not detected")
        return dev

    def replace_cards(self, cards):
        """Rewrite the fake /proc/asound/cards, e.g. as after a replug."""
        (self.tmp / "proc" / "asound" / "cards").write_text(cards)
