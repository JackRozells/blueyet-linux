"""blueyeti.device against a fake original Blue Yeti (b58e:9e84)."""

from __future__ import annotations

import copy
import unittest
from unittest import mock

from blueyeti import device
from blueyeti.device import BlueYetiError, PolarPattern, UnsupportedControl

from .fake_yeti import YETI_CONTENTS, YETI_ELEMENTS, FakeAmixer, FakeYetiTestCase

VERIFIED_YETI = {(0xB58E, 0x9E84)}


class ParseContentsTest(unittest.TestCase):
    def test_reads_names_ranges_values_and_db_limits(self):
        controls = device.parse_amixer_contents(YETI_CONTENTS)
        gain = controls["Mic Capture Volume"]
        self.assertEqual((gain.numid, gain.min, gain.max), (8, 0, 22))
        self.assertEqual(gain.values, [22, 22])
        self.assertEqual((gain.db_min, gain.db_max), (-8.0, 14.0))
        self.assertEqual(controls["Mic Playback Switch"].values, [False])
        self.assertEqual(controls["Speaker Playback Switch"].values, [True])
        # The channel map's TLV is a container, not a dB range.
        self.assertIsNone(controls["Playback Channel Map,iface=PCM"].db_min)

    def test_reads_minmax_mute_and_scale_db_formats(self):
        text = (
            "numid=1,iface=MIXER,name='A Volume'\n"
            "  ; type=INTEGER,access=rw---R--,values=1,min=0,max=10,step=0\n"
            "  : values=5\n"
            "  | dBminmaxmute-min=-20.00dB,max=0.00dB\n"
            "numid=2,iface=MIXER,name='B Volume'\n"
            "  ; type=INTEGER,access=rw---R--,values=1,min=0,max=100,step=0\n"
            "  : values=100\n"
            "  | dBscale-min=-50.00dB,step=0.50dB,mute=1\n"
        )
        controls = device.parse_amixer_contents(text)
        self.assertEqual((controls["A Volume"].db_min, controls["A Volume"].db_max), (-20.0, 0.0))
        self.assertEqual((controls["B Volume"].db_min, controls["B Volume"].db_max), (-50.0, 0.0))

    def test_a_piecewise_db_range_is_not_read_as_one_linear_scale(self):
        # decode_tlv() layout for a dBrange: each piece's scale is nested deeper.
        text = (
            "numid=1,iface=MIXER,name='C Volume'\n"
            "  ; type=INTEGER,access=rw---R--,values=1,min=0,max=127,step=0\n"
            "  : values=100\n"
            "  | dBrange-\n"
            "    rangemin=0,,rangemax=0\n"
            "      | dBscale-min=-99.99dB,step=0.00dB,mute=1\n"
            "    rangemin=1,,rangemax=127\n"
            "      | dBscale-min=-63.00dB,step=0.50dB,mute=0\n"
            "\n"
            "numid=2,iface=MIXER,name='D Volume'\n"
            "  ; type=INTEGER,access=rw---R--,values=1,min=0,max=10,step=0\n"
            "  : values=5\n"
            "  | dBminmax-min=-20.00dB,max=0.00dB\n"
        )
        controls = device.parse_amixer_contents(text)
        self.assertFalse(controls["C Volume"].has_db)
        self.assertEqual(controls["C Volume"].values, [100])
        self.assertTrue(controls["D Volume"].has_db)  # the next element is read normally

    def test_keys_elements_apart_by_index_device_subdevice_and_interface(self):
        text = (
            "numid=1,iface=MIXER,name='X Switch'\n"
            "numid=2,iface=MIXER,name='X Switch',index=1\n"
            "numid=3,iface=MIXER,name='X Switch',device=1\n"
            "numid=4,iface=MIXER,name='X Switch',device=1,subdevice=2\n"
            "numid=5,iface=PCM,name='X Switch'\n"
        )
        controls = device.parse_amixer_contents(text)
        self.assertEqual({key: c.numid for key, c in controls.items()}, {
            "X Switch": 1,
            "X Switch,index=1": 2,
            "X Switch,device=1": 3,
            "X Switch,device=1,subdevice=2": 4,
            "X Switch,iface=PCM": 5,  # can't shadow the mixer element
        })
        self.assertEqual(controls["X Switch,device=1"].name, "X Switch")

    def test_fake_amixer_prints_the_same_layout(self):
        # Guards the other tests: the fake must print what the parser sees on a real Yeti.
        self.assertEqual(FakeAmixer().render(), YETI_CONTENTS)


class DetectTest(FakeYetiTestCase):
    def test_maps_each_control_to_its_yeti_mixer_element(self):
        dev = self.connect()
        self.assertEqual(dev.diagnostics()["elements"], {
            "sidetone": "Mic Playback Switch",
            "sidetone_level": "Mic Playback Volume",
            "mute": "Mic Capture Switch",
            "gain": "Mic Capture Volume",
            "headphones": "Speaker Playback Volume",
        })

    def test_finds_the_yetis_hidraw_node(self):
        dev = self.connect()
        self.assertEqual(dev.state.hid_path, "/dev/hidraw3")
        self.assertEqual((dev.state.vid, dev.state.pid), (0xB58E, 0x9E84))

    def test_ignores_hidraw_nodes_of_other_devices(self):
        dev = self.connect(hid_id="0003:0000046D:0000C52B")
        self.assertIsNone(dev.state.hid_path)

    def test_another_blue_mic_is_not_taken_for_a_yeti(self):
        cards = (" 1 [Snowball       ]: USB-Audio - Blue Snowball\n"
                 "                      BLUE MICROPHONE Blue Snowball at usb-0000:00:14.0-2, full speed\n")
        self.install(cards=cards, hid_id=None)
        self.assertFalse(device.BlueYetiDevice().detect())

    def test_finds_a_yeti_named_only_in_the_long_name(self):
        cards = (" 0 [PCH            ]: HDA-Intel - HDA Intel PCH\n"
                 "                      HDA Intel PCH at 0xf7f10000 irq 32\n"
                 " 1 [Microphone     ]: USB-Audio - USB Microphone\n"
                 "                      Logitech Yeti at usb-0000:00:14.0-1, full speed\n")
        dev = self.connect(cards=cards, hid_id=None)
        self.assertEqual(dev.state.alsa_card, "1")

    def test_a_logitech_g733_headset_is_not_taken_for_a_yeti(self):
        # 046d:0ab5 was once listed as a Logitech Yeti Nano.
        self.amixer = FakeAmixer(card="2")
        cards = (" 1 [Headset        ]: USB-Audio - G733 Gaming Headset\n"
                 "                      Logitech G733 Gaming Headset at usb-0000:00:14.0-2, full speed\n"
                 " 2 [Microphones    ]: USB-Audio - Yeti Stereo Microphone\n"
                 "                      Blue Microphones Yeti Stereo Microphone at usb-0000:00:14.0-1, full speed\n")
        dev = self.connect(cards=cards, hid_id="0003:0000046D:00000AB5")
        self.assertEqual(dev.state.alsa_card, "2")
        self.assertIsNone(dev.state.hid_path)


class CardIdentityTest(FakeYetiTestCase):
    """After an unplug, another device can take the Yeti's card number."""

    OTHER_DEVICE = (" 1 [Device         ]: USB-Audio - USB PnP Sound Device\n"
                    "                      C-Media Electronics Inc. USB PnP Sound Device"
                    " at usb-0000:00:14.0-1, full speed\n")

    def test_refresh_fails_once_the_card_is_another_device(self):
        dev = self.connect()
        self.replace_cards(self.OTHER_DEVICE)
        with self.assertRaises(device.AlsaError):
            dev.refresh()

    def test_writes_stop_once_the_card_is_another_device(self):
        dev = self.connect()
        self.replace_cards(self.OTHER_DEVICE)
        with self.assertRaises(device.AlsaError):
            dev.set_gain(3.0)
        self.assertEqual(self.amixer.writes, [])

    def test_refresh_carries_on_while_the_card_is_unchanged(self):
        dev = self.connect()
        self.amixer.set("Mic Capture Volume", [0, 0])
        dev.refresh()
        self.assertEqual(dev.state.gain_db, -8.0)


class RefreshTest(FakeYetiTestCase):
    def test_reports_each_control_in_db(self):
        state = self.connect().state
        self.assertIs(state.sidetone, False)
        self.assertEqual(state.sidetone_db, -4.0)     # raw 26 of 0..37 over -30..+7 dB
        self.assertEqual(state.gain_db, 14.0)         # raw 22 of 0..22 over -8..+14 dB
        self.assertEqual(state.headphones_db, -19.0)  # raw 21 of 0..40 over -40..0 dB
        self.assertIs(state.muted, False)


class SidetoneTest(FakeYetiTestCase):
    def setUp(self):
        super().setUp()
        self.amixer.set("Mic Playback Switch", [True])  # the Yeti powers up with it on

    def test_off_switches_off_the_loopback_and_nothing_else(self):
        dev = self.connect()
        dev.set_sidetone(False)
        self.assertEqual(self.amixer.value("Mic Playback Switch"), [False])
        self.assertEqual([name for name, _ in self.amixer.writes], ["Mic Playback Switch"])
        self.assertIs(dev.state.sidetone, False)

    def test_level_sets_the_loopback_volume_only(self):
        dev = self.connect()
        dev.set_sidetone_level(-20.0)
        self.assertEqual(self.amixer.value("Mic Playback Volume"), [10, 10])
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [22, 22])


class GainTest(FakeYetiTestCase):
    def test_sets_capture_volume_and_leaves_the_loopback_level(self):
        dev = self.connect()
        dev.set_gain(3.0)
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [11, 11])
        self.assertEqual(self.amixer.value("Mic Playback Volume"), [26, 26])

    def test_rounds_to_the_nearest_step_and_reports_it(self):
        dev = self.connect()
        dev.set_gain(2.6)
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [11, 11])
        self.assertEqual(dev.state.gain_db, 3.0)

    def test_clamps_to_the_device_range(self):
        dev = self.connect()
        dev.set_gain(40.0)
        self.assertEqual(dev.state.gain_db, 14.0)
        dev.set_gain(-50.0)
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [0, 0])
        self.assertEqual(dev.state.gain_db, -8.0)

    def test_percent_spans_the_db_range(self):
        dev = self.connect()
        self.assertEqual(dev.percent_to_db("gain", 0), -8.0)
        self.assertEqual(dev.percent_to_db("gain", 100), 14.0)
        self.assertEqual(dev.percent_to_db("headphones", 50), -20.0)


class HeadphoneTest(FakeYetiTestCase):
    def test_sets_the_speaker_volume(self):
        dev = self.connect()
        dev.set_headphone_volume(-12.0)
        self.assertEqual(self.amixer.value("Speaker Playback Volume"), [28, 28])


class MuteTest(FakeYetiTestCase):
    def test_mute_turns_off_capture_and_leaves_the_loopback(self):
        self.amixer.set("Mic Playback Switch", [True])
        dev = self.connect()
        dev.set_mute(True)
        self.assertEqual(self.amixer.value("Mic Capture Switch"), [False])
        self.assertEqual(self.amixer.value("Mic Playback Switch"), [True])

    def test_toggle_starts_from_the_hardware_state(self):
        self.amixer.set("Mic Capture Switch", [False])  # muted before we start
        dev = self.connect()
        dev.toggle_mute()
        self.assertEqual(self.amixer.value("Mic Capture Switch"), [True])


class HidGatingTest(FakeYetiTestCase):
    def setUp(self):
        super().setUp()
        self.hid_writes = []

        def record(path, data):
            self.hid_writes.append(bytes(data))
            return True

        patcher = mock.patch.object(device, "_hid_set_feature", side_effect=record)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pattern_is_refused_while_the_protocol_is_unverified(self):
        dev = self.connect()
        with self.assertRaises(UnsupportedControl):
            dev.set_pattern(PolarPattern.OMNIDIRECTIONAL)
        self.assertEqual(self.hid_writes, [])

    def test_never_writes_a_report_it_could_not_read(self):
        with mock.patch.object(device, "HID_VERIFIED_MODELS", VERIFIED_YETI), \
                mock.patch.object(device, "_hid_get_feature", return_value=None):
            dev = self.connect()
            with self.assertRaises(BlueYetiError) as raised:
                dev.set_pattern(PolarPattern.OMNIDIRECTIONAL)
        # Refused because the read failed, not because HID was switched off.
        self.assertNotIsInstance(raised.exception, UnsupportedControl)
        self.assertEqual(self.hid_writes, [])

    def test_detect_reads_the_pattern_of_a_verified_model(self):
        report = bytes([0x00, 0x80, 0x02, 0x00, 0x00])
        with mock.patch.object(device, "HID_VERIFIED_MODELS", VERIFIED_YETI), \
                mock.patch.object(device, "_hid_get_feature", return_value=report):
            dev = self.connect()  # detect() only, no refresh()
        self.assertEqual(dev.state.pattern, PolarPattern.OMNIDIRECTIONAL)

    def test_verified_model_changes_only_the_pattern_byte(self):
        report = bytes([0x00, 0x80, 0x01, 0x00, 0x00])
        with mock.patch.object(device, "HID_VERIFIED_MODELS", VERIFIED_YETI), \
                mock.patch.object(device, "_hid_get_feature", return_value=report):
            dev = self.connect()
            dev.set_pattern(PolarPattern.OMNIDIRECTIONAL)
        self.assertEqual(self.hid_writes, [bytes([0x00, 0x80, 0x02, 0x00, 0x00])])


class AmixerErrorTest(FakeYetiTestCase):
    def test_failed_write_raises_with_amixers_message(self):
        dev = self.connect()
        self.amixer.fail_writes = "element write error: Input/output error"
        with self.assertRaises(device.AlsaError) as raised:
            dev.set_gain(3.0)
        self.assertIn("Input/output error", str(raised.exception))

    def test_negative_raw_values_are_not_read_as_options(self):
        # USB mics count raw steps from 0, but on an element whose range goes
        # below 0, amixer's getopt would take "-10" for an option.
        elements = copy.deepcopy(YETI_ELEMENTS)
        gain = next(e for e in elements if e["name"] == "Mic Capture Volume")
        gain.update(min=-20, max=20, values=[0, 0],
                    tlv=["| dBminmax-min=-10.00dB,max=10.00dB"])
        self.amixer = FakeAmixer(elements=elements)
        dev = self.connect()
        dev.set_gain(-5.0)
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [-10, -10])
        self.assertEqual(dev.state.gain_db, -5.0)


class PresetTest(FakeYetiTestCase):
    def test_silent_monitor_only_turns_off_the_sidetone(self):
        self.amixer.set("Mic Playback Switch", [True])
        dev = self.connect()
        dev.apply_preset("silent_monitor")
        self.assertEqual(self.amixer.value("Mic Playback Switch"), [False])
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [22, 22])
        self.assertEqual(self.amixer.value("Speaker Playback Volume"), [21, 21])

    def test_applies_levels_and_reports_what_the_mic_cannot_take(self):
        preset = {"gain_db": 3.0, "headphones_db": -12.0, "pattern": PolarPattern.CARDIOID}
        with mock.patch.dict(device.PRESETS, {"test": preset}):
            dev = self.connect()
            skipped = dev.apply_preset("test")
        self.assertEqual(skipped, ["pattern"])
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [11, 11])
        self.assertEqual(self.amixer.value("Speaker Playback Volume"), [28, 28])


if __name__ == "__main__":
    unittest.main()
