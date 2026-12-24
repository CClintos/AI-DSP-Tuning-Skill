"""Tests for v1.51.0: the command list `next` prints runs as printed in Git Bash as well as
PowerShell, never averages different settings or sittings, and names what it did not use."""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import planner

F = np.geomspace(15.0, 22000.0, 700)


def _shape(name):
    low = name.lower()
    lp = -40.0 * np.log10(1.0 + (F / 80.0) ** 2)
    hp = -40.0 * np.log10(1.0 + (80.0 / F) ** 2)
    if "midbass" in low and "sub" in low or "sum" in low:
        return np.full_like(F, 75.0)
    if "sub" in low:
        return 75.0 + np.maximum(lp, -45.0)
    if "midbass" in low:
        return 75.0 + np.maximum(hp - 40.0 * np.log10(1.0 + (F / 3000.0) ** 2), -45.0)
    if "ambient" in low:
        return np.full_like(F, 25.0)
    return 72.0 + np.maximum(hp, -45.0)


def _write(folder, name, file_name=None, when="Dec 22, 2026, 10:15:00 PM", gain=0.0):
    path = Path(folder) / ((file_name or name) + ".txt")
    head = ("* Measurement data measured by REW V5.40\n* Format: RTA 1/48 octave, 140 averages\n"
            "* Dated: %s\n* Measurement: %s\n" % (when, name))
    path.write_text(head + "".join("%.3f %.3f\n" % row for row in zip(F, _shape(name) + gain)), encoding="utf-8")
    return path


def _commands(report, name=""):
    return [r["command"] for r in report["run"] if r["command"].startswith("pipeline.py " + name)]


class QuotingTests(unittest.TestCase):
    def test_paths_survive_a_posix_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "Subwoofer")
            _write(tmp, "System Sum")
            commands = _commands(planner.next_steps([tmp]))
            self.assertTrue(commands)
            for command in commands:
                if os.name == "nt":
                    self.assertNotIn("\\", command)
                paths = [w for w in shlex.split(command) if w.endswith(".txt")]
                for path in paths:
                    self.assertTrue(os.path.exists(path), path)
            self.assertTrue(any("Subwoofer.txt" in c for c in commands))

    def test_windows_quoting(self):
        with mock.patch.object(planner.os, "name", "nt"):
            self.assertEqual(planner._q("C:\\cars\\Sub.txt"), "C:/cars/Sub.txt")
            self.assertEqual(planner._q("C:\\cars\\System Sum.txt"), '"C:/cars/System Sum.txt"')
            self.assertEqual(planner._q("a;b.txt"), '"a;b.txt"')
            self.assertEqual(planner._q("a$b.txt"), "'a$b.txt'")


class RepeatTests(unittest.TestCase):
    def report(self, *captures):
        """captures: (REW name, file name, date) or a dict of _write arguments per folder."""
        with tempfile.TemporaryDirectory() as tmp:
            folders = []
            for folder, *args in captures:
                root = Path(tmp) / folder
                root.mkdir(exist_ok=True)
                if str(root) not in folders:
                    folders.append(str(root))
                _write(root, *args)
            return planner.next_steps(folders)

    def one_capture(self, report, wanted):
        for name in ("analyze", "propose"):
            command = _commands(report, name)[0]
            self.assertNotIn("--positions", command)
            self.assertIn(wanted, command.split("--measurement")[1].split("--target")[0])
        self.assertTrue(any("not averaged" in s for s in report["info"]), report["info"])

    def test_mono_and_stereo_exports_with_one_rew_name(self):
        self.one_capture(self.report(("a", "System Sum", "Correlated_System_Sum"),
                                     ("a", "System Sum", "Uncorrelated_System_Sum")), "/Uncorrelated" if
                         os.name == "nt" else "Uncorrelated")

    def test_two_tune_versions(self):
        self.one_capture(self.report(("a", "System Sum v3"), ("a", "System Sum v4")), "System Sum v")
        self.one_capture(self.report(("a", "System Sum", "Sum v3"), ("a", "System Sum", "Sum v4")), "Sum v")

    def test_the_latest_sitting_is_the_base(self):
        early, late = "Dec 21, 2026, 7:00:00 PM", "Dec 22, 2026, 7:00:00 PM"
        self.one_capture(self.report(("one", "System Sum", None, early), ("two", "System Sum", None, late)), "two")
        self.one_capture(self.report(("one", "System Sum", None, late), ("one", "System Sum 2", None, early)),
                         "System Sum.txt")

    def test_real_repeats_are_still_averaged(self):
        for second in ("System Sum 2", "System Sum run 2"):
            report = self.report(("a", "System Sum"), ("a", second))
            self.assertIn("--positions", _commands(report, "analyze")[0])
            self.assertFalse(any("not averaged" in s for s in report["info"]))
        report = self.report(("a", "System Sum 1"), ("a", "System Sum 2"), ("a", "System Sum 3"))
        self.assertEqual(_commands(report, "analyze")[0].count("System Sum"), 3)


class NothingDroppedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def report(self, *names, **kw):
        for name in names:
            _write(self.root, name, **kw)
        return planner.next_steps([self.root])

    def test_a_sub_and_midbass_set_gets_coherence_but_never_unlocks_boosts_alone(self):
        report = self.report("System Sum", "Sub", "Midbass Both", "Sub Midbass Both")
        coherence = _commands(report, "coherence")
        self.assertEqual(len(coherence), 1)
        for name in ("Sub.txt", "Midbass Both.txt", "Sub Midbass Both.txt"):
            self.assertIn(name, coherence[0])
        self.assertEqual(_commands(report, "lr-match"), [])
        self.assertNotIn("--cancel-check", " ".join(_commands(report)))
        report = self.report("Front L", "Front R", "Front Both")
        self.assertEqual(_commands(report, "propose")[0].count("--cancel-check"), 2)

    def test_mono_names_are_one_set_and_a_mixed_or_inverted_set_is_none(self):
        self.report("System Sum", "Subwoofer Mono", "Front Midbass Mono",
                    "Front Midbass + Subwoofer Mono Subwoofer Inverted")
        self.assertEqual(_commands(planner.next_steps([self.root]), "coherence"), [])
        _write(self.root, "Front Midbass + Subwoofer")
        self.assertEqual(_commands(planner.next_steps([self.root]), "coherence"), [])
        _write(self.root, "Front Midbass + Subwoofer Mono")
        command = _commands(planner.next_steps([self.root]), "coherence")
        self.assertEqual(len(command), 1)
        self.assertNotIn("Inverted", command[0].split("--floor")[0])

    def test_emma_volume_is_listed_for_a_louder_pass(self):
        command = _commands(self.report("System Sum", "System Sum Louder"), "emma-volume")
        self.assertEqual(len(command), 1)
        self.assertIn("System Sum.txt", command[0].split("--loud")[0])
        self.assertIn("System Sum Louder.txt", command[0].split("--loud")[1])

    def test_every_capture_no_command_reads_is_named(self):
        report = self.report("System Sum", "Subwoofer", "Rear L", "Rear R", "Front Stage", "Ambient")
        self.assertEqual({u["name"] for u in report["unused"]}, {"Rear L", "Rear R", "Front Stage"})
        self.assertTrue(all(u["why"] for u in report["unused"]))

    def test_a_note_or_a_target_curve_does_not_stop_or_steer_the_list(self):
        root = Path(self.root)
        (root / "notes.txt").write_text("sub level up two clicks\n", encoding="utf-8")
        (root / "Full Range Target.txt").write_text(
            "".join("%.3f 75.0\n" % f for f in F), encoding="utf-8")
        with self.assertRaises(ValueError):
            planner.next_steps([self.root])
        report = self.report("System Sum")
        self.assertIn("System Sum.txt", _commands(report, "analyze")[0])
        for name in ("notes.txt", "Full Range Target.txt"):
            self.assertFalse(any(name in c for c in _commands(report)))
            self.assertTrue(any(name in s and "skipped" in s for s in report["info"]))

    def test_plain_number_files_alone_are_still_read(self):
        for name in ("System Sum", "Sub"):
            (Path(self.root) / (name + ".txt")).write_text(
                "".join("%.3f %.3f\n" % row for row in zip(F, _shape(name))), encoding="utf-8")
        self.assertIn("System Sum.txt", _commands(planner.next_steps([self.root]), "analyze")[0])

    def test_a_mistyped_name_is_still_an_error(self):
        path = _write(self.root, "System Sum")
        with self.assertRaises(OSError):
            planner.next_steps([str(path), str(Path(self.root) / "Sbu.txt")])


if __name__ == "__main__":
    unittest.main()
