"""Tests for v1.51.2: a left/right session counts only when its own captures were read, and older
captures are found by the names and dates they carry. Made-up curves only."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import afpx
import mdat
import pipeline
import planner
import session_checks as sc
import zero_loopback as zl

SOLOS = ("Front L Tweeter", "Front R Tweeter", "Front L Mid", "Front R Mid")


class DateTests(unittest.TestCase):
    def date(self, header, encoding="utf-8"):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.txt"
            p.write_text(f"* Source: x\n{header}\n* Freq(Hz) SPL(dB)\n20.0 70.0\n", encoding=encoding)
            return sc.capture_date(str(p))

    def test_dates_are_read_from_both_kinds_of_export(self):
        self.assertEqual(self.date("* Dated: Jul 5, 2026, 3:49:44 PM"), "2026-07-05")
        self.assertEqual(self.date("* Dated: Jul 5, 2026, 3:49:44 PM", "utf-16"), "2026-07-05")
        self.assertEqual(self.date("* Dated: 2026-07-05T15:49:44"), "2026-07-05")
        self.assertIsNone(self.date("* Dated: some other day"))
        self.assertIsNone(self.date("* Note: 2026-07-05T15:49:44"))

    def test_a_file_written_by_mdat_keeps_its_date(self):
        real = Path(__file__).parent / "fixtures" / "real" / "2026-07-04 front left tweeter.mdat"
        with tempfile.TemporaryDirectory() as d:
            out = str(Path(d) / "a.txt")
            mdat.write_text(mdat.load(str(real))[0], out)
            self.assertEqual(sc.capture_date(out), "2026-07-04")


class NameTests(unittest.TestCase):
    def folder(self, *names):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for n in names:
            (Path(tmp.name) / f"{n}.txt").write_text("", encoding="utf-8")
        return tmp.name

    def found(self, folder, role):
        p = zl._find_trace(folder, zl._SOLO_NAMES[role])
        return p and Path(p).stem

    def test_other_spellings_are_found_and_next_agrees(self):
        names = ("Front L High", "Front Right High", "Front Left Mid", "Front Right Mid")
        d = self.folder(*names)
        self.assertEqual(tuple(self.found(d, r) for r in ("fl_tw", "fr_tw", "fl_mid", "fr_mid")), names)
        self.assertTrue({f"{n}.txt" for n in names} <= planner._umik_reads(d, False))

    def test_a_louder_or_filtered_pass_is_not_a_tweeter(self):
        d = self.folder("Front L High Volume", "Front R High Pass")
        self.assertIsNone(self.found(d, "fl_tw"))
        self.assertIsNone(self.found(d, "fr_tw"))

    def test_the_midbass_still_comes_before_a_midrange(self):
        self.assertEqual(self.found(self.folder("Front Left Mid", "Front Left Midbass"), "fl_mid"), "Front Left Midbass")


class SessionTests(unittest.TestCase):
    """January says the opposite of February, so a cut that fits February must never be SUPPORTED."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.f = Path(tmp.name), zl.f_grid()
        self.ref, self.cut = self.tune("ref.afpx"), self.tune("cut.afpx", (4600.0, 3.0, -2.5))
        self.dip = -6.0 * np.exp(-0.5 * (np.log2(self.f / 4600.0) / 0.12) ** 2)
        self.feb = self.session("feb", "Feb 10, 2026", self.dip)
        self.jan = self.session("jan", "Jan 10, 2026", -self.dip)

    def tune(self, name, right_tweeter=None):
        body = ""
        for i, (hp, lp) in enumerate([(2000, None), (2000, None), (80, 2000), (80, 2000), (20, 80)]):
            fil = "".join(f'<Fil T="{t}" F="{hz or 1000}" Q="0.7" G="{-24 if hz else 0}" FilBy="0"/>'
                          for t, hz in ((16, hp), (15, lp)))
            if i == 1 and right_tweeter:
                fil += '<Fil T="17" F="{}" Q="{}" G="{}" FilBy="0"/>'.format(*right_tweeter)
            body += f'<OC ON="{i}" CINV="0">{fil}<Vol L="1.0"/><T PM="4" P="0" T="200"/></OC>'
        afpx._encode_unchecked(f"<ATF>{body}</ATF>", str(self.dir / name))
        return str(self.dir / name)

    def session(self, name, dated, left_minus_right):
        folder = self.dir / name
        folder.mkdir()
        p = [np.abs(zl._channel_complex_H(self.f, c, 0.0)) ** 2 * 1e7 for c in afpx.channels(afpx.decode(self.ref))]
        for i in (0, 2):
            p[i] = p[i] * 10.0 ** (left_minus_right / 10.0)
        caps = dict(zip(SOLOS, p), Subwoofer=p[4])
        caps.update({"System Sum": sum(p), "Front L Normal": p[0] + p[2], "Front R Normal": p[1] + p[3]})
        for cap, y in caps.items():
            (folder / f"{cap}.txt").write_text(f"* Dated: {dated}, 8:00:00 PM\n" + "".join(
                f"{a:.3f} {b:.3f}\n" for a, b in zip(self.f, 10.0 * np.log10(y + 1e2))), encoding="utf-8")
        return folder

    def pick(self, name, source, files):
        folder = self.dir / name
        folder.mkdir()
        for old, new in files.items():
            shutil.copy(source / f"{old}.txt", folder / f"{new}.txt")
        return folder

    def judge(self, january, now=None, *more):
        argv = ["umik-audit", "--afpx", self.ref, "--dir", str(now or self.feb), "--lr-session", str(january), self.ref,
                "--dsp-rate", "96000", "--candidate", self.cut, *more]
        s = json.loads(json.dumps(zl.command(pipeline.build_parser().parse_args(argv))))["sections"]
        lr = s["lr_consensus"]
        return s["candidates"]["cut.afpx"]["lr_edit"]["status"], lr["dates"], " ".join(lr.get("notes", []))

    BOTH = ["2026-01-10", "2026-02-10"]

    def test_the_whole_january_session_holds_the_cut(self):
        self.assertEqual(self.judge(self.jan), ("HOLD", self.BOTH, ""))

    def test_a_folder_with_too_few_captures_is_not_a_second_date(self):
        for i, names in enumerate((["Front L Mid"], ["Front L Mid", "Front R Mid"], ["Front L Normal"], SOLOS[:3])):
            with self.subTest(names=names):
                status, dates, notes = self.judge(self.pick(f"part{i}", self.jan, {n: n for n in names}))
                self.assertEqual((status, dates), ("NEEDS_ANOTHER_DATE", ["2026-02-10"]))
                self.assertIn(f"part{i}: not used, it has no usable", notes)

    def test_captures_with_other_names_count_as_themselves(self):
        d = self.pick("names", self.jan, dict(zip(SOLOS, ("Front L High", "Front R High", "Front Left Mid", "Front Right Mid"))))
        self.assertEqual(self.judge(d), ("HOLD", self.BOTH, ""))

    def test_two_halves_are_enough_and_may_borrow_the_driver_shares(self):
        d = self.pick("halves", self.jan, {n: n for n in ("Front L Normal", "Front R Normal")})
        self.assertEqual(self.judge(d), ("HOLD", self.BOTH, ""))

    def test_borrowed_solos_do_not_stand_in_for_this_session(self):
        # Today has no left/right capture at all. --solos gives the shares, not today's left and right.
        now = self.pick("today", self.feb, {"System Sum": "System Sum"})
        status, dates, notes = self.judge(self.jan, now, "--solos", str(self.feb), self.ref)
        self.assertEqual((status, dates), ("NEEDS_ANOTHER_DATE", ["2026-01-10"]))
        self.assertIn("this session: not used", notes)


if __name__ == "__main__":
    unittest.main()
