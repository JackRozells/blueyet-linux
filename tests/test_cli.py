"""blueyeti-cli commands against a fake original Blue Yeti."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

from blueyeti import cli

from .fake_yeti import FakeYetiTestCase


class CliTest(FakeYetiTestCase):
    def setUp(self):
        super().setUp()
        self.install()

    def run_cli(self, *argv):
        """Run blueyeti-cli in-process; return (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main(list(argv))
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        return code, out.getvalue(), err.getvalue()

    def test_sidetone_off_switches_off_the_loopback(self):
        self.amixer.set("Mic Playback Switch", [True])
        code, _, err = self.run_cli("sidetone", "off")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.amixer.value("Mic Playback Switch"), [False])
        self.assertEqual(self.amixer.value("Speaker Playback Volume"), [21, 21])

    def test_sidetone_zero_still_means_off(self):
        self.amixer.set("Mic Playback Switch", [True])
        self.run_cli("sidetone", "0")
        self.assertEqual(self.amixer.value("Mic Playback Switch"), [False])

    def test_sidetone_level_also_turns_the_sidetone_on(self):
        code, _, err = self.run_cli("sidetone", "-20dB")
        self.assertEqual(code, 0, err)
        # Level first, so the loopback never comes on at the old level.
        self.assertEqual(self.amixer.writes,
                         [("Mic Playback Volume", "10"), ("Mic Playback Switch", "on")])
        self.assertEqual(self.amixer.value("Mic Playback Volume"), [10, 10])
        self.assertEqual(self.amixer.value("Mic Playback Switch"), [True])

    def test_negative_db_values_reach_the_mixer(self):
        code, _, err = self.run_cli("volume", "-12dB")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.amixer.value("Speaker Playback Volume"), [28, 28])

    def test_percent_values_span_the_controls_range(self):
        code, _, err = self.run_cli("gain", "50%")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.amixer.value("Mic Capture Volume"), [11, 11])

    def test_numbers_without_a_unit_are_rejected(self):
        # A 0-255 value from the old scale must not be taken as +128 dB.
        code, _, err = self.run_cli("gain", "128")
        self.assertEqual(code, 2)
        self.assertIn("dB", err)
        self.assertEqual(self.amixer.writes, [])

    def test_mute_without_argument_toggles_between_runs(self):
        self.run_cli("mute")
        self.assertEqual(self.amixer.value("Mic Capture Switch"), [False])
        self.run_cli("mute")
        self.assertEqual(self.amixer.value("Mic Capture Switch"), [True])

    def test_pattern_fails_and_points_to_the_knob(self):
        code, _, err = self.run_cli("pattern", "omni")
        self.assertEqual(code, 1)
        self.assertIn("knob", err)

    def test_status_reads_each_control(self):
        code, out, err = self.run_cli("status")
        self.assertEqual(code, 0, err)
        fields = dict(line.split(":", 1) for line in out.splitlines() if ":" in line)
        fields = {key.strip(): value.strip() for key, value in fields.items()}
        self.assertTrue(fields["Sidetone"].startswith("OFF"), fields["Sidetone"])
        self.assertTrue(fields["Gain"].startswith("+14.0 dB"), fields["Gain"])
        self.assertTrue(fields["Headphones"].startswith("-19.0 dB"), fields["Headphones"])
        self.assertTrue(fields["Muted"].startswith("No"), fields["Muted"])

    def test_status_reads_the_mixer_once(self):
        code, _, err = self.run_cli("status")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.amixer.commands, [["contents"]])

    def test_amixer_errors_exit_with_status_1(self):
        self.amixer.fail_writes = "element write error: Input/output error"
        code, _, err = self.run_cli("gain", "3dB")
        self.assertEqual(code, 1)
        self.assertIn("Input/output error", err)


if __name__ == "__main__":
    unittest.main()
