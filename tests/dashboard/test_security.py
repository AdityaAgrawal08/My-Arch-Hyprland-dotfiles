#!/usr/bin/env python3
"""Adversarial tests for the hardening pass.

Covers crafted state (NaN/inf timestamps, malformed IDs), rich-text markup,
notification concurrency/timeout bounds, private runtime/state permissions and
Hyprland Lua interpolation.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLabel

from dashboard.core import (
    events,
    hypr_integration,
    ipc,
    models,
    notifier,
    scheduler,
    store,
)

DASH = Path(__file__).resolve().parents[2] / "hypr/.config/hypr/scripts/dashboard"


class TimestampSanitationTests(unittest.TestCase):
    def test_non_finite_and_out_of_range_timestamps_become_zero(self) -> None:
        values = (
            "nan",
            float("nan"),
            "inf",
            float("inf"),
            float("-inf"),
            1e30,
            -5,
            "4102444801",
            0,
        )
        for value in values:
            event = models.Event.from_dict({"end_at": value, "notify_at": value})
            self.assertEqual(event.end_at, 0.0, repr(value))
            self.assertEqual(event.notify_at, 0.0, repr(value))

    def test_valid_timestamps_survive(self) -> None:
        event = models.Event.from_dict(
            {"end_at": 1795337365, "notify_at": "1795337000.5"}
        )
        self.assertEqual(event.end_at, 1795337365.0)
        self.assertEqual(event.notify_at, 1795337000.5)

    def test_formatting_invalid_timestamps_never_raises(self) -> None:
        for value in (float("nan"), float("inf"), 1e30):
            event = models.Event(name="Exam", end_at=value, notify_at=value)
            self.assertEqual(events.event_time_text(value), "No time")
            self.assertIn("No time", events.notification_title(event))

    def test_scheduler_refuses_non_finite_timestamps(self) -> None:
        event = models.Event(name="Exam", notify_at=float("inf"))
        with (
            patch.object(scheduler, "cancel"),
            patch.object(scheduler.shutil, "which", return_value="/usr/bin/tool"),
            patch.object(scheduler.subprocess, "run") as run,
        ):
            scheduler.arm(event)
        run.assert_not_called()

    def test_version_garbage_falls_back(self) -> None:
        self.assertEqual(models.DashboardState.from_dict({"version": "nan"}).version, 1)
        self.assertEqual(models.DashboardState.from_dict({"version": -3}).version, 1)


class IdSanitationTests(unittest.TestCase):
    def test_invalid_ids_are_replaced_with_valid_ones(self) -> None:
        values = (None, "", "-abc", "../../etc/passwd", "A" * 32, "0x1234", 12)
        for value in values:
            for cls in (models.Subtask, models.Todo, models.Event):
                item = cls.from_dict({"id": value})
                self.assertTrue(models.valid_id(item.id), repr(value))
                self.assertNotEqual(item.id, value)

    def test_valid_id_is_preserved(self) -> None:
        ident = "0123456789abcdef0123456789abcdef"
        self.assertEqual(models.Event.from_dict({"id": ident}).id, ident)

    def test_scheduler_unit_never_echoes_unsafe_input(self) -> None:
        unit = scheduler._unit("../../bad id; rm -rf /")
        self.assertRegex(unit, r"^productivity-dashboard-[0-9a-f]{12}$")
        safe = scheduler._unit("0123456789abcdef0123456789abcdef")
        self.assertEqual(safe, "productivity-dashboard-0123456789ab")

    def test_popup_rejects_invalid_ids(self) -> None:
        with patch.object(notifier.subprocess, "run") as run:
            for value in ("--help", "-x", "", "../../x", "A" * 32):
                self.assertEqual(notifier.show_popup(value), notifier.SEND_FAILED)
        run.assert_not_called()

    def test_popup_uses_a_single_argument_token(self) -> None:
        ident = "0123456789abcdef0123456789abcdef"
        completed = type("Completed", (), {"stdout": "dismiss\n"})()
        with patch.object(notifier.subprocess, "run", return_value=completed) as run:
            self.assertEqual(notifier.show_popup(ident), "dismiss")
        command = run.call_args.args[0]
        self.assertIn(f"--notify={ident}", command)
        self.assertNotIn("--notify", command)

    def test_main_rejects_malformed_notify_id(self) -> None:
        spec = importlib.util.spec_from_file_location("dash_main", DASH / "main.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with patch.object(module.sys, "argv", ["main.py", "--notify=--help"]):
            self.assertEqual(module.main(), 2)


class MarkupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_notify_send_escapes_pango_markup(self) -> None:
        completed = type("Completed", (), {"stdout": ""})()
        with (
            patch.object(notifier.shutil, "which", return_value="/usr/bin/notify-send"),
            patch.object(notifier.subprocess, "run", return_value=completed) as run,
        ):
            self.assertTrue(notifier.send("<b>Task</b> & friend", "line <img src=x>"))
        argv = run.call_args.args[0]
        self.assertIn("&lt;b&gt;Task&lt;/b&gt; &amp; friend", argv)
        self.assertIn("line &lt;img src=x&gt;", argv)

    def test_event_row_labels_are_plain_text(self) -> None:
        from dashboard.ui.events_widget import EventRow

        row = EventRow(
            models.Event(
                name="<b>bold</b>",
                description="<img src='file:///etc/passwd'>",
                end_at=time.time() + 60,
            )
        )
        labels = row.findChildren(QLabel)
        self.assertTrue(labels)
        for label in labels:
            self.assertEqual(label.textFormat(), Qt.PlainText, label.text())

    def test_notification_labels_are_plain_text_and_escape_closes(self) -> None:
        from dashboard.ui.notification import NotificationWindow

        geometry = {
            "x": 0,
            "y": 0,
            "width": 1280,
            "height": 720,
            "scale": 1.0,
            "bar_bottom": 42,
        }
        with patch.object(hypr_integration, "display_geometry", return_value=geometry):
            window = NotificationWindow("<b>Title</b>", "<img src=x>")
        try:
            for label in window.findChildren(QLabel):
                self.assertEqual(label.textFormat(), Qt.PlainText)
            window.show()
            window.keyPressEvent(
                QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)
            )
            self.assertFalse(window.isVisible())
        finally:
            window.close()


class NotificationConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="dash-sec-events-")
        self.patch = patch.dict(os.environ, {"XDG_DATA_HOME": self.temp.name})
        self.patch.start()
        importlib.reload(store)
        importlib.reload(events)

    def tearDown(self) -> None:
        self.patch.stop()
        self.temp.cleanup()

    def _due_state(self, count: int) -> None:
        state = models.DashboardState()
        now = time.time()
        for index in range(count):
            state.events.append(
                models.Event(
                    name=f"Event {index}",
                    end_at=now + 3600,
                    notify_at=now - 10 - index,
                )
            )
        self.assertTrue(store.save(state))

    def test_only_one_popup_per_run(self) -> None:
        self._due_state(3)
        with (
            patch.object(notifier, "show_popup", return_value="dismiss") as popup,
            patch.object(scheduler, "arm_all"),
        ):
            changed, fired = events.check_all()
        self.assertTrue(changed)
        self.assertEqual(popup.call_count, 1)
        self.assertEqual(len(fired), 1)
        state = store.load()
        self.assertEqual(sum(event.dismissed for event in state.events), 1)
        self.assertEqual(sum(not event.notified for event in state.events), 2)

        with (
            patch.object(notifier, "show_popup", return_value="dismiss") as popup,
            patch.object(scheduler, "arm_all"),
        ):
            events.check_all()
        self.assertEqual(popup.call_count, 1)
        self.assertEqual(sum(event.dismissed for event in store.load().events), 2)

    def test_overlapping_run_is_skipped(self) -> None:
        self._due_state(1)
        with store.notify_lock() as acquired:
            self.assertTrue(acquired)
            with (
                patch.object(notifier, "show_popup") as popup,
                patch.object(scheduler, "arm_all"),
            ):
                changed, fired = events.check_all()
        self.assertFalse(changed)
        self.assertEqual(fired, [])
        popup.assert_not_called()
        self.assertFalse(store.load().events[0].notified)


class StateFileHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="dash-sec-load-")
        self.patch = patch.dict(os.environ, {"XDG_DATA_HOME": self.temp.name})
        self.patch.start()
        importlib.reload(store)

    def tearDown(self) -> None:
        self.patch.stop()
        self.temp.cleanup()

    def test_symlinked_state_is_ignored(self) -> None:
        store._ensure_dir()
        target = Path(self.temp.name) / "outside.json"
        target.write_text('{"todos": [{"name": "leak"}]}')
        store.STATE_FILE.symlink_to(target)
        self.assertEqual(store.load().todos, [])

    def test_oversized_state_is_ignored(self) -> None:
        store._ensure_dir()
        store.STATE_FILE.write_bytes(
            b'{"todos": []}' + b" " * (store.MAX_STATE_BYTES + 1)
        )
        self.assertEqual(store.load().todos, [])

    def test_directory_state_is_ignored(self) -> None:
        store._ensure_dir()
        store.STATE_FILE.mkdir()
        self.assertEqual(store.load().todos, [])

    def test_deeply_nested_json_is_ignored(self) -> None:
        store._ensure_dir()
        # Small on disk (400 KB) but deep enough for json to raise RecursionError.
        store.STATE_FILE.write_text("[" * 200_000 + "]" * 200_000)
        self.assertEqual(store.load().todos, [])

    def test_decode_memory_error_is_ignored(self) -> None:
        store._ensure_dir()
        store.STATE_FILE.write_text("{}")
        with patch.object(store.json, "loads", side_effect=MemoryError):
            self.assertEqual(store.load().todos, [])


class PermissionTests(unittest.TestCase):
    def test_state_dir_and_locks_are_private(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dash-sec-store-") as tmp:
            with patch.dict(os.environ, {"XDG_DATA_HOME": tmp}):
                importlib.reload(store)
                self.assertTrue(store.save(models.DashboardState()))
                self.assertEqual(stat.S_IMODE(store.STATE_DIR.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(store.LOCK_FILE.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(store.STATE_FILE.stat().st_mode), 0o600)

    def test_ipc_runtime_dir_is_private_and_close_is_per_pid(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dash-sec-ipc-") as tmp:
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}):
                importlib.reload(ipc)
                self.assertFalse(ipc.close_requested(pid=1111))
                ipc.request_close(pid=1111)
                self.assertTrue(ipc.close_requested(pid=1111))
                self.assertFalse(ipc.close_requested(pid=2222))
                root = ipc.RUNTIME_ROOT
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
                self.assertFalse(root.is_symlink())
                ipc.clear_close_request(pid=1111)
                self.assertFalse(ipc.close_requested(pid=1111))


class HyprAddressTests(unittest.TestCase):
    def test_rejects_unsafe_addresses(self) -> None:
        values = (
            "",
            "address",
            "0x1; rm -rf /",
            "0x" + "z" * 4,
            "0x" + "a" * 17,
            '0x1" }) os.execute("id") --',
        )
        for value in values:
            with patch.object(hypr_integration.subprocess, "run") as run:
                hypr_integration.raise_window(value)
            run.assert_not_called()

    def test_accepts_hex_address(self) -> None:
        with patch.object(hypr_integration.subprocess, "run") as run:
            hypr_integration.raise_window("0x55c1a2b3d4e5")
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["hyprctl", "eval"])
        self.assertIn("address:0x55c1a2b3d4e5", command[2])


if __name__ == "__main__":
    unittest.main()
