"""What a person asking for a lower tweeter crossover ran into. Synthetic tunes only."""
import contextlib
import io
import sys
import unittest
from unittest import mock

from tests.test_rv_write151 import HP, LP, ReviewCase, channel

import afpx  # noqa: E402  (test_rv_write151 puts the scripts on the path)
import zero_loopback  # noqa: E402


def lower(channel_index, slot, hz, **extra):
    return dict({"kind": "crossover_freq", "channel": channel_index, "slot": slot, "F": hz}, **extra)


class LowerTweeterCrossover(ReviewCase):
    def test_apply_and_umik_audit_agree_on_a_tweeter_close_to_resonance(self):
        for fs_hz, comfortable in ((1300.0, False), (1000.0, False), (800.0, True)):
            man = self.apply(self.tune(channel(hp=2500), channel(hp=2500)),
                             [lower(c, HP, 1500.0, driver_fs_hz=fs_hz) for c in (0, 1)])
            text = " ".join(man["warnings"])
            self.assertEqual("ch0, ch1: 1500 Hz is above the hard limit" not in text, comfortable, text)
            self.assertEqual("low-volume trial" not in text, comfortable)
            f = zero_loopback.f_grid()
            audit = zero_loopback.acoustic_xo_synthesize(
                f, 80.0 + 0.0 * f, 30.0 + 0.0 * f, 1.0 + 0.0j * f, fc_hz=1500.0, tweeter_fs_hz=fs_hz)
            self.assertEqual(audit["tweeter_hpf_safe"], comfortable)

    def test_raising_a_corner_or_a_midbass_high_pass_gets_no_tweeter_line(self):
        for chan, hz, fs_hz in ((channel(hp=2000), 2200.0, 1500.0), (channel(80, 2500), 70.0, 55.0)):
            man = self.apply(self.tune(chan), [lower(0, HP, hz, driver_fs_hz=fs_hz)])
            self.assertNotIn("low-volume trial", " ".join(man["warnings"]))

    def test_a_matched_move_is_not_told_to_move_the_matching_corner(self):
        tune = self.tune(channel(hp=2500), channel(80, 2500))
        alone = self.apply(tune, [lower(0, HP, 2000.0, driver_fs_hz=900.0)])["warnings"]
        self.assertIn("Move the matching corner", alone[-1])
        both = self.apply(tune, [lower(0, HP, 2000.0, driver_fs_hz=900.0), lower(1, LP, 2000.0)])["warnings"]
        self.assertEqual(len(both), 2)
        for line in both:
            self.assertNotIn("matching corner", line)
            self.assertIn("Re-measure the crossover", line)


class ReadingATune(ReviewCase):
    def test_inspect_shows_slope_slot_and_real_delays(self):
        def inspect(path):
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["afpx.py", "inspect", path]), contextlib.redirect_stdout(out):
                afpx.main()
            return out.getvalue()
        text = inspect(self.tune(channel(hp=2500, slope=12), channel(80, 2500)))
        self.assertIn("high-pass 12 dB/oct (slot %d)" % HP, text)
        self.assertIn("low-pass 24 dB/oct (slot %d) | high-pass 24 dB/oct (slot %d)" % (LP, HP), text)
        self.assertIn("none, every channel is at 0", text)


if __name__ == "__main__":
    unittest.main()
