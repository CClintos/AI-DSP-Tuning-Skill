"""What two people following next and capture-plan ran into. Synthetic data only."""
import contextlib
import io
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_rv_route151 import write

import capture_audit  # noqa: E402  (test_rv_route151 puts the scripts on the path)
import pipeline  # noqa: E402
import planner  # noqa: E402
import signals  # noqa: E402
import zero_loopback  # noqa: E402


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def commands(self):
        return [r["command"].replace("pipeline.py ", "", 1) for r in planner.next_steps([str(self.dir)])["run"]]


class NextSteps(Folder):
    def test_a_sub_solo_beside_the_full_system_gets_its_own_eq_command(self):
        write(self.dir, "System Sum")
        self.assertFalse([c for c in self.commands() if "--fit-band" in c])
        write(self.dir, "Subwoofer")
        own = [c for c in self.commands() if c.startswith("propose") and "--fit-band" in c]
        self.assertEqual(len(own), 1)
        args = pipeline.build_parser().parse_args(shlex.split(own[0].replace("<confirmed rate>", "96000")))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIn("proposal", pipeline.propose(args))
        self.assertEqual([args.fit_band, Path(args.measurement).stem], [[25.0, 80.0], "Subwoofer"])

    def test_a_mid_and_tweeter_sweep_pair_gets_junction_and_no_empty_finish(self):
        for name in ("FL Mid Sweep", "FL Tweeter Sweep", "FL Mid+Tweeter Sweep"):
            write(self.dir, name, sweep=True)
        found = self.commands()
        pair = [c for c in found if c.startswith("junction")]
        self.assertEqual(len(pair), 1, found)
        args = pipeline.build_parser().parse_args(shlex.split(pair[0].replace("<tweeter crossover Hz>", "2500")))
        self.assertEqual([Path(args.lower).stem, Path(args.upper).stem], ["FL Mid Sweep", "FL Tweeter Sweep"])
        self.assertTrue(pipeline.junction(args))
        self.assertFalse([c for c in found if c.startswith("finish")])

    def test_the_order_names_the_check_that_can_read_the_file(self):
        text = " ".join(planner.ORDER)
        self.assertIn("umik-audit gives from Normal/Inverted", text)
        self.assertIn("umik-audit --retune-from for several channels or any level trim", text)


class CapturePlan(unittest.TestCase):
    def test_the_flip_list_uses_names_umik_audit_reads_and_has_the_sub_it_needs_later(self):
        rows = {c["name"]: c for c in planner._flip_set()}
        for name in ("Subwoofer", "System Sum"):
            self.assertEqual(rows[name]["noise"], planner.NOISE_STEREO)
        normal, inverted = zero_loopback._sub_mids_pair_names(mono=True)
        self.assertIn("Front Midbass + Subwoofer Mono Normal.txt", normal)
        self.assertIn("Front Midbass + Subwoofer Mono Subwoofer Inverted.txt", inverted)
        self.assertTrue({n[:-4] for n in normal} & set(rows) and {n[:-4] for n in inverted} & set(rows))

    def test_the_noise_file_says_to_use_the_rta_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = pipeline.build_parser().parse_args(
                ["test-signal", "--kind", "pink-periodic", "--wav-out", str(Path(tmp) / "p.wav")])
            play = signals.make_cmd(args)["play"]
        self.assertIn("REW's RTA", play[1])
        self.assertTrue(play[2].startswith("optional"))


class Messages(Folder):
    def test_a_folder_given_to_capture_audit_is_named_as_one(self):
        with self.assertRaisesRegex(ValueError, "is a folder: .*next --captures"):
            capture_audit.expand([str(self.dir)])

    def test_a_tune_written_from_a_known_one_points_at_its_session(self):
        old, new = self.dir / "car.afpx", self.dir / "car-step1.afpx"
        old.write_bytes(b"x"), new.write_bytes(b"y")
        self.assertIn("run intake, then session save", pipeline.session_check(new)["guidance"])
        Path(pipeline.session_path(old)).write_text("{}", encoding="utf-8")
        self.assertIn("there is one for car.afpx", pipeline.session_check(new)["guidance"])


if __name__ == "__main__":
    unittest.main()
