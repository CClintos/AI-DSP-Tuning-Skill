"""Release review of 1.51.0: every command `next` prints must run, and every reason it gives must be true.
Synthetic captures with REW's own header lines."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "helix-rew-tuner" / "scripts"
for folder in (SCRIPTS, HERE):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import decay
import finish
import frames
import planner
from test_capture_intelligence import RTA_FMT, _meas_fields, write_mdat

LOG = 10.0 * 2 ** (np.arange(1060) / 96.0)
LINEAR = np.arange(4, 7200) * 2.9296875
RTA = "65536-point 1/48 octave RTA using Hann window, no smoothing and 140 averages"
SWEEP = "256k Log Swept Sine, 1 sweep at -12.0 dBFS"


def response(f, name):
    """Sub, midbass and tweeter with a delay each; "Ear LR" is speaker L at the right ear."""
    low = name.lower()
    if re.search(r"ambient|engine|idle", low) and "sum" not in low:
        return np.full(len(f), 10 ** (25 / 20.0), complex)

    def pole(fc):
        return 1.0 / (1.0 + 1j * f / fc)
    h = np.zeros(len(f), complex)
    whole = not re.search(r"\bsub(woofer)?\b|mid|woofer|tweeter|\btw\b", low) or "sum" in low
    if "sum" in low or re.search(r"\bsub(woofer)?\b", low) and "sub off" not in low:
        h += pole(80.0) ** 4 * (-1 if "sub inverted" in low or "subwoofer inverted" in low else 1)
    if whole or "mid" in low or re.search(r"\bwoofer", low):
        h += (1 - pole(80.0)) ** 4 * pole(2500.0) ** 4
    if whole or "tweeter" in low:
        h += (1 - pole(2500.0)) ** 4 * (-1 if "tweeter inverted" in low else 1)
    ear = re.search(r"ear ([lr])([lr])", low)
    late = 0.0003 if ear and ear.group(1) != ear.group(2) else 0.0
    return 10 ** ((75 - 2e4 * late) / 20.0) * h * np.exp(-2j * np.pi * f * (0.003 + late))


def write(folder, name, sweep=False, timing="a loopback", smoothing="None", when="Dec 22, 2026, 10:15:00 PM",
          offset=0.0):
    f = LINEAR if sweep else LOG
    h = response(f, name)
    db = 20 * np.log10(np.abs(h) + 0.03) + offset + 0.1 * np.random.default_rng(sum(map(ord, name))).standard_normal(len(f))
    kind = SWEEP + (" using %s timing reference" % timing if timing else "") if sweep else RTA
    head = ["Measurement data measured by REW V5.40 beta 127", "Format: " + kind, "Dated: " + when,
            "Measurement: " + name, "Smoothing: " + smoothing, "Start Frequency: %g Hz" % f[0], "",
            "Freq(Hz) SPL(dB)" + (" Phase(degrees)" if sweep else "")]
    rows = zip(f, db, np.degrees(np.angle(h))) if sweep else zip(f, db)
    path = Path(folder) / (name + ".txt")
    path.write_text("".join("* %s\n" % x for x in head) + "".join(" ".join("%.4f" % v for v in r) + "\n" for r in rows),
                    encoding="utf-8")
    return str(path)


def impulse(rate=48000, seconds=1.0):
    t = np.arange(int(rate * seconds)) / rate
    return np.where(t >= 0.1, np.sin(2 * np.pi * 60 * (t - 0.1)) * np.exp(-(t - 0.1) * 25), 0.0), rate


def session(path, captures):
    """An .mdat: {name: is it a sweep}. A sweep holds its phase and its impulse."""
    rows = []
    for name, sweep in captures.items():
        h = response(LOG, name)
        row = _meas_fields(name, 20 * np.log10(np.abs(h) + 0.03), rta=not sweep,
                           fmt=SWEEP + " using a loopback timing reference" if sweep else RTA_FMT % 140)
        if sweep:
            x, rate = impulse()
            row[1].append(("[", "phaseValues", "[F", np.degrees(np.angle(h))))
            row[1].append(("L", "irData", "Lroomeqwizard/IRData;", ("roomeqwizard.IRData", [
                ("Z", "usedTimingRef", None, True), ("D", "measurementDelay", None, 0.003),
                ("L", "ir", "Lroomeqwizard/IR;", ("roomeqwizard.IR", [
                    ("D", "T", None, 1.0 / rate), ("D", "startTime", None, -0.1), ("[", "data", "[F", x)]))])))
        rows.append(row)
    return write_mdat(path, rows)


def words(command):
    out = shlex.split(command)
    return [sys.executable, "-B", str(SCRIPTS / out[0])] + out[1:]


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "Bob's car (v2)"
        self.dir.mkdir()

    def next(self, *paths, **kw):
        self.report = planner.next_steps([str(p) for p in paths or [self.dir]], **kw)
        return [r["command"] for r in self.report["run"]]

    def one(self, commands, tool):
        found = [c for c in commands if c.startswith("pipeline.py %s " % tool)]
        self.assertEqual(1, len(found), commands)
        return found[0]

    def run_it(self, command):
        done = subprocess.run(words(command), cwd=self.dir, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(0, done.returncode, "%s\n%s" % (command, done.stderr))
        return json.loads(done.stdout)

    def why(self, name):
        return next(u["why"] for u in self.report["unused"] if u["name"] == name)


class ImpulseTests(Folder):
    def test_sweep_text_never_goes_to_ir_and_finish_still_runs(self):
        for goal, part in (("bass3", "--sub"), ("validate", "--system")):
            with self.subTest(goal):
                for cap in planner.plan([goal])["captures"]:
                    write(self.dir, cap["name"], sweep=cap.get("kind") == "sweep")
                command = self.one(self.next(), "finish")
                self.assertNotIn("--ir", command)
                self.assertIn(part, command)
                self.assertEqual(1, sum("No --ir for finish" in i for i in self.report["info"]))
                self.run_it(command)
                for path in self.dir.glob("*.txt"):
                    path.unlink()

    def test_a_saved_session_and_an_impulse_wav_do_go_to_ir(self):
        saved = session(self.dir / "today.mdat", {"Sub sweep": True, "System Sum": False})
        command = self.one(self.next(saved), "finish")
        self.assertIn("today.mdat::Sub sweep", command.split("--ir")[1])
        self.assertTrue(self.run_it(command)["bass_decay"])

        write(self.dir, "Sub sweep", sweep=True)
        x, rate = impulse()
        frames.write_wav(str(self.dir / "Sub sweep IR.wav"), 0.9 * x[:, None], rate)
        noise = np.random.default_rng(1).normal(0, 0.05, (rate * 4, 1))
        frames.write_wav(str(self.dir / "System Sum pass.wav"), noise, rate)
        commands = self.next(*self.dir.glob("*.txt"), *self.dir.glob("*.wav"))
        self.assertIn("Sub sweep IR.wav", self.one(commands, "finish").split("--ir")[1])
        self.assertIn("System Sum pass.wav", self.one(commands, "frames"))
        self.assertTrue(self.run_it(self.one(commands, "finish"))["bass_decay"])

    def test_finish_refuses_a_frequency_response_as_an_impulse(self):
        for sweep in (True, False):
            with self.assertRaisesRegex(ValueError, "frequency-response export: it holds no impulse"):
                finish._load_ir(write(self.dir, "Sub", sweep=sweep))
        bare = self.dir / "bare.txt"
        bare.write_text("".join("%.4f %.3f\n" % (0.0458 * i, 70 + i % 3) for i in range(100, 4000)), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "frequency-response"):
            finish._load_ir(str(bare))

    def test_a_real_impulse_text_still_loads(self):
        x, rate = impulse()
        for scale in (1.0, 1000.0):                  # REW writes seconds or milliseconds
            path = self.dir / "ir.txt"
            path.write_text("* Impulse response\n* Smoothing: none\n" + "".join(
                "%.8f %.8f\n" % ((i / rate - 0.1) * scale, v) for i, v in enumerate(x)), encoding="utf-8")
            got, fs = finish._load_ir(str(path))
            self.assertAlmostEqual(fs, rate, delta=rate * 0.002)
            self.assertEqual(len(got), len(x))


class SweepSetTests(Folder):
    EARS = ("Ear LL", "Ear LR", "Ear RL", "Ear RR")

    def ears(self, **kw):
        for i, name in enumerate(self.EARS):
            write(self.dir, name, sweep=True, **{k: v[i] if isinstance(v, tuple) else v for k, v in kw.items()})
        return self.next()

    def test_binaural_runs_end_to_end_on_real_headers(self):
        for timing in ("a loopback", "an acoustic"):
            report = self.run_it(self.one(self.ears(timing=timing), "binaural"))
            self.assertLess(abs(report["median_ild_db"]), 0.5)       # the two speakers mirror each other

    def test_a_set_binaural_would_refuse_is_blocked_with_the_reason(self):
        for kw, reason in ((dict(smoothing="1/48 octave"), "smoothing"), (dict(timing=None), "no timing reference"),
                           (dict(timing=("a loopback", "a loopback", "an acoustic", "a loopback")), "one timing")):
            commands = self.ears(**kw)
            self.assertFalse([c for c in commands if " binaural " in c])
            self.assertTrue(any(reason in b["why"] for b in self.report["blocked"]), self.report["blocked"])
            self.assertIn("blocked", self.why("Ear LL"))

    def test_bass_optimize_needs_one_timing_reference(self):
        for name, timing in (("Sub P1", "a loopback"), ("Left Mid P1", "an acoustic"), ("Right Mid P1", "a loopback")):
            write(self.dir, name, sweep=True, timing=timing)
        self.assertFalse([c for c in self.next() if " bass-optimize " in c])
        self.assertIn("different timing references", self.report["blocked"][0]["why"])


class ReasonTests(Folder):
    def test_a_right_name_is_never_called_wrong(self):
        for cap in planner.plan(["polarity-flip"])["captures"]:
            write(self.dir, cap["name"])
        for name in ("Engine Idle", "Bob test 3"):
            write(self.dir, name)
        used = self.run_it(self.one(self.next(dsp_rate=96000), "umik-audit"))["captures"]["used"]
        self.assertIn("umik-audit in `run` reads it", self.why("Front L Tweeter + Mid Normal"))
        for u in self.report["unused"]:              # the claim must match what umik-audit then reads
            self.assertEqual("umik-audit in `run` reads it" in u["why"], u["name"] + ".txt" in used, u)
        self.assertIn("engine running", self.why("Engine Idle"))
        self.assertIn("does not say which driver", self.why("Bob test 3"))

    def test_half_a_pair_names_the_other_half(self):
        write(self.dir, "Front L Tweeter + Mid Normal")
        write(self.dir, "Front Midbass + Sub Mono Subwoofer Inverted")
        self.next()
        self.assertIn('"Front L Tweeter + Mid Tweeter Inverted"', self.why("Front L Tweeter + Mid Normal"))
        self.assertIn('"Front Midbass + Subwoofer Mono Normal"',
                      self.why("Front Midbass + Sub Mono Subwoofer Inverted"))


class SessionTests(Folder):
    CAR = ("Left Mid", "Right Mid", "Left Tweeter", "Right Tweeter", "System Sum")

    def images(self, *captures):
        for c in captures:
            name, kw = c if isinstance(c, tuple) else (c, {})
            write(self.dir, name, **kw)
        report = self.run_it(self.one(self.next(), "finish"))
        for path in self.dir.glob("*.txt"):
            path.unlink()
        return {b["instrument"]: b.get("centre", b.get("verdict")) for b in report.get("imaging", {}).get("bands", [])}

    def test_finish_never_adds_a_repeat_or_a_one_sided_driver_to_one_side(self):
        old = dict(when="Dec 20, 2026, 8:15:00 PM", offset=-8.0)
        for captures in (self.CAR, self.CAR + ("Left Mid 2",), self.CAR + ("Left Mid v3",),
                         self.CAR + (("Left Mid old", old),), tuple(c for c in self.CAR if c != "Right Tweeter"),
                         ("Left Woofer",) + self.CAR[1:]):
            with self.subTest(captures):
                images = self.images(*captures)
                self.assertTrue(images)
                self.assertLessEqual(set(images.values()), {"centred", "not_covered"})
        self.assertEqual({}, self.images(("Left Mid", old), "Right Mid", "System Sum"))     # two days, two volumes
        self.assertTrue(any("Left Mid" in i and "left out" in i for i in self.report["info"]))

    def test_repeats_with_different_smoothing_are_not_averaged(self):
        write(self.dir, "System Sum", smoothing="1/6 octave")
        write(self.dir, "System Sum 2")
        command = self.one(self.next(), "analyze")
        self.assertNotIn("--positions", command)
        self.assertIn("System Sum 2.txt", command)

    def test_the_whole_system_is_not_front_left_and_right_together(self):
        for name, smoothing in (("Front L", "None"), ("Front R", "None"), ("System Sum", "1/48 octave")):
            write(self.dir, name, smoothing=smoothing)
        self.next()
        why = self.report["blocked"][0]["why"]
        self.assertIn('capture "Front Both"', why)
        self.assertNotIn("no new capture is needed", why)

    def test_two_sets_in_one_folder_are_named_as_the_reason(self):
        for name in ("Front L", "Front R", "Front Both", "Front L v2", "Front R v2", "Front Both v2"):
            write(self.dir, name)
        self.next()
        self.assertIn("more than one left capture", self.why("Front L v2"))


@unittest.skipUnless(os.name == "nt", "Windows shells")
class ShellTests(Folder):
    """The words Python receives must be the same from Git Bash and from Windows PowerShell."""

    def shells(self, commands):
        dump = self.dir.parent / "argv.py"
        dump.write_text("import sys, json\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
        lines = "\n".join("python -B '%s' %s" % (str(dump).replace("\\", "/"), c.split(" ", 1)[1]) for c in commands)
        env = dict(os.environ, PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"])
        out = []
        for name, run in (("c.ps1", ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]), ("c.sh", None)):
            if run is None:
                git = shutil.which("git")
                bash = [str(p / "bin" / "bash.exe") for p in Path(git).resolve().parents] if git else []
                run = [next((b for b in bash if os.path.isfile(b)), "")]
                if not run[0]:
                    continue
            script = dump.parent / name
            script.write_text(lines + "\n", encoding="utf-8-sig" if name.endswith("1") else "utf-8", newline="\n")
            done = subprocess.run(run + [str(script)], capture_output=True, text=True, env=env)
            self.assertEqual("", done.stderr, done.stderr[:900])
            out.append([json.loads(x) for x in done.stdout.splitlines() if x.startswith("[")])
        return out

    def test_awkward_names_reach_python_whole(self):
        odd = self.dir.parent / "$$$ `Car`! & co; 50%"
        odd.mkdir()
        target = odd / "my target.txt"
        shutil.copy(SCRIPTS.parent / "assets" / "default_incar_target.txt", target)
        for name in ("System Sum", "Front L (sub off)", "Front R (sub off)", "Front Both (sub off)"):
            write(odd, name)
        saved = session(self.dir / "today's.mdat", {"System Sum": False, '12" Sub': False, "Front L, sub off": False})
        for commands, files in ((self.next(odd, target=str(target)), 5), (self.next(saved), 2)):
            commands = [c for c in commands if "<" not in c]
            want = [words(c)[3:] for c in commands]
            for got in self.shells(commands):
                self.assertEqual(want, got)
            paths = {w for row in want for w in row if ".txt" in w or ".mdat" in w}
            self.assertGreaterEqual(len(paths), files)
            for path in paths:
                self.assertTrue(os.path.isfile(path.split("::")[0]), path)


if __name__ == "__main__":
    unittest.main()
