#!/usr/bin/env python3
"""Tests for cursor zoom state, animated toggle, and no-UI adjustment mode."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1] / "hypr/.config/hypr/scripts/zoom_toggle.sh"
)

FAKE_HYPRCTL = r"""#!/usr/bin/env python3
import json
import os
import re
import sys
from pathlib import Path

live = Path(os.environ["FAKE_HYPR_LIVE"])
log = Path(os.environ["FAKE_HYPR_LOG"])
args = sys.argv[1:]
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")

if args[:2] == ["-j", "getoption"]:
    value = float(live.read_text(encoding="utf-8").strip())
    print(json.dumps({"option": "cursor:zoom_factor", "float": value}))
    sys.exit(0)

if args and args[0] == "eval":
    code = args[1] if len(args) > 1 else ""
    current = float(live.read_text(encoding="utf-8").strip())
    toggle = re.search(
        r"target = \(current > 1\.0 \+ 1e-6\) and 1\.0 or ([0-9.]+)", code
    )
    if toggle:
        target = 1.0 if current > 1.0 + 1e-6 else float(toggle.group(1))
        live.write_text(f"{target:.6f}\n", encoding="utf-8")
    else:
        literal = re.search(r"local target = ([0-9.]+)", code)
        if literal:
            live.write_text(f"{float(literal.group(1)):.6f}\n", encoding="utf-8")
        else:
            immediate = re.search(r"zoom_factor = ([0-9.]+)", code)
            if immediate:
                live.write_text(f"{float(immediate.group(1)):.6f}\n", encoding="utf-8")
sys.exit(0)
"""


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


class ZoomToggleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_home = self.root / "state"
        self.runtime = self.root / "run"
        self.live = self.root / "live"
        self.log = self.root / "hyprctl.log"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.live.write_text("1.0\n", encoding="utf-8")
        self.log.write_text("", encoding="utf-8")
        fake = self.bin / "hyprctl"
        fake.write_text(FAKE_HYPRCTL, encoding="utf-8")
        fake.chmod(0o755)
        self.env = os.environ.copy()
        self.env.update(
            {
                "XDG_STATE_HOME": str(self.state_home),
                "XDG_RUNTIME_DIR": str(self.runtime),
                "FAKE_HYPR_LIVE": str(self.live),
                "FAKE_HYPR_LOG": str(self.log),
                "PATH": f"{self.bin}:{os.environ.get('PATH', '')}",
            }
        )
        self.state_file = self.state_home / "hypr" / "zoom-factor"
        self.session_file = self.runtime / "hypr-zoom-adjust" / "session"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )

    def live_value(self) -> float:
        return float(self.live.read_text(encoding="utf-8").strip())

    def set_live(self, value: float) -> None:
        self.live.write_text(f"{value}\n", encoding="utf-8")

    def eval_calls(self) -> list[str]:
        calls = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            args = json.loads(line)
            if args and args[0] == "eval":
                calls.append(args[1])
        return calls

    def test_get_default_saved_clamp_and_corrupt_fallbacks(self) -> None:
        self.assertEqual(self.run_script("--get").stdout, "2.0\n")

        write_private(self.state_file, "3.26\n")
        self.assertEqual(self.run_script("--get").stdout, "3.26\n")

        for saved, expected in [
            ("7.50\n", "5.00\n"),
            ("1.05\n", "1.05\n"),
            ("1.00\n", "1.00\n"),
            ("0.95\n", "2.0\n"),
            ("garbage\n", "2.0\n"),
            ("\n", "2.0\n"),
            ("3.20" + "0" * 100 + "\n", "2.0\n"),
        ]:
            write_private(self.state_file, saved)
            self.assertEqual(self.run_script("--get").stdout, expected)

    def test_symlinked_state_paths_are_rejected(self) -> None:
        real_dir = self.root / "real-state"
        write_private(real_dir / "zoom-factor", "4.50\n")
        self.state_home.mkdir()
        (self.state_home / "hypr").symlink_to(real_dir)
        self.assertEqual(self.run_script("--get").stdout, "2.0\n")

        # A symlinked saved file is ignored even in a valid directory.
        (self.state_home / "hypr").unlink()
        (self.state_home / "hypr").mkdir(mode=0o700)
        (self.state_home / "hypr" / "zoom-factor").symlink_to(real_dir / "zoom-factor")
        self.assertEqual(self.run_script("--get").stdout, "2.0\n")

    def test_adjust_start_steps_and_commit(self) -> None:
        write_private(self.state_file, "2.00\n")
        result = self.run_script("--adjust-start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.live_value(), 1.0)
        self.assertEqual(self.session_file.read_text(), "1.0000 1.00\n")
        self.assertEqual(stat.S_IMODE(self.session_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.session_file.parent.stat().st_mode), 0o700)

        self.assertEqual(self.run_script("--adjust-step", "1").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.25)
        self.assertEqual(self.session_file.read_text(), "1.0000 1.25\n")

        self.assertEqual(self.run_script("--adjust-step", "1").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.5)
        self.assertEqual(self.run_script("--adjust-step", "-1").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.25)

        result = self.run_script("--adjust-commit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.session_file.exists())
        self.assertEqual(self.state_file.read_text(), "1.25\n")
        self.assertAlmostEqual(self.live_value(), 1.25)
        self.assertEqual(self.run_script("--get").stdout, "1.25\n")
        self.assertEqual(stat.S_IMODE(self.state_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state_file.parent.stat().st_mode), 0o700)

    def test_adjust_start_while_zoomed_and_cancel_restores(self) -> None:
        write_private(self.state_file, "2.50\n")
        self.set_live(3.25)

        self.assertEqual(self.run_script("--adjust-start").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 3.25)
        self.assertEqual(self.session_file.read_text(), "3.2500 3.25\n")

        self.assertEqual(self.run_script("--adjust-step", "1").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 3.5)

        result = self.run_script("--adjust-cancel")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.session_file.exists())
        self.assertAlmostEqual(self.live_value(), 3.25)
        self.assertEqual(self.state_file.read_text(), "2.50\n")
        self.assertIn("target = 3.2500", self.eval_calls()[-1])

    def test_cancel_from_unzoomed_restores_one(self) -> None:
        write_private(self.state_file, "4.00\n")
        self.assertEqual(self.run_script("--adjust-start").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.0)
        self.assertEqual(self.session_file.read_text(), "1.0000 1.00\n")
        self.assertEqual(self.run_script("--adjust-step", "1").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.25)
        self.assertEqual(self.run_script("--adjust-cancel").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.0)
        self.assertFalse(self.session_file.exists())
        self.assertEqual(self.state_file.read_text(), "4.00\n")
        self.assertIn("target = 1.0000", self.eval_calls()[-1])

    def test_commit_at_one_x_saves_one(self) -> None:
        write_private(self.state_file, "2.00\n")
        self.assertEqual(self.run_script("--adjust-start").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.0)
        self.assertEqual(self.run_script("--adjust-commit").returncode, 0)
        self.assertEqual(self.state_file.read_text(), "1.00\n")
        self.assertAlmostEqual(self.live_value(), 1.0)
        self.assertEqual(self.run_script("--get").stdout, "1.00\n")

    def test_adjust_step_bounds(self) -> None:
        self.assertEqual(self.run_script("--adjust-start").returncode, 0)
        write_private(self.session_file, "1.0000 1.10\n")
        self.assertEqual(self.run_script("--adjust-step", "-1").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.0)
        self.assertEqual(self.run_script("--adjust-step", "-1").returncode, 0)
        self.assertEqual(self.session_file.read_text(), "1.0000 1.00\n")

        write_private(self.session_file, "1.0000 4.75\n")
        self.assertEqual(self.run_script("--adjust-step", "1").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 5.0)
        self.assertEqual(self.run_script("--adjust-step", "1").returncode, 0)
        self.assertEqual(self.session_file.read_text(), "1.0000 5.00\n")

    def test_step_without_session_and_invalid_direction(self) -> None:
        self.set_live(1.0)
        result = self.run_script("--adjust-step", "1")
        self.assertEqual(result.returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.0)
        self.assertFalse(self.session_file.exists())

        result = self.run_script("--adjust-step", "2")
        self.assertEqual(result.returncode, 2)
        self.assertIn("needs 1 or -1", result.stderr)

    def test_toggle_uses_saved_max_and_animates(self) -> None:
        write_private(self.state_file, "3.20\n")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertAlmostEqual(self.live_value(), 3.2)
        eval_code = self.eval_calls()[-1]
        self.assertIn("current > 1.0 + 1e-6", eval_code)
        self.assertIn("or 3.20", eval_code)
        self.assertIn("hl.timer", eval_code)
        self.assertIn("local steps = 15", eval_code)

        self.assertEqual(self.run_script().returncode, 0)
        self.assertAlmostEqual(self.live_value(), 1.0)

        self.assertEqual(self.run_script("4.5").returncode, 0)
        self.assertAlmostEqual(self.live_value(), 4.5)
        self.assertIn("or 4.5", self.eval_calls()[-1])

    def test_toggle_rejects_invalid_factor(self) -> None:
        for value in ("abc", "0.5", "10.5", "2x"):
            result = self.run_script(value)
            self.assertEqual(result.returncode, 2, value)
            self.assertIn("factor must be a number", result.stderr)

    def test_commit_refuses_symlinked_state_dir(self) -> None:
        self.assertEqual(self.run_script("--adjust-start").returncode, 0)
        real_dir = self.root / "real-state"
        real_dir.mkdir(mode=0o700)
        self.state_home.mkdir()
        (self.state_home / "hypr").symlink_to(real_dir)
        result = self.run_script("--adjust-commit")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not write saved zoom factor", result.stderr)
        self.assertFalse((real_dir / "zoom-factor").exists())
        self.assertFalse(self.session_file.exists())


if __name__ == "__main__":
    unittest.main()
