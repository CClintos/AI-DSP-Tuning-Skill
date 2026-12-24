"""v1.51.0: capture-plan names, saved as printed, go through `next` and its commands."""
from __future__ import annotations

from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import planner

F = np.geomspace(15.0, 22000.0, 900)
GOALS = ("tone", "lr", "bass", "xo", "stability", "repeat", "frames", "validate", "bass3", "binaural",
         "polarity-flip")


def _shape(name):
    low = name.lower()
    if "ambient" in low or "engine off" in low and "sum" not in low:
        return np.full_like(F, 22.0)
    def band(lo, hi):
        return 75.0 + np.maximum(-10 * np.log10(1 + (lo / F) ** 8) - 10 * np.log10(1 + (F / hi) ** 8), -48.0)
    parts = []
    if re.search(r"\bsub(woofer)?\b", low) and "sub off" not in low:
        parts.append(band(20, 80))
    if re.search(r"\b(midbass|mid)\b", low):
        parts.append(band(80, 2500))
    if "tweeter" in low or re.search(r"\btw\b", low):
        parts.append(band(2500, 30000))
    if "sum" in low or not parts:
        parts = [band(20 if "sum" in low else 80, 30000)]
    return 10 * np.log10(sum(10 ** (p / 10) for p in parts))


def write(folder, name, when="Dec 22, 2026, 10:15:00 PM", sweep=False):
    path = Path(folder) / (name.replace("/", "-") + ".txt")
    rng = np.random.default_rng(sum(map(ord, name)))
    mag = _shape(name) + 0.1 * rng.standard_normal(F.size)
    kind = "* Format: 256k Log Swept Sine, 1 sweep at -12.0 dBFS using a loopback timing reference\n* Smoothing: None\n" if sweep else "* Format: RTA 1/48 octave, 140 averages\n"
    head = "* Measurement data measured by REW V5.40\n%s* Dated: %s\n* Measurement: %s\n" % (kind, when, name)
    rows = zip(F, mag, (-360 * F * 0.004 + 180) % 360 - 180) if sweep else zip(F, mag)
    path.write_text(head + "".join(" ".join("%.4f" % v for v in r) + "\n" for r in rows), encoding="utf-8")
    return path


def fill(folder, goal):
    names = []
    for cap in planner.plan([goal])["captures"]:
        got = ["Left Midbass RAW", "Left Midbass XO", "Left Midbass EQ"] if "<" in cap["name"] else [cap["name"]]
        for name in got:
            write(folder, name, sweep=cap.get("kind") == "sweep")
            names.append(name)
    return names


def run(command, cwd):
    words = shlex.split(command)
    words[0] = str(SCRIPTS / words[0])
    return subprocess.run([sys.executable, "-B"] + words, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


class RouteTests(unittest.TestCase):
    def test_bass_set_has_no_empty_floor(self):
        with tempfile.TemporaryDirectory() as tmp:
            fill(tmp, "bass")
            command = next(r["command"] for r in planner.next_steps([tmp])["run"] if " coherence " in r["command"])
            self.assertNotIn("--floor", command)
            done = run(command, tmp)
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_level_note_paths_and_engine_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("System Sum", "Front L (sub off)", "Front R (sub off)", "System Sum engine off",
                         "Rear Left"):
                write(tmp, name)
            (Path(tmp) / "notes.txt").write_text("volume 20\n", encoding="utf-8")
            report = planner.next_steps([tmp])
            commands = [r["command"] for r in report["run"]]
            level = next(c for c in commands if " listening-level " in c)
            self.assertIn("--listening-db <", level)          # no dBC note in the header: --capture would fail
            together = next(c for c in commands if " coherence " in c).split("--together")[1]
            self.assertNotIn("engine off", together)
            self.assertTrue(report["unused"])
            if planner.os.name == "nt":
                self.assertNotIn("\\", " ".join([u["file"] for u in report["unused"]] + report["info"]))

    def test_every_planned_capture_is_used_or_explained(self):
        for goal in GOALS:
            with self.subTest(goal), tempfile.TemporaryDirectory() as tmp:
                names = fill(tmp, goal)
                if not names:
                    continue
                report = planner.next_steps([tmp])
                self.assertEqual(report["blocked"], [])
                text = " ".join([r["command"] for r in report["run"]] + [u["file"] for u in report["unused"]])
                for name in names:
                    self.assertIn(name + ".txt", text)
                for r in report["run"]:
                    floor = re.search(r"--(?:noise-)?floor (.*?)(?= --|$)", r["command"])
                    if floor:
                        self.assertNotRegex(floor.group(1), r"\+|Sub Midbass|Sum")


if __name__ == "__main__":
    unittest.main()
