"""Alpine PEQ writes and existing all-pass bands. Synthetic data only."""
import copy
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import alpine_jssh as A  # noqa: E402

BANDS = [(125, 1.5, -4.0), (630, 3.0, -6.0)]


def preset(all_pass_band=None):
    obj = A._make_synthetic_preset(n_channels=1)
    if all_pass_band:
        A.set_band_frequency_hz(obj, 0, all_pass_band, 300)
        A.set_band_is_allpass(obj, 0, all_pass_band, True)
    return obj


def record(obj, band):
    off = A._band_offset(band)
    return list(A.channel_block(obj, 0)[off:off + 8])


class AlpineAllPass(unittest.TestCase):
    def test_write_over_all_pass_is_refused_and_changes_nothing(self):
        obj = preset(2)
        before = copy.deepcopy(obj)
        with self.assertRaisesRegex(ValueError, "band 2.*all-pass"):
            A.write_peq_bands(obj, 0, BANDS)
        self.assertEqual(before, obj)

    def test_replace_allpass_writes_a_real_peq_band(self):
        obj = preset(2)
        res = A.write_peq_bands(obj, 0, BANDS, replace_allpass=True)
        self.assertEqual(2, len(res["written"]))
        band = A.band_summary(obj, 0)[1]
        self.assertFalse(band["all_pass"])
        self.assertEqual((630, -6.0), (band["freq_hz"], band["gain_db"]))

    def test_all_pass_after_the_written_bands_is_left_alone(self):
        for replace in (False, True):
            obj = preset(9)
            A.set_band_gain_db(obj, 0, 9, -2.0)
            A.set_band_gain_db(obj, 0, 10, -2.0)
            before = record(obj, 9)
            res = A.write_peq_bands(obj, 0, BANDS, replace_allpass=replace)
            self.assertEqual(before, record(obj, 9))
            self.assertEqual([9], res["all_pass_bands_kept"])
            self.assertAlmostEqual(0.0, A.get_band_gain_db(obj, 0, 10))

    def test_unknown_filter_mode_is_never_overwritten_or_free(self):
        obj = preset()
        A.set_channel_byte(obj, 0, A._band_offset(2) + 7, 1)
        for replace in (False, True):
            before = copy.deepcopy(obj)
            with self.assertRaisesRegex(ValueError, "unknown filter mode"):
                A.write_peq_bands(obj, 0, BANDS, replace_allpass=replace)
            self.assertEqual(before, obj)
        self.assertEqual(A.N_PEQ_BANDS - 1, A.channels(obj)[0]["free_band_count"])

    def test_clearing_never_alters_a_later_band_with_an_unknown_mode(self):
        obj = preset()
        A.set_band_gain_db(obj, 0, 9, -5.0)
        A.set_channel_byte(obj, 0, A._band_offset(9) + 7, 1)
        before = copy.deepcopy(obj)
        with self.assertRaisesRegex(ValueError, "band 9.*unknown filter mode"):
            A.write_peq_bands(obj, 0, BANDS)
        self.assertEqual(before, obj)
        A.write_peq_bands(obj, 0, BANDS, clear_remaining=False)
        self.assertEqual(record(before, 9), record(obj, 9))

    def test_all_pass_band_is_not_free(self):
        ch = A.channels(preset(2))[0]
        self.assertEqual(1, ch["active_band_count"])
        self.assertEqual(A.N_PEQ_BANDS - 1, ch["free_band_count"])

    def test_channel_without_all_pass_writes_as_before(self):
        obj = preset()
        res = A.write_peq_bands(obj, 0, BANDS)
        self.assertEqual([], res["all_pass_bands_kept"])
        self.assertEqual(2, A.channels(obj)[0]["active_band_count"])


if __name__ == "__main__":
    unittest.main()
