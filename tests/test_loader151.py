"""Tests for v1.51.0 umik-audit loading: 6 and 18 dB/oct crossovers, every REW text export
style, the capture names in the documentation, and which noise System Sum was played with."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import afpx
import tunelib
import zero_loopback as zl

F = zl.f_grid()


def _db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def _rows(vals):
    return [(f"{a:.4f}", f"{b:.3f}") for a, b in zip(F, vals)]


def _write(path, vals):
    Path(path).write_text("* Dated: Dec 22, 2026, 10:15:00 PM\n"
                          + "".join(f"{a} {b}\n" for a, b in _rows(vals)), encoding="utf-8")


def _channel(hp, lp, slopes=(24, 24), idx=("31", "30")):
    fils = ""
    if hp:
        fils += f'<Fil T="16" F="{hp:.2f}" Q="0.7" G="-{slopes[0]}" dF="{hp:.0f}" FN="1" I="0" FilBy="0"/>'
    if lp:
        fils += f'<Fil T="15" F="{lp:.2f}" Q="0.7" G="-{slopes[1]}" dF="{lp:.0f}" FN="2" I="0" FilBy="0"/>'
    fils += '<Fil T="1" F="800.00" Q="1" G="0" dF="800" FN="3" I="0" FilBy="0"/>'
    return (f'<OC ON="1" CINV="0" HPi="{idx[0]}" LPi="{idx[1]}">{fils}<Vol T="15" L="1.0" i="0"/>'
            '<T PM="1" P="0" T="0"/></OC>')


def _tune(path, tw=(24, 24), mid=(24, 24), sub=(24, 24), idx=("31", "30")):
    blocks = [_channel(2500.0, None, tw, idx)] * 2 + [_channel(80.0, 2500.0, mid, idx)] * 2
    blocks.append(_channel(None, 80.0, sub, idx))
    afpx._encode_unchecked("<ATF>" + "".join(blocks) + "</ATF>", str(path))
    return str(path)


def _car():
    """Captures of a two-way front and sub on LR24 at 80 Hz and 2.5 kHz."""
    def p(kind, hz):
        return np.abs(tunelib.crossover_H(F, kind, "LR", 24, hz)) ** 2 * 1e7
    tw, mid, sub = p("hp", 2500.0), p("hp", 80.0) * p("lp", 2500.0) / 1e7, 2.0 * p("lp", 80.0)
    out = {"Ambient": np.full_like(F, 10.0), "Subwoofer": _db(sub + 10), "Front Stage": _db(2 * (tw + mid) + 10),
           "System Sum": _db(2 * (tw + mid) + sub + 10)}
    x = 1.8 * np.sqrt(tw * mid)
    for s in "LR":
        out[f"Front {s} Tweeter"], out[f"Front {s} Mid"] = _db(tw + 10), _db(mid + 10)
        out[f"Front {s} Tweeter + Mid Normal"] = _db(tw + mid + x + 10)
        out[f"Front {s} Tweeter + Mid Tweeter Inverted"] = _db(tw + mid - x + 10)
    return out


class FolderCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def folder(self, captures, name="caps"):
        d = self.root / name
        d.mkdir()
        for k, v in captures.items():
            _write(d / f"{k}.txt", v)
        return str(d)


class CrossoverSlopeTests(FolderCase):
    def test_6_and_18_db_slopes_give_a_full_report(self):
        d = self.folder(_car())
        plain = zl.command(SimpleNamespace(dir=d, afpx=_tune(self.root / "a.afpx"), fc_hz=2500.0))
        self.assertNotIn("crossover_model", plain)
        for kw in ({"tw": (18, 24)}, {"mid": (6, 24)}, {"sub": (24, 18)}):
            with self.subTest(**kw):
                rep = zl.command(SimpleNamespace(dir=d, afpx=_tune(self.root / "b.afpx", **kw), fc_hz=2500.0))
                self.assertEqual(set(rep["sections"]), set(plain["sections"]))
                self.assertIn("Butterworth", rep["crossover_model"]["sections"][0])

    def test_an_unconfirmed_filter_type_is_named(self):
        rep = zl.command(SimpleNamespace(afpx=_tune(self.root / "a.afpx", idx=("12", "30"))))
        self.assertEqual(rep["crossover_model"]["status"], "ASSUMED")
        self.assertTrue(all("high-pass" in s for s in rep["crossover_model"]["sections"]))


class ExportStyleTests(FolderCase):
    def test_every_rew_export_style_reads_the_same(self):
        y = _car()["System Sum"]
        head = "* Measurement data\n* Freq(Hz) SPL(dB)\n"
        comma = [(a.replace(".", ","), b.replace(".", ",")) for a, b in _rows(y)]
        styles = {"tab": "\t".join, "semicolon": ";".join, "quoted": lambda r: '"%s","%s"' % r}
        for enc in ("utf-8", "utf-8-sig", "utf-16"):
            for name, join in styles.items():
                for rows in ((_rows(y),) if name == "quoted" else (_rows(y), comma)):
                    with self.subTest(enc=enc, style=name, comma=rows is comma):
                        p = self.root / "x.txt"
                        p.write_text(head + "".join(join(r) + "\n" for r in rows), encoding=enc)
                        f, v = zl._load_rew_txt(str(p))
                        self.assertEqual(len(f), len(F))
                        np.testing.assert_allclose(v, y, atol=0.001)

    def test_numbers_split_in_the_wrong_place_are_refused_by_file_name(self):
        y = _car()["System Sum"]
        thousands = "".join(f"{a:,.3f} {b:.3f}\n" for a, b in zip(F, y))
        commas = "".join(f"{a:.3f},{b:.3f}\n".replace(".", ",") for a, b in zip(F, y + 260.0))
        for text in (thousands, commas):
            p = self.root / "Rear L.txt"
            p.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Rear L.txt"):
                zl._load_rew_txt(str(p))

    def test_a_highest_first_file_still_reads(self):
        p = self.root / "x.txt"
        p.write_text("".join(f"{a} {b}\n" for a, b in reversed(_rows(F * 0 + 70.0))), encoding="utf-8")
        self.assertLess(zl._load_rew_txt(str(p))[0][0], 21.0)


class CaptureNameTests(FolderCase):
    """The names core_workflow.md tells the user to save after a sub phase step."""

    def pair(self, deg=40.0):
        sub = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, 80.0)) ** 2 * 1e8
        mid = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, 80.0)) ** 2 * 1e8
        x = 2.0 * np.sqrt(sub * mid) * np.cos(np.deg2rad(deg))
        return _db(sub), _db(mid), _db(sub + mid + x), _db(sub + mid - x)

    def test_the_documented_names_run_the_sub_checks(self):
        sub, mid, norm, inv = self.pair()
        before = self.folder({"Front Midbass + Sub Mono": self.pair(100.0)[2],
                              "Subwoofer Inverted": self.pair(100.0)[3]}, "before")
        after = self.folder({"Front Midbass + Sub Mono": norm, "Subwoofer Inverted": inv,
                             "System Sum Mono": norm}, "after")
        rep = zl.command(SimpleNamespace(dir=after, phase_before=before))
        self.assertEqual(rep["captures"]["not_used"], [])
        self.assertEqual(rep["sections"]["sub_phase_check"]["mode"], "correlated_mono")
        self.assertEqual(rep["sections"]["sub_phase_step_verify"]["status"], "PASS_SIGN_CONFIRMED")
        self.assertIn("sub to midbass phase at the crossover", zl.available_checks(after))
        full = self.folder({"Front Mids Mono": mid, "Subwoofer Mono": sub,
                            "Front Mids + Sub Mono Normal": norm, "Sub Inverted": inv}, "full")
        rep = zl.command(SimpleNamespace(dir=full))
        self.assertEqual(rep["captures"]["not_used"], [])
        self.assertEqual(rep["sections"]["polarity_flip_phase"]["Sub_Mids"]["status"], "OK")

    def test_an_inverted_sub_played_alone_is_not_paired(self):
        sub, _mid, norm, _inv = self.pair()
        rep = zl.command(SimpleNamespace(dir=self.folder(
            {"Front Midbass + Sub Mono": norm, "Subwoofer Inverted": sub})))
        self.assertNotIn("sub_phase_check", rep["sections"])
        self.assertEqual(rep["captures"]["not_used"], ["Subwoofer Inverted.txt"])
        self.assertTrue(any("played alone" in w for w in rep["captures"]["warnings"]))

    def test_the_short_name_is_never_paired_with_stereo_noise(self):
        _sub, _mid, norm, inv = self.pair()
        for i, extra in enumerate(({}, {"Front Midbass + Sub Mono": norm})):
            rep = zl.command(SimpleNamespace(dir=self.folder(
                {"Front Midbass + Subwoofer Normal": norm, "Subwoofer Inverted": inv, **extra}, f"s{i}")))
            self.assertNotIn("sub_phase_check", rep["sections"])
            self.assertTrue(any("Subwoofer Inverted.txt" in w and "sub to midbass phase check did not run" in w
                                for w in rep["captures"]["warnings"]))

    def test_an_unused_inverted_capture_names_the_lost_check(self):
        car = _car()
        rep = zl.command(SimpleNamespace(dir=self.folder({
            "Front L Tweeter + Mid Normal": car["Front L Tweeter + Mid Normal"],
            "Left Tweeter Inverted": car["Front L Tweeter + Mid Tweeter Inverted"],
            "Rear Inverted": car["Subwoofer"]})))
        warn = rep["captures"]["warnings"]
        self.assertTrue(any("Left Tweeter Inverted.txt" in w and "left tweeter/mid phase check did not run" in w
                            and "Front L Tweeter + Mid Tweeter Inverted.txt" in w for w in warn))
        self.assertTrue(any(w.startswith("Rear Inverted.txt: not used.") for w in warn))


class SumNoiseTests(FolderCase):
    STEREO = 70.0 + 0.0 * F
    # The same noise both sides: more bass, and left/right combing in the midrange
    MONO = STEREO + 3.0 * (F < 120.0) + 3.0 * np.sin(8.0 * np.log2(F / 300.0)) * (F > 250.0)

    def tone(self, captures, name, **kw):
        rep = zl.command(SimpleNamespace(dir=self.folder(captures, name), **kw))
        return rep["sections"]["tone_scores"], rep["captures"].get("warnings", [])

    def test_a_mono_sum_is_never_scored_as_stereo_noise_without_a_warning(self):
        tone, warn = self.tone({"System Sum": self.MONO}, "a")
        self.assertIn("--sum-noise", tone["warning"])
        self.assertIn(tone["warning"], warn)
        tone, _ = self.tone({"System Sum": self.MONO, "System Sum Mono": self.MONO + 2.0}, "b")
        self.assertIn("same noise", tone["warning"])
        tone, warn = self.tone({"System Sum": self.MONO}, "c", sum_noise="mono")
        self.assertEqual(tone["status"], "NOT_SCORED")
        self.assertNotIn("current", tone)
        self.assertIn(tone["warning"], warn)

    def test_a_known_stereo_sum_gets_no_warning(self):
        for name, caps, kw in (("a", {"System Sum": self.STEREO}, {"sum_noise": "uncorrelated"}),
                               ("b", {"System Sum": self.STEREO, "System Sum Mono": self.MONO}, {})):
            tone, _ = self.tone(caps, name, **kw)
            self.assertNotIn("warning", tone)
            self.assertIsNotNone(tone["current"]["uncorrelated_noise"])


if __name__ == "__main__":
    unittest.main()
