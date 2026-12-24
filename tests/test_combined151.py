"""What a capture's name says is playing, and what `next` then does with it:
two drivers together are nobody's solo, "sub off" is not background noise."""

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix-rew-tuner" / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import capture_audit  # noqa: E402
import mmm  # noqa: E402
import planner  # noqa: E402
from test_capture_intelligence import GRID, _lr4_db, rew_text  # noqa: E402

role = capture_audit.role_from_name
SUB = 82 + _lr4_db(GRID, 80, "lp")
MIDBASS = 75 + _lr4_db(GRID, 80, "hp") + _lr4_db(GRID, 2600, "lp")
MID = 75 + _lr4_db(GRID, 80, "hp") + _lr4_db(GRID, 2600, "lp")
TWEETER = 72 + _lr4_db(GRID, 2600, "hp")


def together(*parts):
    return 10 * np.log10(sum(10 ** (p / 10) for p in parts))


class _Folder(unittest.TestCase):
    def folder(self, files, dba=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, spl in files.items():
            rew_text(Path(tmp.name) / (name + ".txt"), GRID, np.maximum(spl, 20.0), name, averages=140,
                     dba=(dba or {}).get(name, 62.0))
        return tmp.name

    def next(self, files, dba=None, **kw):
        self.report = planner.next_steps([self.folder(files, dba)], **kw)
        return [r["command"] for r in self.report["run"]]

    def one(self, cmds, tool):
        found = [c for c in cmds if c.startswith("pipeline.py %s " % tool)]
        self.assertTrue(found, cmds)
        return found[0]


def floors(cmd):
    """The file names after --noise-floor or --floor."""
    for opt in (" --noise-floor ", " --floor "):
        if opt in cmd:
            return cmd.split(opt, 1)[1].split(" --", 1)[0]
    return ""


class Combined(_Folder):
    def test_names(self):
        for name in ("Sub Midbass Both", "Front L Tweeter + Mid Normal", "FL Tw+Mid", "Front + Sub",
                     "Front Midbass and Subwoofer Mono", "Mid Both + Sub", "Tweeter & Mid L",
                     "Sub Midbass Both T1 3.12ms", "Lows + Highs L", "System Sum Sub Inverted"):
            self.assertTrue(role(name)["combined"], name)
        for name in ("Sub", "Sub Woofer", "Sub Bass", "Midbass Both", "Front L Mid Bass", "Mid Range L",
                     "Low Mid L", "Door Mid R", "High Mid R", "Midwoofer L", "Front Subwoofer", "Rear L Mid",
                     "Left + Right Tweeter", "Front L + R Mids", "Front L + Front R", "Front Left & Right Mids",
                     "System Sum", "System Sum +6dB", "ch2 midbass EQ", "ch2 midbass/mid", "Front Midbass Sub Off"):
            self.assertFalse(role(name)["combined"], name)
        self.assertTrue(role("Front L Tweeter + Mid Tweeter Inverted")["inverted"])
        self.assertFalse(role("Front L non-inverted")["inverted"])

    def test_the_plans_own_bass_names(self):
        cmds = self.next({"System Sum": together(SUB, MIDBASS, TWEETER), "Sub": SUB, "Midbass Both": MIDBASS,
                          "Sub Midbass Both": together(SUB, MIDBASS)})
        for tool in ("analyze", "propose", "finish"):
            got = floors(self.one(cmds, tool))
            self.assertNotIn("Sub Midbass Both", got)
            self.assertIn("Sub.txt", got)
            self.assertIn("Midbass Both.txt", got)

    def test_tweeter_and_mid_together(self):
        files = {"System Sum": together(SUB, MID, TWEETER)}
        for side in "LR":
            files.update({"Front %s Mid" % side: MID, "Front %s Tweeter" % side: TWEETER,
                          "Front %s Tweeter + Mid Normal" % side: together(MID, TWEETER),
                          "Front %s Tweeter + Mid Tweeter Inverted" % side: together(MID, TWEETER) - 1})
        cmds = self.next(files)
        for tool in ("analyze", "propose", "finish"):
            self.assertNotIn("Tweeter + Mid", self.one(cmds, tool))
        self.assertNotIn("Tweeter + Mid", " ".join(i for i in self.report["info"] if "acoustic-xo" in i))

    def test_without_solos_finish_still_gets_the_sides_and_no_false_floor(self):
        files = {"System Sum": together(SUB, MID, TWEETER)}
        for side in "LR":
            files["Front %s Tweeter + Mid Normal" % side] = together(MID, TWEETER)
            files["Front %s Tweeter + Mid Tweeter Inverted" % side] = together(MID, TWEETER) - 1
        cmd = self.one(self.next(files), "finish")
        self.assertIn("--left", cmd)
        self.assertNotIn("Inverted", cmd)
        self.assertNotIn("--floor", cmd)

    def test_a_combined_capture_given_as_a_floor_never_covers_its_own_music(self):
        d = self.folder({"Sub Midbass Both": together(SUB, MIDBASS)})
        path = str(Path(d) / "Sub Midbass Both.txt")
        lo, hi = capture_audit.load_capture(path)["passband"]
        self.assertLess(lo, 40)
        self.assertGreater(hi, 2000)
        floor = mmm._floor([path], GRID)
        self.assertFalse(np.any(np.isfinite(floor[(GRID > 40) & (GRID < 3000)])))


class NamesThatAreNotNoise(_Folder):
    def test_names(self):
        for name, driver, side in (
                ("Front L (sub off)", "full", "left"), ("Front Stage Sub Off", "full", "both"),
                ("Front R no sub", "full", "right"), ("System Sum engine off", "full", "both"),
                ("System Sum Pink Noise", "full", "both"), ("System Sum High Volume", "full", "both"),
                ("System Sum Low Volume", "full", "both"), ("Midbass L Sub Muted", "midbass", "left"),
                ("Tweeter L (sub + rear off)", "tweeter", "left"), ("Lows L", "midbass", "left")):
            r = role(name)
            self.assertEqual((driver, side, False), (r["driver"], r["side"], r["ambient"]), name)
        for name in ("Ambient", "Ambient moving", "Ambient engine off", "Engine off", "Generator off",
                     "System Off", "Noise floor", "Road Noise", "Idle Noise", "Background", "Silence", "Off"):
            self.assertTrue(role(name)["ambient"], name)
        self.assertEqual("XO", role("Midbass L EQ off")["stage"])

    def test_sub_off_halves_are_halves(self):
        side = together(MID, TWEETER)
        level = {"Front L Sub Off": 62.0, "Front R Sub Off": 62.0, "Front Stage Sub Off": 65.0}
        cmds = self.next({"System Sum": together(SUB, side), "Front L Sub Off": side, "Front R Sub Off": side,
                          "Front Stage Sub Off": side + 3}, level)
        self.assertNotIn("--ambient", " ".join(cmds))
        match = self.one(cmds, "lr-match")
        self.assertIn("Front L Sub Off", match)
        self.assertIn("Front R Sub Off", match)

    def test_volume_words_are_not_drivers(self):
        s = together(SUB, MID, TWEETER)
        cmds = self.next({"System Sum High Volume": s, "System Sum Low Volume": s - 10})
        self.assertNotIn("floor", self.one(cmds, "propose"))

    def test_a_system_capture_without_the_sub_is_not_the_tonal_reference(self):
        cmds = self.next({"System Sum Sub Off": together(MID, TWEETER)})
        self.assertFalse([c for c in cmds if " propose " in c])
        self.assertTrue(any("full-system" in m for m in self.report["missing"]))

    def test_a_loud_ambient_is_questioned_and_still_used(self):
        s = together(SUB, MID, TWEETER)
        files = {"System Sum": s, "Ambient": s - 5}
        cmds = self.next(files, {"System Sum": 65.0, "Ambient": 60.0})
        self.assertIn("--ambient", self.one(cmds, "propose"))
        self.assertTrue(any("only 5 dB below" in i for i in self.report["info"]))
        self.next(files, {"System Sum": 65.0, "Ambient": 40.0})
        self.assertFalse(any("read as background noise" in i for i in self.report["info"]))


class EarNames(_Folder):
    def sweeps(self, names):
        d = Path(self.folder({n: together(MID, TWEETER) for n in names}))
        for q in d.glob("*.txt"):              # a timed sweep, as REW's Format line says it
            lines = q.read_text(encoding="utf-8").splitlines()
            lines = ["* Format: 256k Log Swept Sine, 1 sweep at -12.0 dBFS using a loopback timing reference"
                     if x.startswith("* Format:") else x for x in lines]
            q.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.report = planner.next_steps([str(d)])
        return [r["command"].replace(str(d), "") for r in self.report["run"]]

    def tools(self, cmds):
        return {c.split()[1] for c in cmds}

    def test_names(self):
        for name, side, position in (
                ("Ear LL", "left", "left ear"), ("Ear LR", "left", "right ear"),
                ("Ear RL", "right", "left ear"), ("Ear RR", "right", "right ear"),
                ("Left Ear Front Right Mid", "right", "left ear"), ("Right Ear Subwoofer", None, "right ear"),
                ("System Sum Left Seat", "both", "left seat"), ("Front L Mid", "left", None),
                ("Sub P1", None, None), ("Rear L", "left", None)):
            r = role(name)
            self.assertEqual((side, position), (r["side"], r["position"]), name)

    def test_the_plans_own_ear_names_give_one_binaural_command(self):
        names = [c["name"] for c in planner.plan(["binaural"])["captures"]]
        cmds = self.sweeps(names)
        self.assertEqual(1, sum(" binaural " in c for c in cmds), cmds)
        cmd = self.one(cmds, "binaural")
        order = [cmd.index("Ear " + n) for n in ("LL", "LR", "RL", "RR")]
        self.assertEqual(sorted(order), order)
        self.assertFalse(self.tools(cmds) & {"coherence", "lr-match", "imaging"}, cmds)

    def test_a_missing_ear_sweep_is_named(self):
        cmds = self.sweeps(["Ear LL", "Ear LR", "Ear RL"])
        self.assertNotIn("binaural", self.tools(cmds))
        self.assertTrue(any("right speaker at the right ear" in b["why"] for b in self.report["blocked"]))

    def test_moving_mic_captures_at_the_ears_are_not_sides_either(self):
        cmds = self.next({"Ear %s" % n: MID for n in ("LL", "LR", "RL", "RR")})
        self.assertFalse(self.tools(cmds) & {"coherence", "lr-match", "imaging"}, cmds)

    def test_the_head_centre_pair_makes_the_image(self):
        cmds = self.sweeps(["Front L Mid", "Front R Mid", "Subwoofer", "Left Ear Subwoofer", "Right Ear Subwoofer"]
                           + ["%s Ear Front %s Mid" % (e, s) for e in ("Left", "Right") for s in ("Left", "Right")])
        images = [c for c in cmds if " imaging " in c]
        self.assertEqual(1, len(images), images)
        self.assertIn("Front L Mid", images[0])
        self.assertIn("Front R Mid", images[0])
        self.assertNotIn(" Ear ", images[0])
        self.assertEqual(1, sum(" binaural " in c for c in cmds))


if __name__ == "__main__":
    unittest.main()
