"""The control panel writes to the mic only when the user changes something."""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from blueyeti import device

from .fake_yeti import FakeYetiTestCase

try:
    import tkinter
except ImportError:  # python3-tk is not installed
    tkinter = None


@unittest.skipIf(tkinter is None, "tkinter is not installed")
class ControlPanelTest(FakeYetiTestCase):
    def setUp(self):
        super().setUp()
        from blueyeti import gui
        self.gui = gui
        config_dir = self.tmp / "config"
        self._stack.enter_context(mock.patch.object(gui, "CONFIG_DIR", config_dir))
        self._stack.enter_context(
            mock.patch.object(gui, "CONFIG_FILE", config_dir / "settings.json"))
        self.install()

    def open_panel(self, connect=True):
        try:
            app = self.gui.BlueYetiControlPanel(device=device.BlueYetiDevice())
        except tkinter.TclError as exc:
            self.skipTest(f"no display for Tk: {exc}")
        self.addCleanup(self.close, app)
        app.withdraw()
        if connect:
            app._try_connect()
        return app

    @staticmethod
    def close(app):
        try:
            app.destroy()
        except tkinter.TclError:
            pass  # the test closed it already

    def save_settings(self, settings):
        self.gui.CONFIG_DIR.mkdir(parents=True)
        self.gui.CONFIG_FILE.write_text(json.dumps(settings))

    def settle(self, app, seconds=None):
        """Let debounced writes (or other short timers) fire."""
        time.sleep(self.gui.WRITE_DELAY_MS / 1000 + 0.05 if seconds is None else seconds)
        app.update()

    def assert_close_cancels(self, app, jobs):
        """Close the panel, then check none of its after() jobs is left."""
        interp = app.tk
        others = interp.call("after", "60000", "list")  # not the panel's
        app.destroy()
        interp.call("after", "info", others)  # `after info` still works here...
        for job in jobs:  # ...and finds none of the panel's callbacks
            with self.assertRaises(tkinter.TclError, msg=job):
                interp.call("after", "info", job)
        interp.call("after", "cancel", others)

    def test_connecting_and_refreshing_write_nothing(self):
        app = self.open_panel()
        self.amixer.set("Mic Capture Volume", [0, 0])  # changed in alsamixer, say
        app._refresh_once()
        self.assertEqual(app._gain_scale.get(), -8.0)
        self.assertEqual(app._gain_val.cget("text"), "-8.0 dB")
        self.settle(app)
        self.assertEqual(self.amixer.writes, [])

    def test_slider_drag_writes_once_when_it_settles(self):
        app = self.open_panel()
        for db in (5.0, 6.0, 7.0):
            app._gain_scale.set(db)
        self.assertEqual(self.amixer.writes, [])
        self.settle(app)
        self.assertEqual([name for name, _ in self.amixer.writes], ["Mic Capture Volume"])
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [15, 15])  # +7 dB

    def test_settings_saved_on_the_old_scale_are_not_applied(self):
        # 0-255 values from before the dB scale would be nonsense as dB.
        self.save_settings(
            {"sidetone": 0, "gain": 128, "headphone_vol": 200, "pattern": 1, "muted": True})
        self.open_panel()
        self.assertEqual(self.amixer.writes, [])

    def test_saved_levels_are_restored_but_not_mute_or_bad_values(self):
        self.save_settings({"version": 2, "gain_db": 3.0, "sidetone_db": -20.0,
                            "sidetone": True, "muted": True,
                            "headphones_db": 10 ** 400,  # valid JSON, too big for a float
                            "pattern": "cardioid"})
        with self.assertLogs("blueyeti.gui", "WARNING") as logs:
            app = self.open_panel()
        self.assertIn("headphones_db, pattern", "\n".join(logs.output))
        self.settle(app)
        self.assertEqual(self.amixer.writes, [("Mic Capture Volume", "11"),   # +3 dB
                                              ("Mic Playback Volume", "10"),  # -20 dB
                                              ("Mic Playback Switch", "on")])

    def test_losing_the_mic_shows_disconnected_then_reconnects(self):
        self._stack.enter_context(mock.patch.object(self.gui, "RECONNECT_MS", 10))
        app = self.open_panel()
        self.amixer.unplugged = True
        app._refresh_once()
        self.assertFalse(app._connected)
        self.assertIn("Disconnected", app._status_label.cget("text"))
        self.assertIn("No Blue Yeti detected", app._device_label.cget("text"))
        self.assertIn("disabled", app._gain_scale.state())

        self.amixer.unplugged = False
        self.settle(app, 0.05)  # the scheduled retry fires
        self.assertTrue(app._connected)
        self.assertNotIn("disabled", app._gain_scale.state())
        self.assertEqual(self.amixer.writes, [])

    def test_controls_the_mic_lacks_show_no_stale_state(self):
        self.amixer.set("Mic Playback Switch", [True])
        app = self.open_panel()
        self.assertTrue(app._sidetone_on.get())
        self.assertEqual(app._pattern_var.get(), -1)  # no pattern button selected

        # Reconnect to a mic without a sidetone switch.
        self.amixer.elements = [e for e in self.amixer.elements
                                if e["name"] != "Mic Playback Switch"]
        self.amixer.unplugged = True
        app._refresh_once()
        self.amixer.unplugged = False
        app._try_connect()
        self.assertTrue(app._connected)
        self.assertFalse(app._sidetone_on.get())
        self.assertIn("disabled", app._sidetone_check.state())

    def test_presets_are_disabled_when_the_mic_has_no_usb_controls(self):
        self.replace_cards("--- no soundcards ---\n")  # found over HID only
        app = self.open_panel()
        self.assertTrue(app._connected)
        for button in app._preset_buttons:
            self.assertIn("disabled", button.state())

    def test_closing_before_connecting_cancels_the_connect_attempt(self):
        app = self.open_panel(connect=False)
        jobs = [app._connect_job, app._refresh_job]
        self.assertTrue(all(jobs))
        self.assert_close_cancels(app, jobs)

    def test_closing_cancels_the_refresh_and_delayed_writes(self):
        app = self.open_panel()
        app._gain_scale.set(5.0)  # starts a delayed write
        jobs = [app._refresh_job, *app._pending.values()]
        self.assertEqual(len(jobs), 2)
        self.assert_close_cancels(app, jobs)
        self.assertEqual(self.amixer.writes, [])


if __name__ == "__main__":
    unittest.main()
