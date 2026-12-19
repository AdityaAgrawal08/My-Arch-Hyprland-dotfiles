#!/usr/bin/env python3
"""Camera-style cursor zoom scrubber for Hyprland.

Fullscreen (monitor-sized) translucent overlay with a blurred live screenshot
backdrop, a lens preview around the cursor, and an animated zoom rail. The
saved value is written to ``$XDG_STATE_HOME/hypr/zoom-factor`` (outside the
dotfiles repository) and is consumed by ``zoom_toggle.sh`` for SUPER+Z.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter
from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QWidget

APP_ID = "hypr-zoom-scrubber"
WINDOW_TITLE = "Zoom Scrubber"
TOGGLE_SCRIPT = Path(__file__).resolve().with_name("zoom_toggle.sh")

DEFAULT_FACTOR = 2.0
MIN_FACTOR = 1.1
MAX_FACTOR = 5.0
STEP_FINE = 0.05
STEP_COARSE = 0.5
DEFAULT_STEP = 0.1
RAIL_FRACTION = 0.64

ZOOM_OPTION = "cursor:zoom_factor"


# ---------------------------------------------------------------------------
# Paths, state and Hyprland helpers
# ---------------------------------------------------------------------------


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / "hypr-zoom-scrubber"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "hypr"


def state_file() -> Path:
    return state_dir() / "zoom-factor"


def ensure_private_dir(path: Path) -> bool:
    """Create a 0700 directory owned by us, refusing symlinks."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return False
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return True


def clamp_factor(value: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return DEFAULT_FACTOR
    if not math.isfinite(number):
        return DEFAULT_FACTOR
    return round(min(max(number, MIN_FACTOR), MAX_FACTOR), 2)


def read_saved_factor() -> float:
    """Read the saved max zoom. Missing/corrupt/symlinked files fall back."""
    path = state_file()
    directory = state_dir()
    try:
        dir_info = directory.lstat()
    except OSError:
        return DEFAULT_FACTOR
    if (
        not stat.S_ISDIR(dir_info.st_mode)
        or dir_info.st_uid != os.getuid()
        or dir_info.st_mode & 0o022
    ):
        return DEFAULT_FACTOR
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return DEFAULT_FACTOR
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_size > 64
        ):
            return DEFAULT_FACTOR
        raw = os.read(fd, 64).decode("utf-8", "replace").strip()
    except OSError:
        return DEFAULT_FACTOR
    finally:
        os.close(fd)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
        return DEFAULT_FACTOR
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_FACTOR
    if not math.isfinite(value) or value <= 1.0:
        return DEFAULT_FACTOR
    return clamp_factor(value)


def write_saved_factor(value: float) -> bool:
    """Atomically persist the saved max zoom with private permissions."""
    target = clamp_factor(value)
    directory = state_dir()
    if not ensure_private_dir(directory):
        return False
    path = state_file()
    tmp_name: str | None = None
    fd: int | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".zoom-factor.", dir=directory)
        os.fchmod(fd, 0o600)
        os.write(fd, f"{target:.2f}\n".encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp_name, path)
        tmp_name = None
        return True
    except OSError:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _hyprctl(*args: str, timeout: float = 2.0) -> str:
    return subprocess.check_output(
        ["hyprctl", *args],
        text=True,
        timeout=timeout,
        stderr=subprocess.DEVNULL,
    )


def hyprctl_json(*args: str, timeout: float = 2.0):
    return json.loads(_hyprctl("-j", *args, timeout=timeout))


def get_live_factor() -> float:
    try:
        data = hyprctl_json("getoption", ZOOM_OPTION)
        value = float(data.get("float", 1.0))
        if math.isfinite(value) and value >= 1.0:
            return value
    except (
        OSError,
        ValueError,
        TypeError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
    ):
        pass
    return 1.0


def set_live_factor(value: float, *, animate: bool = False) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(number):
        return False
    # 1.0 turns the magnifier off; other values are clamped to Hyprland's
    # supported ceiling. Scrubber-owned values are pre-clamped to the
    # configured 1.1x-5.0x range, while restoring a previous live factor
    # preserves values set outside the scrubber.
    number = min(max(number, 1.0), 10.0)
    if animate:
        args = [str(TOGGLE_SCRIPT), "--animate-to", f"{number:.4f}"]
        try:
            subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except OSError:
            return False
    lua = (
        "if _G.__zoom_anim then _G.__zoom_anim:set_enabled(false); "
        "_G.__zoom_anim = nil end "
        f"hl.config({{ cursor = {{ zoom_factor = {number:.4f} }} }})"
    )
    try:
        subprocess.run(
            ["hyprctl", "eval", lua],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


@dataclass(frozen=True)
class Monitor:
    name: str
    width: int
    height: int
    scale: float
    focused: bool


def get_focused_monitor() -> Monitor | None:
    try:
        monitors = hyprctl_json("monitors")
    except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError):
        return None
    if not isinstance(monitors, list) or not monitors:
        return None
    data = next((m for m in monitors if m.get("focused")), monitors[0])
    try:
        return Monitor(
            name=str(data["name"]),
            width=int(data["width"]),
            height=int(data["height"]),
            scale=float(data.get("scale") or 1.0) or 1.0,
            focused=bool(data.get("focused")),
        )
    except (KeyError, TypeError, ValueError):
        return None


_CURSOR_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


def get_cursor_pos() -> tuple[float, float] | None:
    try:
        raw = _hyprctl("cursorpos")
    except (OSError, subprocess.SubprocessError):
        return None
    match = _CURSOR_RE.match(raw)
    if not match:
        return None
    return float(match.group(1)), float(match.group(2))


# ---------------------------------------------------------------------------
# Screenshot capture (browser is behind the overlay; captured before show)
# ---------------------------------------------------------------------------


def _pil_to_qimage(image: Image.Image) -> QImage:
    rgb = image.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimage = QImage(
        data,
        rgb.width,
        rgb.height,
        rgb.width * 3,
        QImage.Format.Format_RGB888,
    )
    return qimage.copy()


def capture_screenshot(monitor_name: str) -> tuple[QImage | None, QImage | None]:
    """Return (sharp source, blurred/dimmed backdrop), or (None, None)."""
    runtime = runtime_dir()
    if not ensure_private_dir(runtime):
        return None, None
    shot = runtime / f"backdrop-{os.getpid()}.png"
    try:
        if shot.is_symlink() or shot.exists():
            shot.unlink(missing_ok=True)
        try:
            subprocess.run(
                ["grim", "-o", monitor_name, str(shot)],
                check=True,
                capture_output=True,
                timeout=3,
            )
        except (OSError, subprocess.SubprocessError):
            # Fallback: capture the whole layout; single monitor is common.
            subprocess.run(
                ["grim", str(shot)],
                check=True,
                capture_output=True,
                timeout=3,
            )
        with Image.open(shot) as image:
            source = image.convert("RGB").copy()
    except Exception:
        return None, None
    finally:
        try:
            shot.unlink(missing_ok=True)
        except OSError:
            pass

    try:
        blurred = source.filter(ImageFilter.GaussianBlur(radius=22))
        blurred = ImageEnhance.Brightness(blurred).enhance(0.42)
        blurred = ImageEnhance.Color(blurred).enhance(0.85)
        return _pil_to_qimage(source), _pil_to_qimage(blurred)
    except Exception:
        return _pil_to_qimage(source), None


# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------


def _qcolor(value: object, fallback: str) -> QColor:
    color = QColor(str(value)) if value else QColor()
    if not color.isValid():
        color = QColor(fallback)
    return color


def _with_alpha(color: QColor, alpha: int) -> QColor:
    result = QColor(color)
    result.setAlpha(max(0, min(255, int(alpha))))
    return result


@dataclass(frozen=True)
class Palette:
    bg: QColor
    surface: QColor
    border: QColor
    fg: QColor
    muted: QColor
    accent: QColor
    on_accent: QColor


def load_palette() -> Palette:
    cache_home = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    theme_path = Path(cache_home) / "autotheme" / "theme.json"
    data: dict[str, object] = {}
    try:
        if theme_path.is_file() and theme_path.stat().st_size <= 2 * 1024 * 1024:
            loaded = json.loads(theme_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
    except (OSError, ValueError, json.JSONDecodeError):
        data = {}
    return Palette(
        bg=_qcolor(data.get("bg"), "#101010"),
        surface=_qcolor(data.get("surface"), "#181513"),
        border=_qcolor(data.get("border"), "#3a2c24"),
        fg=_qcolor(data.get("fg"), "#f4eae2"),
        muted=_qcolor(data.get("muted"), "#9d8b7e"),
        accent=_qcolor(data.get("accent"), "#e8a06a"),
        on_accent=_qcolor(data.get("onAccent"), "#1a1009"),
    )


# ---------------------------------------------------------------------------
# Single-instance IPC + runtime marker
# ---------------------------------------------------------------------------


def ipc_path() -> str:
    runtime = runtime_dir()
    if not ensure_private_dir(runtime):
        return ""
    return str(runtime / "ipc.sock")


def cancel_running_instance(path: str) -> bool:
    if not path:
        return False
    socket = QLocalSocket()
    socket.connectToServer(path)
    if not socket.waitForConnected(120):
        return False
    try:
        socket.write(b"cancel\n")
        socket.flush()
        socket.waitForBytesWritten(120)
    finally:
        socket.disconnectFromServer()
    return True


def write_active_marker() -> None:
    runtime = runtime_dir()
    if not ensure_private_dir(runtime):
        return
    marker = runtime / "active"
    try:
        fd = os.open(
            marker,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        finally:
            os.close(fd)
    except OSError:
        pass


def clear_active_marker() -> None:
    runtime = runtime_dir()
    marker = runtime / "active"
    try:
        if marker.is_symlink():
            return
        if marker.is_file():
            raw = marker.read_text(encoding="ascii", errors="ignore").strip()
            if raw == str(os.getpid()):
                marker.unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _font(
    pixels: int,
    weight: QFont.Weight = QFont.Weight.Normal,
    spacing: float | None = None,
) -> QFont:
    font = QFont("Inter")
    font.setPixelSize(pixels)
    font.setWeight(weight)
    if spacing is not None:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def _mono_font(pixels: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont("JetBrains Mono")
    font.setPixelSize(pixels)
    font.setWeight(weight)
    return font


class ZoomScrubber(QWidget):
    # Custom animatable properties.
    def _get_entry(self) -> float:
        return self._entry

    def _set_entry(self, value: float) -> None:
        self._entry = max(0.0, min(1.0, float(value)))
        self.update()

    entry = Property(float, _get_entry, _set_entry)

    def _get_glow(self) -> float:
        return self._glow

    def _set_glow(self, value: float) -> None:
        self._glow = max(0.0, min(1.0, float(value)))
        self.update()

    glow = Property(float, _get_glow, _set_glow)

    def _get_confirm(self) -> float:
        return self._confirm

    def _set_confirm(self, value: float) -> None:
        self._confirm = max(0.0, min(1.0, float(value)))
        self.update()

    confirm = Property(float, _get_confirm, _set_confirm)

    def __init__(
        self,
        *,
        geometry: QRect,
        saved_factor: float,
        previous_factor: float,
        was_zoomed: bool,
        source_image: QImage | None,
        backdrop_image: QImage | None,
        cursor_pos: QPointF | None,
        palette: Palette | None = None,
    ) -> None:
        super().__init__()
        self._factor = clamp_factor(saved_factor)
        self._display_factor = self._factor
        self._previous_factor = max(1.0, float(previous_factor))
        self._was_zoomed = bool(was_zoomed)
        self._source_image = source_image
        self._backdrop_image = backdrop_image
        self._cursor_pos = cursor_pos
        self._palette = palette or load_palette()

        self._entry = 0.0
        self._glow = 0.0
        self._confirm = 0.0
        self._dragging = False
        self._closing = False
        self._confirmed = False
        self._glow_target = 0.0
        self._value_anim: QVariantAnimation | None = None

        self.setWindowTitle(WINDOW_TITLE)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setGeometry(geometry)

        self._entry_anim = QPropertyAnimation(self, b"entry", self)
        self._entry_anim.setDuration(280)
        self._entry_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._glow_anim = QPropertyAnimation(self, b"glow", self)
        self._glow_anim.setDuration(150)
        self._glow_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._confirm_anim = QPropertyAnimation(self, b"confirm", self)
        self._confirm_anim.setDuration(160)
        self._confirm_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_out_active = False
        self._entry_anim.finished.connect(self._on_entry_anim_finished)

    # -- geometry helpers ---------------------------------------------------

    def _card_size(self) -> tuple[float, float]:
        width = max(520.0, min(780.0, self.width() - 96.0))
        height = max(320.0, min(390.0, self.height() - 80.0))
        return width, height

    def _card_rect(self) -> QRectF:
        cw, ch = self._card_size()
        return QRectF(
            (self.width() - cw) / 2.0,
            (self.height() - ch) / 2.0,
            cw,
            ch,
        )

    def _rail_geometry(self) -> tuple[float, float, float]:
        rect = self._card_rect()
        cw, ch = rect.width(), rect.height()
        x0 = rect.left() + 46.0
        x1 = rect.right() - 46.0
        rail_y = rect.top() + ch * RAIL_FRACTION
        return x0, x1, rail_y

    def _factor_to_x(self, value: float) -> float:
        x0, x1, _rail_y = self._rail_geometry()
        t = (clamp_factor(value) - MIN_FACTOR) / (MAX_FACTOR - MIN_FACTOR)
        return x0 + max(0.0, min(1.0, t)) * (x1 - x0)

    def _x_to_factor(self, x: float) -> float:
        x0, x1, _rail_y = self._rail_geometry()
        if x1 <= x0:
            return self._factor
        t = max(0.0, min(1.0, (x - x0) / (x1 - x0)))
        return round(MIN_FACTOR + t * (MAX_FACTOR - MIN_FACTOR), 2)

    def _in_rail_hit(self, pos: QPointF) -> bool:
        x0, x1, rail_y = self._rail_geometry()
        return (x0 - 18.0) <= pos.x() <= (x1 + 18.0) and (rail_y - 30.0) <= pos.y() <= (
            rail_y + 58.0
        )

    # -- value / glow animation --------------------------------------------

    def _set_value_animation(self, value: float, duration: int = 140) -> None:
        target = clamp_factor(value)
        self._factor = target
        if self._value_anim is not None:
            self._value_anim.stop()
            self._value_anim = None
        if abs(self._display_factor - target) < 1e-4:
            self._display_factor = target
            self.update()
            return
        anim = QVariantAnimation(self)
        anim.setStartValue(float(self._display_factor))
        anim.setEndValue(float(target))
        anim.setDuration(duration)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v: self._on_value_changed(float(v)))
        anim.finished.connect(lambda a=anim, t=target: self._on_value_finished(a, t))
        self._value_anim = anim
        anim.start()

    def _on_value_changed(self, value: float) -> None:
        self._display_factor = value
        self.update()

    def _on_value_finished(self, anim: QVariantAnimation, target: float) -> None:
        if self._value_anim is anim:
            self._display_factor = target
            self._value_anim = None
            self.update()

    def set_factor(self, value: float, *, animate: bool = True) -> None:
        target = clamp_factor(value)
        self._factor = target
        if animate:
            self._set_value_animation(target, 130)
        else:
            if self._value_anim is not None:
                self._value_anim.stop()
                self._value_anim = None
            self._display_factor = target
            self.update()

    def _set_glow_target(self, target: float) -> None:
        target = max(0.0, min(1.0, float(target)))
        if abs(target - self._glow_target) < 1e-4:
            return
        self._glow_target = target
        self._glow_anim.stop()
        self._glow_anim.setStartValue(self._glow)
        self._glow_anim.setEndValue(target)
        self._glow_anim.start()

    # -- lifecycle ----------------------------------------------------------

    def start_entry(self) -> None:
        self._entry_anim.stop()
        self._entry_anim.setStartValue(0.0)
        self._entry_anim.setEndValue(1.0)
        self._entry_anim.start()

    def confirm(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._confirmed = True
        value = clamp_factor(self._factor)
        if not write_saved_factor(value):
            print("zoom_scrubber: could not write saved zoom factor", file=sys.stderr)
        if self._was_zoomed:
            set_live_factor(value, animate=True)
        self._confirm_anim.stop()
        self._confirm_anim.setStartValue(0.0)
        self._confirm_anim.setEndValue(1.0)
        self._confirm_anim.finished.connect(self._fade_out)
        self._confirm_anim.start()

    def cancel(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._confirmed = False
        if self._was_zoomed:
            set_live_factor(self._previous_factor, animate=True)
        self._fade_out()

    def _fade_out(self) -> None:
        self._entry_anim.stop()
        self._entry_anim.setStartValue(self._entry)
        self._entry_anim.setEndValue(0.0)
        self._entry_anim.setDuration(150)
        self._entry_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_out_active = True
        self._entry_anim.start()

    def _on_entry_anim_finished(self) -> None:
        if self._fade_out_active:
            self._finish_close()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if not self._closing:
            self.cancel()
            event.ignore()
            return
        super().closeEvent(event)

    def _finish_close(self) -> None:
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # -- events -------------------------------------------------------------

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(0, self._ensure_focus)

    def _ensure_focus(self) -> None:
        if self._closing:
            return
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def keyPressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            event.accept()
            return
        key = event.key()
        mods = event.modifiers()
        coarse = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        step = STEP_COARSE if coarse else STEP_FINE

        if key == Qt.Key.Key_Escape:
            self.cancel()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.confirm()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Up):
            self.set_factor(self._factor + step, animate=True)
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Down):
            self.set_factor(self._factor - step, animate=True)
        elif key == Qt.Key.Key_Home:
            self.set_factor(MIN_FACTOR, animate=True)
        elif key == Qt.Key.Key_End:
            self.set_factor(MAX_FACTOR, animate=True)
        elif key == Qt.Key.Key_R:
            self.set_factor(DEFAULT_FACTOR, animate=True)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            event.accept()
            return
        pos = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            if self._in_rail_hit(pos):
                self._dragging = True
                self.set_factor(self._x_to_factor(pos.x()), animate=False)
                self._set_glow_target(1.0)
                event.accept()
                return
            if not self._card_rect().contains(pos):
                self.cancel()
                event.accept()
                return
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        pos = event.position()
        if self._dragging and not self._closing:
            self.set_factor(self._x_to_factor(pos.x()), animate=False)
            self._set_glow_target(1.0)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            over = self._in_rail_hit(pos)
            self._set_glow_target(1.0 if over else 0.0)
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if over
                else Qt.CursorShape.ArrowCursor
            )
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._set_glow_target(1.0 if self._in_rail_hit(event.position()) else 0.0)
        event.accept()

    def wheelEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            event.accept()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            event.accept()
            return
        direction = 1.0 if delta > 0 else -1.0
        coarse = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        step = STEP_COARSE if coarse else DEFAULT_STEP
        self.set_factor(self._factor + direction * step, animate=True)
        event.accept()

    # -- painting -----------------------------------------------------------

    def _with_alpha(self, color: QColor, alpha: int) -> QColor:
        return _with_alpha(color, alpha)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        width = float(self.width())
        height = float(self.height())
        entry = max(0.0, min(1.0, self._entry))
        if (entry <= 0.001 and self._closing) or width <= 0 or height <= 0:
            painter.end()
            return

        self._paint_backdrop(painter, width, height, entry)
        if entry > 0.001:
            self._paint_card(painter, width, height, entry)
        painter.end()

    def _paint_backdrop(
        self, painter: QPainter, width: float, height: float, entry: float
    ) -> None:
        palette = self._palette
        if self._backdrop_image is not None:
            painter.save()
            painter.setOpacity(entry)
            painter.drawImage(
                QRectF(0, 0, width, height),
                self._backdrop_image,
                QRectF(self._backdrop_image.rect()),
            )
            painter.restore()
        else:
            gradient = QLinearGradient(0, 0, 0, height)
            gradient.setColorAt(
                0.0, self._with_alpha(palette.surface, int(245 * entry))
            )
            gradient.setColorAt(1.0, self._with_alpha(palette.bg, int(250 * entry)))
            painter.save()
            painter.fillRect(QRectF(0, 0, width, height), QBrush(gradient))
            painter.restore()

        # Dim + vignette.
        vignette = QRadialGradient(
            QPointF(width / 2.0, height / 2.0), max(width, height) * 0.72
        )
        vignette.setColorAt(0.0, QColor(0, 0, 0, int(30 * entry)))
        vignette.setColorAt(0.72, QColor(0, 0, 0, int(70 * entry)))
        vignette.setColorAt(1.0, QColor(0, 0, 0, int(155 * entry)))
        painter.fillRect(QRectF(0, 0, width, height), QBrush(vignette))

        # Soft accent halo behind the card.
        halo = QRadialGradient(
            QPointF(width / 2.0, height / 2.0), min(width, height) * 0.45
        )
        halo.setColorAt(0.0, self._with_alpha(palette.accent, int(34 * entry)))
        halo.setColorAt(0.55, self._with_alpha(palette.accent, int(9 * entry)))
        halo.setColorAt(1.0, self._with_alpha(palette.accent, 0))
        painter.fillRect(QRectF(0, 0, width, height), QBrush(halo))

    def _paint_card(
        self, painter: QPainter, width: float, height: float, entry: float
    ) -> None:
        palette = self._palette
        cw, ch = self._card_size()
        ease = _ease_out_cubic(entry)
        scale = 0.94 + 0.06 * ease
        opacity = min(1.0, entry * 1.25)
        if self._confirm > 0.0:
            scale *= 1.0 + 0.012 * math.sin(math.pi * min(1.0, self._confirm))

        card_rect = QRectF(-cw / 2.0, -ch / 2.0, cw, ch)
        path = QPainterPath()
        path.addRoundedRect(card_rect, 22.0, 22.0)

        painter.save()
        painter.translate(width / 2.0, height / 2.0 + (1.0 - entry) * 20.0)
        painter.scale(scale, scale)
        painter.setOpacity(opacity)

        self._paint_card_shadow(painter, card_rect)

        gradient = QLinearGradient(0.0, card_rect.top(), 0.0, card_rect.bottom())
        gradient.setColorAt(0.0, _with_alpha(palette.surface, 238))
        gradient.setColorAt(0.55, _with_alpha(palette.bg, 246))
        gradient.setColorAt(1.0, _with_alpha(palette.bg, 250))
        painter.fillPath(path, QBrush(gradient))

        border_alpha = int(110 + 100 * min(1.0, self._confirm))
        painter.setPen(QPen(self._with_alpha(palette.border, border_alpha), 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        # Top edge sheen.
        sheen = QLinearGradient(card_rect.left(), 0.0, card_rect.right(), 0.0)
        sheen.setColorAt(0.0, self._with_alpha(palette.fg, 0))
        sheen.setColorAt(0.5, self._with_alpha(palette.fg, 26))
        sheen.setColorAt(1.0, self._with_alpha(palette.fg, 0))
        painter.setPen(QPen(QBrush(sheen), 1.0))
        painter.drawLine(
            QPointF(card_rect.left() + 24, card_rect.top() + 0.8),
            QPointF(card_rect.right() - 24, card_rect.top() + 0.8),
        )

        self._paint_content(painter, cw, ch)
        painter.restore()

    def _paint_card_shadow(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(1, 9):
            spread = i * 2.2
            offset_y = 10.0 + i * 2.6
            shadow_rect = rect.adjusted(
                -spread, -spread + offset_y, spread, spread + offset_y
            )
            alpha = max(3, 30 - i * 3)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(shadow_rect, 22.0 + spread, 22.0 + spread)
        painter.restore()

    def _paint_content(self, painter: QPainter, cw: float, ch: float) -> None:
        palette = self._palette
        left = -cw / 2.0 + 40.0
        right = cw / 2.0 - 40.0
        top = -ch / 2.0 + 40.0

        # Header: accent bar + eyebrow.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._with_alpha(palette.accent, 235))
        painter.drawRoundedRect(QRectF(left, top - 10.0, 3.0, 14.0), 1.5, 1.5)
        painter.setFont(_font(11, QFont.Weight.DemiBold, 1.6))
        painter.setPen(self._with_alpha(palette.muted, 225))
        painter.drawText(QPointF(left + 12.0, top + 2.0), "CURSOR ZOOM")

        # Big readout.
        value_text = f"{self._display_factor:.2f}"
        value_font = _mono_font(62, QFont.Weight.Bold)
        painter.setFont(value_font)
        painter.setPen(palette.fg)
        baseline_y = -ch / 2.0 + 118.0
        painter.drawText(QPointF(left, baseline_y), value_text)
        metrics = QFontMetricsF(value_font)
        number_width = metrics.horizontalAdvance(value_text)
        x_font = _font(30, QFont.Weight.Medium)
        painter.setFont(x_font)
        painter.setPen(self._with_alpha(palette.accent, 240))
        painter.drawText(QPointF(left + number_width + 4.0, baseline_y), "×")

        # Subtitle.
        painter.setFont(_font(12, QFont.Weight.Medium))
        painter.setPen(self._with_alpha(palette.muted, 225))
        subtitle = f"Saved max  ·  SUPER + Z toggles 1× ↔ {self._factor:.2f}×"
        painter.drawText(QPointF(left, baseline_y + 30.0), subtitle)

        if self._was_zoomed:
            badge_text = "ZOOM ACTIVE"
            badge_font = _font(9, QFont.Weight.DemiBold, 1.2)
            painter.setFont(badge_font)
            fm = QFontMetricsF(badge_font)
            badge_w = fm.horizontalAdvance(badge_text) + 18.0
            badge_rect = QRectF(left, baseline_y + 42.0, badge_w, 20.0)
            painter.setPen(self._with_alpha(palette.accent, 120))
            painter.setBrush(self._with_alpha(palette.accent, 26))
            painter.drawRoundedRect(badge_rect, 10.0, 10.0)
            painter.setPen(self._with_alpha(palette.accent, 240))
            painter.drawText(
                QRectF(badge_rect.left() + 9.0, badge_rect.top(), badge_w, 20.0),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                badge_text,
            )

        self._paint_loupe(painter, right, top)
        self._paint_rail(painter, cw, ch)

    def _paint_loupe(self, painter: QPainter, right: float, top: float) -> None:
        palette = self._palette
        radius = 78.0
        center = QPointF(right - radius, top + radius)

        painter.save()
        painter.translate(center)

        # Camera-lens tick ring.
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(48):
            angle = math.radians(i * 7.5 - 90.0)
            major = i % 4 == 0
            inner = radius + 7.0
            outer = radius + (13.0 if major else 10.0)
            painter.setPen(
                QPen(
                    self._with_alpha(
                        palette.accent if major else palette.muted, 120 if major else 70
                    ),
                    1.4 if major else 1.0,
                )
            )
            painter.drawLine(
                QPointF(math.cos(angle) * inner, math.sin(angle) * inner),
                QPointF(math.cos(angle) * outer, math.sin(angle) * outer),
            )

        lens_path = QPainterPath()
        lens_path.addEllipse(QPointF(0, 0), radius, radius)

        painter.save()
        painter.setClipPath(lens_path)
        painter.fillPath(lens_path, self._with_alpha(palette.bg, 245))
        if self._source_image is not None and self._display_factor > 0:
            image = self._source_image
            screen_w = max(1.0, float(self.width()))
            screen_h = max(1.0, float(self.height()))
            sx = image.width() / screen_w
            sy = image.height() / screen_h
            cursor = self._cursor_pos
            if cursor is None:
                cursor = QPointF(screen_w / 2.0, screen_h / 2.0)
            cx = cursor.x() * sx
            cy = cursor.y() * sy
            factor = max(MIN_FACTOR, self._display_factor)
            src_w = (2.0 * radius * sx) / factor
            src_h = (2.0 * radius * sy) / factor
            src_w = min(src_w, float(image.width()))
            src_h = min(src_h, float(image.height()))
            src_x = max(0.0, min(cx - src_w / 2.0, image.width() - src_w))
            src_y = max(0.0, min(cy - src_h / 2.0, image.height() - src_h))
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawImage(
                QRectF(-radius, -radius, 2.0 * radius, 2.0 * radius),
                image,
                QRectF(src_x, src_y, src_w, src_h),
            )
        else:
            # Fallback lens: rings and grid.
            painter.setPen(QPen(self._with_alpha(palette.border, 170), 1.0))
            for fraction in (0.25, 0.5, 0.75):
                r = radius * fraction
                painter.drawEllipse(QPointF(0, 0), r, r)
            painter.drawLine(QPointF(-radius, 0), QPointF(radius, 0))
            painter.drawLine(QPointF(0, -radius), QPointF(0, radius))

        # Lens inner vignette.
        lens_vignette = QRadialGradient(QPointF(0, 0), radius)
        lens_vignette.setColorAt(0.0, QColor(0, 0, 0, 0))
        lens_vignette.setColorAt(0.78, QColor(0, 0, 0, 30))
        lens_vignette.setColorAt(1.0, QColor(0, 0, 0, 130))
        painter.fillRect(
            QRectF(-radius, -radius, radius * 2, radius * 2), QBrush(lens_vignette)
        )

        # Crosshair.
        cross = self._with_alpha(palette.fg, 180)
        painter.setPen(QPen(cross, 1.0))
        painter.drawLine(QPointF(-10, 0), QPointF(10, 0))
        painter.drawLine(QPointF(0, -10), QPointF(0, 10))
        painter.setBrush(self._with_alpha(palette.accent, 230))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(0, 0), 2.2, 2.2)
        painter.restore()

        # Lens ring.
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self._with_alpha(palette.accent, 150), 1.6))
        painter.drawEllipse(QPointF(0, 0), radius + 1.0, radius + 1.0)
        painter.setPen(QPen(self._with_alpha(palette.fg, 35), 1.0))
        painter.drawEllipse(QPointF(0, 0), radius - 2.5, radius - 2.5)
        painter.restore()

        # Label under lens.
        painter.setFont(_font(9, QFont.Weight.DemiBold, 1.4))
        painter.setPen(self._with_alpha(palette.muted, 190))
        label_rect = QRectF(
            center.x() - radius, center.y() + radius + 16.0, radius * 2, 16.0
        )
        painter.drawText(
            label_rect,
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            "PREVIEW",
        )

    def _paint_rail(self, painter: QPainter, cw: float, ch: float) -> None:
        palette = self._palette
        x0 = -cw / 2.0 + 46.0
        x1 = cw / 2.0 - 46.0
        rail_y = -ch / 2.0 + ch * RAIL_FRACTION
        t = (self._display_factor - MIN_FACTOR) / (MAX_FACTOR - MIN_FACTOR)
        t = max(0.0, min(1.0, t))
        knob_x = x0 + t * (x1 - x0)

        # Track.
        track_rect = QRectF(x0, rail_y - 4.0, x1 - x0, 8.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._with_alpha(palette.border, 130))
        painter.drawRoundedRect(track_rect, 4.0, 4.0)

        # Active track.
        active_width = max(8.0, knob_x - x0)
        active_rect = QRectF(x0, rail_y - 4.0, min(active_width, x1 - x0), 8.0)
        active_grad = QLinearGradient(x0, 0.0, x1, 0.0)
        active_grad.setColorAt(0.0, self._with_alpha(palette.accent, 120))
        active_grad.setColorAt(1.0, self._with_alpha(palette.accent, 245))
        painter.setBrush(QBrush(active_grad))
        painter.drawRoundedRect(active_rect, 4.0, 4.0)

        # Ticks.
        painter.setFont(_font(10, QFont.Weight.Medium))
        tick_count = int(round((MAX_FACTOR - MIN_FACTOR) / 0.1))
        for i in range(tick_count + 1):
            value = round(MIN_FACTOR + i * 0.1, 2)
            if value > MAX_FACTOR + 1e-6:
                break
            pos = (value - MIN_FACTOR) / (MAX_FACTOR - MIN_FACTOR)
            x = x0 + pos * (x1 - x0)
            major = abs(value * 2.0 - round(value * 2.0)) < 1e-6
            active = value <= self._display_factor + 1e-6
            if major:
                color = self._with_alpha(
                    palette.accent if active else palette.muted, 190 if active else 105
                )
                painter.setPen(QPen(color, 1.5))
                painter.drawLine(QPointF(x, rail_y + 12.0), QPointF(x, rail_y + 23.0))
                # Label half-step marks (1.5, 2.0, ... 5.0).
                if value >= 1.5 - 1e-6:
                    label = f"{value:g}"
                    label_rect = QRectF(x - 18.0, rail_y + 27.0, 36.0, 16.0)
                    painter.setPen(
                        self._with_alpha(
                            palette.accent if active else palette.muted,
                            235 if active else 150,
                        )
                    )
                    painter.drawText(
                        label_rect,
                        int(
                            Qt.AlignmentFlag.AlignHCenter
                            | Qt.AlignmentFlag.AlignVCenter
                        ),
                        label,
                    )
            else:
                color = self._with_alpha(
                    palette.border if not active else palette.accent,
                    110 if not active else 115,
                )
                painter.setPen(QPen(color, 1.0))
                painter.drawLine(QPointF(x, rail_y + 15.0), QPointF(x, rail_y + 20.0))

        # Knob glow.
        glow_radius = 26.0 + 14.0 * self._glow
        glow = QRadialGradient(QPointF(knob_x, rail_y), glow_radius)
        glow.setColorAt(
            0.0, self._with_alpha(palette.accent, int(95 + 50 * self._glow))
        )
        glow.setColorAt(
            0.45, self._with_alpha(palette.accent, int(42 + 25 * self._glow))
        )
        glow.setColorAt(1.0, self._with_alpha(palette.accent, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(QPointF(knob_x, rail_y), glow_radius, glow_radius)

        # Knob.
        knob_radius = 9.0 + 2.5 * self._glow
        painter.setPen(QPen(self._with_alpha(palette.fg, 230), 2.0))
        painter.setBrush(palette.accent)
        painter.drawEllipse(QPointF(knob_x, rail_y), knob_radius, knob_radius)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._with_alpha(palette.on_accent, 235))
        painter.drawEllipse(QPointF(knob_x, rail_y), 3.0, 3.0)

        # Footer hints.
        painter.setFont(_font(10, QFont.Weight.Medium))
        painter.setPen(self._with_alpha(palette.muted, 175))
        footer_y = ch / 2.0 - 26.0
        painter.drawText(
            QPointF(-cw / 2.0 + 40.0, footer_y),
            "←/→ 0.05    Shift ±0.50    R reset",
        )
        right_text = "Enter save    Esc cancel"
        fm = QFontMetricsF(painter.font())
        painter.drawText(
            QPointF(cw / 2.0 - 40.0 - fm.horizontalAdvance(right_text), footer_y),
            right_text,
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _server_connection_handler(server: QLocalServer, window: ZoomScrubber):
    def handle() -> None:
        while server.hasPendingConnections():
            connection = server.nextPendingConnection()
            if connection is None:
                continue
            try:
                if connection.waitForReadyRead(100):
                    data = bytes(connection.readAll())
                    if b"cancel" in data:
                        window.cancel()
            finally:
                connection.disconnectFromServer()
                connection.deleteLater()

    return handle


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(WINDOW_TITLE)
    app.setDesktopFileName(APP_ID)
    app.setOrganizationName("aditya")
    app.setQuitOnLastWindowClosed(True)

    socket_path = ipc_path()
    if cancel_running_instance(socket_path):
        return 0

    server = QLocalServer()
    if socket_path:
        QLocalServer.removeServer(socket_path)
        if not server.listen(socket_path):
            print(
                "zoom_scrubber: could not listen for single-instance IPC",
                file=sys.stderr,
            )

    monitor = get_focused_monitor()
    if monitor is None:
        print("zoom_scrubber: could not read focused monitor", file=sys.stderr)
        return 1

    app.processEvents()
    screen = next(
        (s for s in app.screens() if s.name() == monitor.name),
        app.primaryScreen(),
    )
    if screen is None:
        print("zoom_scrubber: no Qt screen available", file=sys.stderr)
        return 1
    geometry = screen.geometry()

    live_before = get_live_factor()
    was_zoomed = live_before > 1.0 + 1e-6
    snapped = False
    window: ZoomScrubber | None = None
    try:
        write_active_marker()
        if was_zoomed:
            if not set_live_factor(1.0):
                print("zoom_scrubber: could not reset live zoom", file=sys.stderr)
                return 1
            snapped = True
            # Give the compositor a frame to paint the unzoomed desktop before
            # capturing the backdrop/loupe source.
            time.sleep(0.05)

        cursor = get_cursor_pos()
        cursor_local: QPointF | None = None
        if cursor is not None:
            cursor_local = QPointF(
                cursor[0] - float(geometry.x()),
                cursor[1] - float(geometry.y()),
            )

        source_image, backdrop_image = capture_screenshot(monitor.name)
        palette = load_palette()
        window = ZoomScrubber(
            geometry=geometry,
            saved_factor=read_saved_factor(),
            previous_factor=live_before,
            was_zoomed=was_zoomed,
            source_image=source_image,
            backdrop_image=backdrop_image,
            cursor_pos=cursor_local,
            palette=palette,
        )
        server.newConnection.connect(_server_connection_handler(server, window))
        window.show()
        window.start_entry()
        return app.exec()
    except Exception as exc:  # pragma: no cover - defensive cleanup
        print(f"zoom_scrubber: {exc}", file=sys.stderr)
        if snapped:
            set_live_factor(live_before)
        return 1
    finally:
        clear_active_marker()
        server.close()
        if socket_path:
            QLocalServer.removeServer(socket_path)


if __name__ == "__main__":
    raise SystemExit(main())
