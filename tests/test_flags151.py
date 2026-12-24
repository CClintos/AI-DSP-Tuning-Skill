"""1.51: movement noise judged by what reaches the bass, and which noise each capture needs."""

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "tests"))

import capture_audit  # noqa: E402
import measure  # noqa: E402
import planner  # noqa: E402
import signals  # noqa: E402
import zero_loopback  # noqa: E402
from test_capture_intelligence import rew_text  # noqa: E402

GRID = measure.common_grid(10.0, 23000.0, 96)


def power(*levels):
    return 10 * np.log10(sum(10 ** (np.asarray(x) / 10) for x in levels))


class MovementNoise(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def capture(self, name, below, bass=None, mids=None, unw=82.0, volume=1.0):
        """Movement noise 24 dB under the below-22 Hz level at 25 Hz, falling 4 dB/oct."""
        parts = [below - 24.0 - 4.0 * np.log2(GRID / 25.0)]
        if bass is not None:
            parts.append(bass - 24.0 * np.log2(np.maximum(GRID / 80.0, 1.0)))
        if mids is not None:
            parts.append(mids - 24.0 * np.log2(np.maximum(200.0 / GRID, 1.0)))
        return rew_text(self.root / (name + ".txt"), GRID, power(*parts), name, unw=unw,
                        rms=float(power(unw, below)), averages=200, volume=volume)

    def audit(self, *paths):
        return {r["name"]: r for r in capture_audit.audit(list(paths))["captures"]}

    @staticmethod
    def flag(row):
        return next(f for f in row["flags"] if f["code"] in ("handling_noise", "infrasound"))

    def test_movement_is_not_called_infrasound(self):
        by = self.audit(self.capture("Subwoofer", 70.9, bass=55.0, unw=70.2),
                        self.capture("Both Mids", 74.1, mids=60.0))
        flag = self.flag(by["Subwoofer"])
        self.assertEqual("handling_noise", flag["code"])
        self.assertNotIn("subsonic", flag["text"])

    def test_a_sub_far_above_the_rest_of_the_set_is_infrasound(self):
        by = self.audit(self.capture("Subwoofer", 90.0, bass=80.0, unw=88.0),
                        self.capture("Both Mids", 74.1, mids=60.0))
        self.assertEqual("infrasound", self.flag(by["Subwoofer"])["code"])
        self.assertIn("subsonic high-pass", self.flag(by["Subwoofer"])["text"])
        self.assertEqual("no: infrasound", by["Subwoofer"]["usable_for"]["bass_decisions"])

    def test_a_still_ambient_does_not_prove_infrasound(self):
        by = self.audit(self.capture("Subwoofer", 74.0, bass=60.0, unw=73.0),
                        self.capture("Ambient", 45.0, unw=45.0))
        flag = self.flag(by["Subwoofer"])
        self.assertEqual("handling_noise", flag["code"])
        self.assertIn("cannot tell", flag["text"])
        self.assertEqual("no: handling_noise", by["Subwoofer"]["usable_for"]["bass_decisions"])

    def test_a_sub_with_nothing_to_compare_says_so(self):
        by = self.audit(self.capture("Subwoofer", 70.9, bass=55.0, unw=70.2))
        flag = self.flag(by["Subwoofer"])
        self.assertIn("cannot tell", flag["text"])
        self.assertIn("not checked", flag["text"])
        self.assertEqual("no: handling_noise", by["Subwoofer"]["usable_for"]["bass_decisions"])

    def test_loud_bass_over_the_movement_noise_is_usable(self):
        by = self.audit(self.capture("System Sum", 76.7, bass=63.0),
                        self.capture("Ambient moving", 75.0))
        self.assertEqual("info", self.flag(by["System Sum"])["level"])
        self.assertIs(True, by["System Sum"]["usable_for"]["bass_decisions"])

    def test_partly_buried_bass_names_the_frequency(self):
        by = self.audit(self.capture("System Sum", 78.0, bass=58.0),
                        self.capture("Ambient moving", 78.0))
        self.assertEqual("warn", self.flag(by["System Sum"])["level"])
        self.assertEqual("above 40 Hz (movement noise below)",
                         by["System Sum"]["usable_for"]["bass_decisions"])

    def test_buried_bass_stays_blocked(self):
        by = self.audit(self.capture("System Sum", 85.0, bass=50.0),
                        self.capture("Ambient moving", 80.0))
        self.assertEqual("problem", self.flag(by["System Sum"])["level"])
        self.assertEqual("no: handling_noise", by["System Sum"]["usable_for"]["bass_decisions"])

    def test_a_still_capture_or_no_reference_clears_nothing(self):
        system = self.capture("System Sum", 76.7, bass=63.0)
        for refs in ((), (self.capture("Ambient", 60.0),)):
            with self.subTest(refs=len(refs)):
                row = self.audit(system, *refs)["System Sum"]
                self.assertEqual("problem", self.flag(row)["level"])
                self.assertIn("not checked", self.flag(row)["text"])
                self.assertEqual("no: handling_noise", row["usable_for"]["bass_decisions"])

    def test_input_volume_makes_no_claim_about_the_size_of_an_offset(self):
        row = self.audit(self.capture("System Sum", 50.0, bass=63.0, volume=0.52))["System Sum"]
        text = next(f["text"] for f in row["flags"] if f["code"] == "input_volume")
        self.assertNotIn("dB low", text)
        self.assertTrue(row["usable_for"]["absolute_spl"].startswith("not checked"))


class WhichNoise(unittest.TestCase):
    def test_every_row_names_its_noise(self):
        for goals in (["all"], ["tone", "lr", "bass"], ["polarity-flip", "tone", "bass3"]):
            for row in planner.plan(goals)["captures"]:
                with self.subTest(goals=goals, name=row["name"]):
                    self.assertRegex(row["noise"], "^(mono|stereo uncorrelated|none):")

    def test_the_flip_set_has_the_names_umik_audit_reads(self):
        rows = planner.plan(["polarity-flip"])["captures"]
        with tempfile.TemporaryDirectory() as tmp:
            for row in rows:
                (Path(tmp) / (row["name"] + ".txt")).write_text("x", encoding="utf-8")
            self.assertEqual(["left tweeter/mid phase at the crossover",
                              "right tweeter/mid phase at the crossover",
                              "sub to midbass phase at the crossover", "tone on mono programme"],
                             zero_loopback.available_checks(tmp))
        noise = {r["name"]: r["noise"] for r in rows}
        self.assertTrue(noise["System Sum"].startswith("stereo uncorrelated"))
        self.assertTrue(noise["System Sum Mono"].startswith("mono"))

    def test_one_name_never_means_two_noises(self):
        rows = planner.plan(["tone", "stability", "lr", "bass", "polarity-flip"])["captures"]
        names = [r["name"] for r in rows]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual([planner.NOISE_STEREO], [r["noise"] for r in rows if r["name"] == "System Sum"])
        alone = next(r for r in planner.plan(["tone"])["captures"] if r["name"] == "System Sum")
        self.assertIn("System Sum Mono", alone["how"])

    def test_the_stereo_signal_is_level_matched_and_uncorrelated_in_every_band(self):
        x, spec = signals.make("pink-stereo-uncorrelated", seconds=2.0)
        mono, _ = signals.make("pink-periodic", seconds=2.0)
        fft, lead = spec["fft_length"], int(spec["lead_in_s"] * spec["sample_rate_hz"])
        one, ref = x[lead:lead + fft], mono[lead:lead + fft]
        np.testing.assert_allclose(np.sqrt(np.mean(one ** 2, axis=0)), np.sqrt(np.mean(ref ** 2, axis=0)),
                                   rtol=1e-6)
        L, R = np.fft.rfft(one, axis=0).T
        f = np.fft.rfftfreq(fft, 1 / 48000)
        for hz in 1000.0 * 2.0 ** (np.arange(-15, 13) / 3):
            sel = (f >= hz / 2 ** (1 / 6)) & (f < hz * 2 ** (1 / 6))
            gain = 10 * np.log10(np.sum(np.abs(L + R)[sel] ** 2)
                                 / np.sum(np.abs(L[sel]) ** 2 + np.abs(R[sel]) ** 2))
            with self.subTest(hz=round(hz)):
                self.assertLess(abs(gain), 1.3 if hz < 60 else 0.6)


if __name__ == "__main__":
    unittest.main()
