#!/usr/bin/env python3
"""Tests for the cursor zoom toggle/scrubber helpers and UI controls.

Run headless; no live Hyprland session is required.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor,
    QImage,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "hypr" / ".config" / "hypr" / "scripts"
SCRUBBER = SCRIPTS / "zoom_scrubber.py"
TOGGLE = SCRIPTS / "zoom_toggle.sh"


def _load_scrubber():
    spec = importlib.util.spec_from_file_location("zoom_scrubber", SCRUBBER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["zoom_scrubber"] = module
    spec.loader.exec_module(module)
    return module


scrubber = _load_scrubber()

APP: QApplication | None = None


def setUpModule() -> None:
    global APP
    APP = QApplication.instance() or QApplication([])


def _state_env(tmp: str) -> dict[str, str]:
    return {"XDG_STATE_HOME": tmp}


def _make_window(
    *,
    saved: float = 2.5,
    previous: float = 2.0,
    was_zoomed: bool = False,
    source: QImage | None = None,
    backdrop: QImage | None = None,
):
    win = scrubber.ZoomScrubber(
        geometry=QRect(0, 0, 1280, 720),
        saved_factor=saved,
        previous_factor=previous,
        was_zoomed=was_zoomed,
        source_image=source,
        backdrop_image=backdrop,
        cursor_pos=QPointF(640, 360),
    )
    win.resize(1280, 720)
    win._entry = 1.0
    return win


def _drain(ms: int = 40) -> None:
    assert APP is not None
    for _ in range(ms // 4):
        APP.processEvents()


class StateTests(unittest.TestCase):
    def test_clamp_factor(self) -> None:
        self.assertEqual(scrubber.clamp_factor(0.5), scrubber.MIN_FACTOR)
        self.assertEqual(scrubber.clamp_factor(99), scrubber.MAX_FACTOR)
        self.assertEqual(scrubber.clamp_factor("2.345"), 2.35)
        for bad in ("garbage", "nan", "inf", None):
            self.assertEqual(scrubber.clamp_factor(bad), scrubber.DEFAULT_FACTOR)

    def test_state_roundtrip_and_permissions(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            self.assertEqual(scrubber.read_saved_factor(), 2.0)
            self.assertTrue(scrubber.write_saved_factor(3.456))
            path = scrubber.state_file()
            self.assertEqual(path.read_text(), "3.46\n")
            self.assertEqual(scrubber.read_saved_factor(), 3.46)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(scrubber.state_dir().stat().st_mode & 0o777, 0o700)

    def test_invalid_state_falls_back(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            self.assertTrue(scrubber.write_saved_factor(2.5))
            path = scrubber.state_file()
            for raw in ("garbage\n", "1.0\n", "1e2\n", "x" * 100 + "\n"):
                path.write_text(raw)
                self.assertEqual(scrubber.read_saved_factor(), 2.0, raw)
            path.write_text("99\n")
            self.assertEqual(scrubber.read_saved_factor(), 5.0)
            path.write_text("1.05\n")
            self.assertEqual(scrubber.read_saved_factor(), 1.1)

    def test_symlinks_rejected_and_never_followed(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            self.assertTrue(scrubber.write_saved_factor(2.5))
            path = scrubber.state_file()
            target = Path(tmp) / "outside"
            target.write_text("4.0\n")
            path.unlink()
            path.symlink_to(target)
            self.assertEqual(scrubber.read_saved_factor(), 2.0)
            self.assertTrue(scrubber.write_saved_factor(3.0))
            self.assertFalse(path.is_symlink())
            self.assertEqual(target.read_text(), "4.0\n")
            self.assertEqual(path.read_text(), "3.00\n")

        # A symlinked state directory is rejected for both read and write.
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            real = Path(tmp) / "real"
            real.mkdir(mode=0o700)
            (real / "zoom-factor").write_text("4.0\n")
            (Path(tmp) / "hypr").symlink_to(real)
            self.assertEqual(scrubber.read_saved_factor(), 2.0)
            self.assertFalse(scrubber.write_saved_factor(3.0))

    def test_runtime_marker(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}),
        ):
            scrubber.write_active_marker()
            marker = scrubber.runtime_dir() / "active"
            self.assertEqual(marker.read_text().strip(), str(os.getpid()))
            self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
            self.assertEqual(scrubber.runtime_dir().stat().st_mode & 0o777, 0o700)
            # Another process must not clear our marker.
            with mock.patch.object(scrubber.os, "getpid", return_value=os.getpid() + 1):
                scrubber.clear_active_marker()
            self.assertTrue(marker.exists())
            scrubber.clear_active_marker()
            self.assertFalse(marker.exists())

    def test_shell_state_matches_python(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            env = {**os.environ, **_state_env(tmp)}
            # Missing file -> default.
            out = subprocess.check_output([str(TOGGLE), "--get"], text=True, env=env)
            self.assertEqual(out.strip(), "2.0")
            # Valid value -> clamped/read as 2 decimals.
            scrubber.write_saved_factor(3.256)
            out = subprocess.check_output([str(TOGGLE), "--get"], text=True, env=env)
            self.assertEqual(out.strip(), "3.26")
            # Hand-edited outlier -> clamped to 5.00.
            scrubber.state_file().write_text("7.5\n")
            out = subprocess.check_output([str(TOGGLE), "--get"], text=True, env=env)
            self.assertEqual(out.strip(), "5.00")
            # Corrupt -> default.
            scrubber.state_file().write_text("garbage\n")
            out = subprocess.check_output([str(TOGGLE), "--get"], text=True, env=env)
            self.assertEqual(out.strip(), "2.0")
            # Invalid internal mode fails before touching the compositor.
            result = subprocess.run(
                [str(TOGGLE), "--animate-to", "0.5"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 2)

    def test_live_factor_calls(self) -> None:
        with (
            mock.patch.object(scrubber.subprocess, "run") as run,
            mock.patch.object(scrubber.subprocess, "Popen") as popen,
        ):
            run.return_value = mock.Mock()
            popen.return_value = mock.Mock()
            self.assertTrue(scrubber.set_live_factor(3.25))
            lua = run.call_args.args[0][2]
            self.assertIn("__zoom_anim", lua)
            self.assertIn("zoom_factor = 3.2500", lua)
            self.assertTrue(scrubber.set_live_factor(3.25, animate=True))
            args = popen.call_args.args[0]
            self.assertEqual(args[0], str(TOGGLE))
            self.assertEqual(args[1], "--animate-to")
            self.assertEqual(args[2], "3.2500")
            # Out-of-range values clamp to Hyprland's ceiling, invalid rejected.
            self.assertTrue(scrubber.set_live_factor(12.0))
            self.assertIn("zoom_factor = 10.0000", run.call_args.args[0][2])
            self.assertFalse(scrubber.set_live_factor(float("nan")))
            self.assertFalse(scrubber.set_live_factor("bad"))


class InteractionTests(unittest.TestCase):
    def test_rail_mapping_and_pointer_drag(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            win = _make_window(saved=2.5)
            for factor in (1.1, 2.0, 3.25, 5.0):
                self.assertAlmostEqual(
                    win._x_to_factor(win._factor_to_x(factor)), factor, places=2
                )
            x0, x1, rail_y = win._rail_geometry()
            self.assertTrue(win._in_rail_hit(QPointF((x0 + x1) / 2, rail_y)))
            self.assertFalse(win._in_rail_hit(QPointF(5, 5)))

            x = win._factor_to_x(4.0)
            win.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    QPointF(x, rail_y),
                    QPointF(x, rail_y),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertAlmostEqual(win._factor, 4.0, places=2)
            x15 = win._factor_to_x(1.5)
            win.mouseMoveEvent(
                QMouseEvent(
                    QEvent.Type.MouseMove,
                    QPointF(x15, rail_y),
                    QPointF(x15, rail_y),
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertAlmostEqual(win._factor, 1.5, places=2)
            win.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    QPointF(x15, rail_y),
                    QPointF(x15, rail_y),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertFalse(win._dragging)

    def test_keyboard_and_wheel_controls(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            win = _make_window(saved=2.0)
            win.set_factor(2.0, animate=False)

            def key(k, mods=Qt.KeyboardModifier.NoModifier):
                win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, k, mods))

            key(Qt.Key.Key_Right)
            self.assertAlmostEqual(win._factor, 2.05)
            key(Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
            self.assertAlmostEqual(win._factor, 1.55)
            key(Qt.Key.Key_End)
            self.assertEqual(win._factor, scrubber.MAX_FACTOR)
            key(Qt.Key.Key_Home)
            self.assertEqual(win._factor, scrubber.MIN_FACTOR)
            key(Qt.Key.Key_R)
            self.assertEqual(win._factor, scrubber.DEFAULT_FACTOR)

            win.wheelEvent(
                QWheelEvent(
                    QPointF(500, 500),
                    QPointF(500, 500),
                    QPoint(0, 0),
                    QPoint(0, 120),
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase,
                    False,
                )
            )
            self.assertAlmostEqual(win._factor, 2.1)
            win.wheelEvent(
                QWheelEvent(
                    QPointF(500, 500),
                    QPointF(500, 500),
                    QPoint(0, 0),
                    QPoint(0, -120),
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.ShiftModifier,
                    Qt.ScrollPhase.NoScrollPhase,
                    False,
                )
            )
            self.assertAlmostEqual(win._factor, 1.6)

    def test_confirm_saves_and_animates_when_previously_zoomed(self) -> None:
        calls: list[tuple[float, bool]] = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
            mock.patch.object(
                scrubber,
                "set_live_factor",
                side_effect=lambda value, animate=False: (
                    calls.append((value, animate)) or True
                ),
            ),
        ):
            win = _make_window(saved=2.5, previous=2.0, was_zoomed=True)
            win.set_factor(3.25, animate=False)
            win.confirm()
            self.assertTrue(win._confirmed)
            self.assertEqual(calls, [(3.25, True)])
            self.assertEqual(scrubber.read_saved_factor(), 3.25)
            _drain(200)

    def test_cancel_restores_zoom_and_keeps_saved_state(self) -> None:
        calls: list[tuple[float, bool]] = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
            mock.patch.object(
                scrubber,
                "set_live_factor",
                side_effect=lambda value, animate=False: (
                    calls.append((value, animate)) or True
                ),
            ),
        ):
            win = _make_window(saved=2.5, previous=1.75, was_zoomed=True)
            win.cancel()
            self.assertTrue(win._closing)
            self.assertFalse(win._confirmed)
            self.assertEqual(calls, [(1.75, True)])
            self.assertFalse(scrubber.state_file().exists())
            _drain(200)

    def test_escape_and_outside_click_cancel(self) -> None:
        calls: list[tuple[float, bool]] = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
            mock.patch.object(
                scrubber,
                "set_live_factor",
                side_effect=lambda value, animate=False: (
                    calls.append((value, animate)) or True
                ),
            ),
        ):
            win = _make_window(was_zoomed=False)
            win.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_Escape,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertTrue(win._closing)
            self.assertEqual(calls, [])
            _drain(200)

            win = _make_window(was_zoomed=False)
            win.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    QPointF(5, 5),
                    QPointF(5, 5),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertTrue(win._closing)
            self.assertEqual(calls, [])
            _drain(200)

    def test_offscreen_render_with_and_without_screenshot(self) -> None:
        source = QImage(1920, 1080, QImage.Format.Format_RGB888)
        source.fill(QColor("#20242c"))
        painter = QPainter(source)
        gradient = QLinearGradient(0, 0, 1920, 1080)
        gradient.setColorAt(0, QColor("#2b3a55"))
        gradient.setColorAt(1, QColor("#6b3f2a"))
        painter.fillRect(0, 0, 1920, 1080, gradient)
        painter.end()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, _state_env(tmp)),
        ):
            win = _make_window(
                saved=2.5, was_zoomed=True, source=source, backdrop=source.copy()
            )
            win._display_factor = 2.5
            win._glow = 0.75
            pixmap = win.grab()
            self.assertFalse(pixmap.isNull())
            self.assertEqual((pixmap.width(), pixmap.height()), (1280, 720))

            fallback = _make_window(saved=2.0)
            fallback._display_factor = 2.0
            pixmap = fallback.grab()
            self.assertFalse(pixmap.isNull())


if __name__ == "__main__":
    unittest.main()
