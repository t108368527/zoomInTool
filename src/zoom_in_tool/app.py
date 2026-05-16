from __future__ import annotations

import argparse
import ctypes
import json
import logging
import math
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable

import cv2
import mediapipe as mp
import mss
from mediapipe.tasks.python import vision
from mediapipe.tasks.python.core.base_options import BaseOptions
from PySide6.QtCore import QPoint, QRect, QRectF, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QGuiApplication,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QStyle,
    QVBoxLayout,
    QWidget,
)


CAMERA_BACKEND_PYGRABBER = -7001
PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = PROJECT_ROOT / "logs"
LOG_PATH = LOG_DIR / "zoom_in_tool.log"


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(threadName)s %(message)s",
        handlers=[
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
        force=True,
    )

    def log_unhandled_exception(exc_type, exc_value, exc_traceback) -> None:
        logging.critical(
            "Unhandled exception",
            exc_info=(exc_type, exc_value, exc_traceback),
        )

    sys.excepthook = log_unhandled_exception


class Gesture(str, Enum):
    NONE = "none"
    FIST = "fist"
    OPEN = "open"
    OTHER = "other"


class OverlayMode(str, Enum):
    IDLE = "idle"
    ARMED = "armed"
    MAGNIFYING = "magnifying"
    PAUSED = "paused"


@dataclass(frozen=True)
class CameraDevice:
    index: int
    backend: int
    backend_name: str
    name: str
    width: int
    height: int
    external_score: float

    @property
    def label(self) -> str:
        return f"{self.name} (index {self.index}, {self.backend_name}, {self.width}x{self.height})"


@dataclass(frozen=True)
class ScreenMap:
    name: str
    logical: QRect
    physical_left: int
    physical_top: int
    physical_width: int
    physical_height: int
    scale_x: float
    scale_y: float

    def contains_logical(self, point: QPoint) -> bool:
        return self.logical.contains(point)

    def logical_to_physical(self, point: QPoint) -> QPoint:
        x = self.physical_left + round((point.x() - self.logical.x()) * self.scale_x)
        y = self.physical_top + round((point.y() - self.logical.y()) * self.scale_y)
        return QPoint(x, y)

    def sample_size_for_logical_pixels(self, logical_size: int) -> int:
        return max(1, round(logical_size * max(self.scale_x, self.scale_y)))

    def describe(self) -> str:
        return (
            f"{self.name}: logical=({self.logical.x()},{self.logical.y()},"
            f"{self.logical.width()}x{self.logical.height()}) physical=("
            f"{self.physical_left},{self.physical_top},"
            f"{self.physical_width}x{self.physical_height}) scale=("
            f"{self.scale_x:.3f},{self.scale_y:.3f})"
        )


@dataclass(frozen=True)
class AppConfig:
    camera_index: int = 0
    camera_backend: int = cv2.CAP_DSHOW
    camera_backend_name: str = "DSHOW"
    camera_name: str = "Camera 0"
    camera_width: int = 640
    camera_height: int = 480
    camera_fps: int = 30
    sample_size: int = 32
    zoom_factor: int = 7
    lens_min_size: int = 120
    lens_max_size: int = 300
    lens_near_max_size: int = 500
    magnification_min: float = 1.0
    magnification_max: float = 2.0
    lens_margin: int = 34
    overlay_fps: int = 30
    no_hand_reset_seconds: float = 0.75
    other_reset_seconds: float = 1.2
    gesture_history: int = 7
    stable_votes: int = 4
    hand_close_threshold: float = 0.18
    hand_full_threshold: float = 0.90
    hand_near_threshold: float = 1.00
    lens_smoothing: float = 0.16
    magnification_smoothing: float = 0.16
    hand_size_smoothing: float = 0.18
    hand_size_step: float = 0.05
    gesture_model_path: Path = (
        Path(__file__).resolve().parents[2] / "public" / "models" / "gesture_recognizer.task"
    )

    @property
    def lens_size(self) -> int:
        return self.sample_size * self.zoom_factor


@dataclass
class GestureReading:
    gesture: Gesture
    confidence: float
    extended_fingers: int
    hand_size: float


class CameraWorker(QThread):
    gesture_changed = Signal(str, float, int, float)
    camera_error = Signal(str)
    preview_frame = Signal(QImage)

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config
        self._running = True

    def stop(self) -> None:
        self._running = False

    def run(self) -> None:
        if not self._config.gesture_model_path.exists():
            self.camera_error.emit(f"Missing model: {self._config.gesture_model_path}")
            return

        if self._config.camera_backend == CAMERA_BACKEND_PYGRABBER:
            self._run_with_pygrabber()
            return

        self._run_with_opencv()

    def _run_with_opencv(self) -> None:
        recognizer: vision.GestureRecognizer | None = None

        cap = cv2.VideoCapture(self._config.camera_index, self._config.camera_backend)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._config.camera_width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._config.camera_height)
        cap.set(cv2.CAP_PROP_FPS, self._config.camera_fps)

        if not cap.isOpened():
            self.camera_error.emit(
                f"Cannot open {self._config.camera_name} at index {self._config.camera_index}. "
                "Check Windows camera privacy settings or try another camera."
            )
            cap.release()
            return

        last_emit = 0.0
        last_preview_emit = 0.0
        started_at = time.monotonic()
        timestamp_ms = 0
        try:
            first_ok, first_frame = cap.read()
            if first_ok and first_frame is not None:
                self._emit_preview(cv2.cvtColor(cv2.flip(first_frame, 1), cv2.COLOR_BGR2RGB))

            options = vision.GestureRecognizerOptions(
                base_options=BaseOptions(model_asset_path=str(self._config.gesture_model_path)),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=1,
                min_hand_detection_confidence=0.65,
                min_hand_presence_confidence=0.65,
                min_tracking_confidence=0.55,
            )
            recognizer = vision.GestureRecognizer.create_from_options(options)
            while self._running:
                ok, frame = cap.read()
                if not ok:
                    now = time.monotonic()
                    if now - last_emit >= 1 / 15:
                        self.gesture_changed.emit(Gesture.NONE.value, 0.0, 0, 0.0)
                        last_emit = now
                    time.sleep(0.05)
                    continue

                frame = cv2.flip(frame, 1)
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                now = time.monotonic()
                if now - last_preview_emit >= 1 / 15:
                    self._emit_preview(rgb)
                    last_preview_emit = now

                image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                timestamp_ms = max(timestamp_ms + 1, int((time.monotonic() - started_at) * 1000))
                result = recognizer.recognize_for_video(image, timestamp_ms)
                reading = self._reading_from_result(result)

                now = time.monotonic()
                if now - last_emit >= 1 / 15:
                    self.gesture_changed.emit(
                        reading.gesture.value,
                        reading.confidence,
                        reading.extended_fingers,
                        reading.hand_size,
                    )
                    last_emit = now
        finally:
            cap.release()
            if recognizer is not None:
                recognizer.close()

    def _run_with_pygrabber(self) -> None:
        try:
            from pygrabber.dshow_graph import FilterGraph
        except Exception as exc:
            self.camera_error.emit(f"pygrabber is unavailable: {exc}")
            return

        frames: list[object] = []

        def on_frame(frame: object) -> None:
            frames[:] = [frame.copy()]

        graph = FilterGraph()
        recognizer: vision.GestureRecognizer | None = None
        try:
            graph.add_video_input_device(self._config.camera_index)
            graph.add_sample_grabber(on_frame)
            graph.add_null_render()
            graph.prepare_preview_graph()
            graph.run()

            first_frame = self._wait_for_pygrabber_frame(graph, frames, timeout_seconds=3.0)
            if first_frame is None:
                self.camera_error.emit(
                    f"Cannot read frames from {self._config.camera_name} at DirectShow index "
                    f"{self._config.camera_index}. Close other apps using the camera and try again."
                )
                return

            first_rgb = cv2.cvtColor(first_frame, cv2.COLOR_BGR2RGB)
            self._emit_preview(first_rgb)

            options = vision.GestureRecognizerOptions(
                base_options=BaseOptions(model_asset_path=str(self._config.gesture_model_path)),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=1,
                min_hand_detection_confidence=0.65,
                min_hand_presence_confidence=0.65,
                min_tracking_confidence=0.55,
            )
            recognizer = vision.GestureRecognizer.create_from_options(options)

            last_emit = 0.0
            last_preview_emit = 0.0
            started_at = time.monotonic()
            timestamp_ms = 0
            while self._running:
                graph.grab_frame()
                if not frames:
                    time.sleep(0.01)
                    continue

                frame = frames[-1]
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                now = time.monotonic()
                if now - last_preview_emit >= 1 / 15:
                    self._emit_preview(rgb)
                    last_preview_emit = now

                image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                timestamp_ms = max(timestamp_ms + 1, int((time.monotonic() - started_at) * 1000))
                result = recognizer.recognize_for_video(image, timestamp_ms)
                reading = self._reading_from_result(result)

                now = time.monotonic()
                if now - last_emit >= 1 / 15:
                    self.gesture_changed.emit(
                        reading.gesture.value,
                        reading.confidence,
                        reading.extended_fingers,
                        reading.hand_size,
                    )
                    last_emit = now
        except Exception as exc:
            self.camera_error.emit(f"Camera error for {self._config.camera_name}: {exc}")
        finally:
            try:
                graph.stop()
            except Exception:
                pass
            if recognizer is not None:
                recognizer.close()

    def _wait_for_pygrabber_frame(
        self,
        graph: object,
        frames: list[object],
        timeout_seconds: float,
    ) -> object | None:
        deadline = time.monotonic() + timeout_seconds
        while self._running and time.monotonic() < deadline:
            graph.grab_frame()
            if frames:
                return frames[-1]
            time.sleep(0.05)
        return None

    def _emit_preview(self, rgb: object) -> None:
        h, w, channels = rgb.shape
        bytes_per_line = channels * w
        preview = QImage(
            rgb.data,
            w,
            h,
            bytes_per_line,
            QImage.Format.Format_RGB888,
        ).copy()
        self.preview_frame.emit(preview)

    def _reading_from_result(self, result: vision.GestureRecognizerResult) -> GestureReading:
        if not result.gestures:
            return GestureReading(Gesture.NONE, 0.0, 0, 0.0)

        top = result.gestures[0][0]
        label = top.category_name
        score = float(top.score)
        landmarks = result.hand_landmarks[0] if result.hand_landmarks else []
        extended = _count_extended_fingers(landmarks) if landmarks else 0
        hand_size = _normalized_hand_size(landmarks) if landmarks else 0.0

        if label == "Closed_Fist":
            return GestureReading(Gesture.FIST, score, extended, hand_size)
        if label == "Open_Palm":
            return GestureReading(Gesture.OPEN, score, extended, hand_size)

        return GestureReading(Gesture.OTHER, score, extended, hand_size)


class GestureController(QWidget):
    mode_changed = Signal(str, str, float, int, int, float, float)

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config
        self._paused = False
        self._mode = OverlayMode.IDLE
        self._history: deque[Gesture] = deque(maxlen=config.gesture_history)
        self._last_seen_at = time.monotonic()
        self._last_non_other_at = time.monotonic()
        self._last_gesture = Gesture.NONE
        self._last_confidence = 0.0
        self._last_extended = 0
        self._last_hand_size = 0.0
        self._smoothed_hand_size = 0.0
        self._lens_size = config.lens_size
        self._magnification = config.magnification_min
        self._observed_hand_min = config.hand_full_threshold
        self._observed_hand_max = config.hand_close_threshold

    @property
    def mode(self) -> OverlayMode:
        return self._mode

    @Slot()
    def toggle_pause(self) -> None:
        self._paused = not self._paused
        self._history.clear()
        self._set_mode(OverlayMode.PAUSED if self._paused else OverlayMode.IDLE)

    @Slot(str, float, int, float)
    def on_gesture(
        self,
        gesture_value: str,
        confidence: float,
        extended: int,
        hand_size: float,
    ) -> None:
        if self._paused:
            self._last_gesture = Gesture(gesture_value)
            self._last_confidence = confidence
            self._last_extended = extended
            self._last_hand_size = hand_size
            self._emit()
            return

        now = time.monotonic()
        gesture = Gesture(gesture_value)
        judged_hand_size = self._judged_hand_size(hand_size) if gesture == Gesture.OPEN else hand_size
        self._last_gesture = gesture
        self._last_confidence = confidence
        self._last_extended = extended
        self._last_hand_size = judged_hand_size
        if gesture == Gesture.OPEN:
            self._update_lens(judged_hand_size)

        if gesture != Gesture.NONE:
            self._last_seen_at = now
        if gesture in (Gesture.FIST, Gesture.OPEN):
            self._last_non_other_at = now

        self._history.append(gesture)
        stable = self._stable_gesture()

        if now - self._last_seen_at > self._config.no_hand_reset_seconds:
            self._set_mode(OverlayMode.IDLE)
        elif (
            gesture == Gesture.OPEN
            and judged_hand_size < self._config.hand_close_threshold
            and self._mode in (OverlayMode.ARMED, OverlayMode.MAGNIFYING)
        ):
            logging.info(
                "Open hand below close threshold: hand_size=%.3f threshold=%.3f",
                judged_hand_size,
                self._config.hand_close_threshold,
            )
            self._set_mode(OverlayMode.IDLE)
        elif stable == Gesture.FIST:
            self._set_mode(OverlayMode.ARMED)
        elif stable == Gesture.OPEN and self._mode in (
            OverlayMode.ARMED,
            OverlayMode.MAGNIFYING,
        ):
            self._set_mode(OverlayMode.MAGNIFYING)
        elif (
            self._mode != OverlayMode.IDLE
            and now - self._last_non_other_at > self._config.other_reset_seconds
        ):
            self._set_mode(OverlayMode.IDLE)
        else:
            self._emit()

    def _judged_hand_size(self, hand_size: float) -> float:
        if hand_size <= 0:
            self._smoothed_hand_size = 0.0
            return 0.0

        if self._smoothed_hand_size <= 0:
            self._smoothed_hand_size = hand_size
        else:
            self._smoothed_hand_size += (
                (hand_size - self._smoothed_hand_size) * self._config.hand_size_smoothing
            )

        step = max(self._config.hand_size_step, 0.001)
        return round(self._smoothed_hand_size / step) * step

    def _update_lens(self, hand_size: float) -> None:
        normal_ratio = self._distance_ratio(hand_size)
        near_ratio = self._near_distance_ratio(hand_size)
        normal_lens = (
            self._config.lens_min_size
            + normal_ratio * (self._config.lens_max_size - self._config.lens_min_size)
        )
        target_lens = round(
            normal_lens
            + near_ratio * (self._config.lens_near_max_size - self._config.lens_max_size)
        )
        self._lens_size = round(
            self._lens_size
            + (target_lens - self._lens_size) * self._config.lens_smoothing
        )

        target_magnification = (
            self._config.magnification_min
            + normal_ratio * (self._config.magnification_max - self._config.magnification_min)
        )
        self._magnification = (
            self._magnification
            + (target_magnification - self._magnification) * self._config.magnification_smoothing
        )

    def _distance_ratio(self, hand_size: float) -> float:
        if hand_size <= 0:
            return 0.0

        self._observed_hand_min = min(self._observed_hand_min, hand_size)
        self._observed_hand_max = max(self._observed_hand_max, hand_size)

        low = min(self._config.hand_close_threshold, self._observed_hand_min)
        high = max(self._config.hand_full_threshold, low + 0.001)
        span = max(high - low, 0.001)
        linear = _clamp_float((hand_size - low) / span, 0.0, 1.0)
        return _smoothstep(linear)

    def _near_distance_ratio(self, hand_size: float) -> float:
        if hand_size <= 0:
            return 0.0

        low = max(self._config.hand_full_threshold, self._config.hand_close_threshold + 0.001)
        high = max(self._config.hand_near_threshold, low + 0.001)
        linear = _clamp_float((hand_size - low) / (high - low), 0.0, 1.0)
        return _smoothstep(linear)

    def _stable_gesture(self) -> Gesture | None:
        if len(self._history) < self._config.stable_votes:
            return None
        recent = list(self._history)
        for gesture in (Gesture.FIST, Gesture.OPEN, Gesture.OTHER, Gesture.NONE):
            if recent.count(gesture) >= self._config.stable_votes:
                return gesture
        return None

    def _set_mode(self, mode: OverlayMode) -> None:
        if self._mode != mode:
            logging.info("Overlay mode changed: %s -> %s", self._mode.value, mode.value)
            self._mode = mode
        self._emit()

    def _emit(self) -> None:
        self.mode_changed.emit(
            self._mode.value,
            self._last_gesture.value,
            self._last_confidence,
            self._last_extended,
            self._lens_size,
            self._magnification,
            self._last_hand_size,
        )


class OverlayWidget(QWidget):
    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config
        self._mode = OverlayMode.IDLE
        self._lens_size = config.lens_size
        self._magnification = config.magnification_min
        self._last_pixmap: QPixmap | None = None
        self._sct = mss.mss()
        self._capture_bounds = self._sct.monitors[0]
        self._screen_maps: list[ScreenMap] = []
        self._set_virtual_desktop_geometry()
        self._refresh_screen_maps()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.update)
        self._timer.start(round(1000 / self._config.overlay_fps))

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._sct.close()
        super().closeEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        hwnd = int(self.winId())
        _make_click_through(hwnd)
        _exclude_window_from_capture(hwnd)

    @Slot(str, str, float, int, int, float, float)
    def set_mode(
        self,
        mode_value: str,
        _gesture: str,
        _confidence: float,
        _extended: int,
        lens_size: int,
        magnification: float,
        _hand_size: float,
    ) -> None:
        self._mode = OverlayMode(mode_value)
        self._lens_size = max(
            self._config.lens_min_size,
            min(self._config.lens_near_max_size, lens_size),
        )
        self._magnification = _clamp_float(
            magnification,
            self._config.magnification_min,
            self._config.magnification_max,
        )
        if self._mode != OverlayMode.MAGNIFYING:
            self._last_pixmap = None
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        del event
        if self._mode in (OverlayMode.IDLE, OverlayMode.ARMED, OverlayMode.PAUSED):
            return

        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            cursor = QCursor.pos()
            local_cursor = cursor - self.geometry().topLeft()

            if self._mode == OverlayMode.MAGNIFYING:
                self._draw_lens(painter, cursor, local_cursor)
        except Exception:
            logging.exception("Overlay paint failed")
            self._mode = OverlayMode.ARMED
        finally:
            painter.end()

    def _set_virtual_desktop_geometry(self) -> None:
        screens = QGuiApplication.screens()
        if not screens:
            return
        geometry = screens[0].geometry()
        for screen in screens[1:]:
            geometry = geometry.united(screen.geometry())
        self.setGeometry(geometry)

    def _refresh_screen_maps(self) -> None:
        self._screen_maps = _build_screen_maps(QGuiApplication.screens(), self._sct.monitors[1:])
        for screen_map in self._screen_maps:
            logging.info("Screen map: %s", screen_map.describe())

    def _screen_map_for_point(self, point: QPoint) -> ScreenMap | None:
        screen = QGuiApplication.screenAt(point)
        if screen is not None:
            screen_name = screen.name()
            for screen_map in self._screen_maps:
                if screen_map.name == screen_name:
                    return screen_map

        for screen_map in self._screen_maps:
            if screen_map.contains_logical(point):
                return screen_map

        if self._screen_maps:
            return min(
                self._screen_maps,
                key=lambda screen_map: _point_distance_squared(point, screen_map.logical.center()),
            )
        return None

    def _draw_lens(self, painter: QPainter, cursor_global: QPoint, cursor_local: QPoint) -> None:
        lens_size = self._display_lens_size()
        source_logical_size = max(12, round(lens_size / max(self._magnification, 0.1)))
        pixmap = self._capture_cursor_area(cursor_global, lens_size, source_logical_size)
        if pixmap is None:
            return

        lens_rect = self._lens_rect(cursor_local, lens_size, source_logical_size)
        shadow_rect = lens_rect.adjusted(-5, -5, 5, 5)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 90))
        painter.drawRoundedRect(shadow_rect, 10, 10)

        painter.drawPixmap(lens_rect, pixmap)

        painter.setPen(QPen(QColor(255, 255, 255, 240), 3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(lens_rect.adjusted(1, 1, -1, -1), 8, 8)

        painter.setPen(QPen(QColor(39, 211, 238, 210), 1))
        cx = lens_rect.center().x()
        cy = lens_rect.center().y()
        painter.drawLine(cx - 8, cy, cx + 8, cy)
        painter.drawLine(cx, cy - 8, cx, cy + 8)

    def _display_lens_size(self) -> int:
        available = max(32, min(self.width(), self.height()) - 16)
        return max(32, min(self._lens_size, available))

    def _lens_rect(self, cursor: QPoint, lens_size: int, source_logical_size: int) -> QRect:
        margin = max(self._config.lens_margin, source_logical_size // 2 + 16)
        x = cursor.x() + margin
        y = cursor.y() + margin

        if x + lens_size + 12 > self.width():
            x = cursor.x() - lens_size - margin
        if y + lens_size + 12 > self.height():
            y = cursor.y() - lens_size - margin

        x = max(8, min(x, self.width() - lens_size - 8))
        y = max(8, min(y, self.height() - lens_size - 8))
        return QRect(x, y, lens_size, lens_size)

    def _capture_cursor_area(
        self,
        cursor: QPoint,
        lens_size: int,
        source_logical_size: int,
    ) -> QPixmap | None:
        screen_map = self._screen_map_for_point(cursor)
        if screen_map is None:
            return self._last_pixmap

        physical_cursor = screen_map.logical_to_physical(cursor)
        bounds = self._capture_bounds
        size = screen_map.sample_size_for_logical_pixels(source_logical_size)
        size = min(size, bounds["width"], bounds["height"])
        half = size // 2
        left = _clamp(
            physical_cursor.x() - half,
            bounds["left"],
            bounds["left"] + bounds["width"] - size,
        )
        top = _clamp(
            physical_cursor.y() - half,
            bounds["top"],
            bounds["top"] + bounds["height"] - size,
        )
        region = {"left": int(left), "top": int(top), "width": size, "height": size}

        try:
            shot = self._sct.grab(region)
        except Exception:
            return self._last_pixmap

        image = QImage(shot.bgra, shot.width, shot.height, QImage.Format.Format_RGB32).copy()
        pixmap = QPixmap.fromImage(image).scaled(
            lens_size,
            lens_size,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        self._last_pixmap = pixmap
        return pixmap


class FullscreenZoomController(QWidget):
    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config
        self._mode = OverlayMode.IDLE
        self._target_zoom = 1.0
        self._current_zoom = 1.0
        self._available = False
        self._mag = None
        self._last_apply_error_at = 0.0
        self._init_magnification_api()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(round(1000 / self._config.overlay_fps))

    def shutdown(self) -> None:
        self._timer.stop()
        self._reset_zoom()
        if self._available and self._mag is not None:
            try:
                self._mag.MagUninitialize()
            except Exception:
                logging.exception("Failed to uninitialize Magnification API")
        self._available = False

    @Slot(str, str, float, int, int, float, float)
    def set_mode(
        self,
        mode_value: str,
        _gesture: str,
        _confidence: float,
        _extended: int,
        _lens_size: int,
        magnification: float,
        _hand_size: float,
    ) -> None:
        self._mode = OverlayMode(mode_value)
        if self._mode == OverlayMode.MAGNIFYING:
            self._target_zoom = _clamp_float(
                magnification,
                self._config.magnification_min,
                self._config.magnification_max,
            )
        else:
            self._target_zoom = 1.0

    def _init_magnification_api(self) -> None:
        if sys.platform != "win32":
            logging.warning("Fullscreen zoom is only available on Windows")
            return

        try:
            self._mag = ctypes.WinDLL("Magnification.dll", use_last_error=True)
            self._mag.MagInitialize.argtypes = []
            self._mag.MagInitialize.restype = ctypes.c_bool
            self._mag.MagUninitialize.argtypes = []
            self._mag.MagUninitialize.restype = ctypes.c_bool
            self._mag.MagSetFullscreenTransform.argtypes = [
                ctypes.c_float,
                ctypes.c_int,
                ctypes.c_int,
            ]
            self._mag.MagSetFullscreenTransform.restype = ctypes.c_bool
        except Exception:
            logging.exception("Failed to load Windows Magnification API")
            return

        ctypes.set_last_error(0)
        if not self._mag.MagInitialize():
            logging.warning(
                "Failed to initialize Windows Magnification API; error=%s",
                ctypes.get_last_error(),
            )
            return

        self._available = True
        logging.info("Windows Magnification API initialized for fullscreen zoom")

    def _tick(self) -> None:
        if not self._available or self._mag is None:
            return

        delta = self._target_zoom - self._current_zoom
        if abs(delta) < 0.005:
            self._current_zoom = self._target_zoom
        else:
            self._current_zoom += delta * self._config.magnification_smoothing

        if self._current_zoom <= 1.005:
            self._apply_zoom(1.0, 0, 0)
            return

        x_offset, y_offset = _fullscreen_zoom_offsets(self._current_zoom)
        self._apply_zoom(self._current_zoom, x_offset, y_offset)

    def _reset_zoom(self) -> None:
        self._current_zoom = 1.0
        self._target_zoom = 1.0
        if self._available:
            self._apply_zoom(1.0, 0, 0)

    def _apply_zoom(self, zoom: float, x_offset: int, y_offset: int) -> None:
        if self._mag is None:
            return

        if self._mag.MagSetFullscreenTransform(
            ctypes.c_float(zoom),
            int(x_offset),
            int(y_offset),
        ):
            return

        now = time.monotonic()
        if now - self._last_apply_error_at > 5.0:
            self._last_apply_error_at = now
            logging.warning(
                "Failed to apply fullscreen zoom %.2fx offset=(%s,%s); error=%s",
                zoom,
                x_offset,
                y_offset,
                ctypes.get_last_error(),
            )


class ControlPanel(QWidget):
    quit_requested = Signal()
    pause_requested = Signal()

    def __init__(
        self,
        selected_camera: CameraDevice,
        cameras: list[CameraDevice],
        system_camera_names: list[str],
    ) -> None:
        super().__init__()
        self.setWindowTitle("ZoomIn Tool")
        self.setMinimumWidth(440)

        self._mode_label = QLabel("Status: idle")
        self._gesture_label = QLabel("Gesture: none")
        self._camera_label = QLabel(f"Camera: {selected_camera.label}")
        self._camera_label.setWordWrap(True)
        self._camera_scan_label = QLabel(
            _format_camera_scan_summary(cameras, selected_camera, system_camera_names)
        )
        self._camera_scan_label.setWordWrap(True)
        self._detail_label = QLabel("Fist: arm. Open palm after fist: zoom the full screen.")
        self._detail_label.setWordWrap(True)
        self._preview_label = QLabel("Waiting for camera...")
        self._preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_label.setMinimumSize(400, 300)
        self._preview_label.setStyleSheet(
            "background-color: #101418; color: #c8d0d8; border: 1px solid #2c333a;"
        )

        self._pause_button = QPushButton("Pause")
        quit_button = QPushButton("Quit")

        buttons = QHBoxLayout()
        buttons.addWidget(self._pause_button)
        buttons.addWidget(quit_button)

        layout = QVBoxLayout()
        layout.addWidget(self._preview_label)
        layout.addWidget(self._camera_label)
        layout.addWidget(self._camera_scan_label)
        layout.addWidget(self._mode_label)
        layout.addWidget(self._gesture_label)
        layout.addWidget(self._detail_label)
        layout.addLayout(buttons)
        self.setLayout(layout)

        self._pause_button.clicked.connect(self.pause_requested.emit)
        quit_button.clicked.connect(self.quit_requested.emit)

    @Slot(QImage)
    def update_preview(self, image: QImage) -> None:
        pixmap = QPixmap.fromImage(image).scaled(
            self._preview_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._preview_label.setPixmap(pixmap)

    @Slot(str, str, float, int, int, float, float)
    def update_status(
        self,
        mode: str,
        gesture: str,
        confidence: float,
        extended: int,
        lens_size: int,
        magnification: float,
        hand_size: float,
    ) -> None:
        self._mode_label.setText(f"Status: {mode}")
        self._gesture_label.setText(
            f"Gesture: {gesture}  confidence: {confidence:.2f}  "
            f"extended fingers: {extended}  hand: {hand_size:.2f}  "
            f"screen zoom: {magnification:.2f}x"
        )
        self._pause_button.setText("Resume" if mode == OverlayMode.PAUSED.value else "Pause")

    @Slot(str)
    def show_error(self, message: str) -> None:
        self._mode_label.setText("Status: camera error")
        self._detail_label.setText(message)
        self.show()
        self.raise_()
        self.activateWindow()


class TrayController:
    def __init__(self, app: QApplication, panel: ControlPanel) -> None:
        self._app = app
        self._panel = panel
        self._tray = QSystemTrayIcon(QIcon.fromTheme("zoom-in"), app)
        if self._tray.icon().isNull():
            self._tray.setIcon(app.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))

        menu = QMenu()
        show_action = QAction("Show Control Panel", menu)
        quit_action = QAction("Quit", menu)
        menu.addAction(show_action)
        menu.addSeparator()
        menu.addAction(quit_action)

        show_action.triggered.connect(self._show_panel)
        quit_action.triggered.connect(app.quit)
        self._tray.activated.connect(self._on_activated)
        self._tray.setContextMenu(menu)
        self._tray.setToolTip("ZoomIn Tool")
        self._tray.show()

    @Slot(str, str, float, int, int, float, float)
    def update_status(
        self,
        mode: str,
        gesture: str,
        confidence: float,
        extended: int,
        lens_size: int,
        magnification: float,
        hand_size: float,
    ) -> None:
        del confidence, extended, lens_size, magnification, hand_size
        self._tray.setToolTip(f"ZoomIn Tool - {mode} ({gesture})")

    def _show_panel(self) -> None:
        self._panel.show()
        self._panel.raise_()
        self._panel.activateWindow()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._show_panel()


def _count_extended_fingers(landmarks: Iterable[object]) -> int:
    points = list(landmarks)
    wrist = points[0]
    extended = 0

    finger_pairs = ((8, 6), (12, 10), (16, 14), (20, 18))
    for tip_idx, pip_idx in finger_pairs:
        tip = points[tip_idx]
        pip = points[pip_idx]
        if _distance(wrist, tip) > _distance(wrist, pip) * 1.10 and tip.y < pip.y + 0.04:
            extended += 1

    thumb_tip = points[4]
    thumb_ip = points[3]
    index_mcp = points[5]
    pinky_mcp = points[17]
    palm_width = max(_distance(index_mcp, pinky_mcp), 0.001)
    thumb_spread = _distance(thumb_tip, index_mcp) / palm_width
    if thumb_spread > 0.72 and _distance(wrist, thumb_tip) > _distance(wrist, thumb_ip) * 1.05:
        extended += 1

    return extended


def _normalized_hand_size(landmarks: Iterable[object]) -> float:
    points = list(landmarks)
    if not points:
        return 0.0

    xs = [point.x for point in points]
    ys = [point.y for point in points]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def _distance(a: object, b: object) -> float:
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


def _clamp(value: int, minimum: int, maximum: int) -> int:
    if maximum < minimum:
        return minimum
    return max(minimum, min(maximum, value))


def _clamp_float(value: float, minimum: float, maximum: float) -> float:
    if maximum < minimum:
        return minimum
    return max(minimum, min(maximum, value))


def _smoothstep(value: float) -> float:
    clamped = _clamp_float(value, 0.0, 1.0)
    return clamped * clamped * (3.0 - 2.0 * clamped)


def _point_distance_squared(a: QPoint, b: QPoint) -> int:
    return (a.x() - b.x()) ** 2 + (a.y() - b.y()) ** 2


class _WinPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _fullscreen_zoom_offsets(zoom: float) -> tuple[int, int]:
    if sys.platform != "win32" or zoom <= 1.005:
        return 0, 0

    user32 = ctypes.windll.user32
    sm_xvirtualscreen = 76
    sm_yvirtualscreen = 77
    sm_cxvirtualscreen = 78
    sm_cyvirtualscreen = 79

    left = int(user32.GetSystemMetrics(sm_xvirtualscreen))
    top = int(user32.GetSystemMetrics(sm_yvirtualscreen))
    width = max(1, int(user32.GetSystemMetrics(sm_cxvirtualscreen)))
    height = max(1, int(user32.GetSystemMetrics(sm_cyvirtualscreen)))

    point = _WinPoint()
    if not user32.GetCursorPos(ctypes.byref(point)):
        point.x = left + width // 2
        point.y = top + height // 2

    source_width = max(1, round(width / zoom))
    source_height = max(1, round(height / zoom))
    x_offset = _clamp(round(point.x - source_width / 2), left, left + width - source_width)
    y_offset = _clamp(round(point.y - source_height / 2), top, top + height - source_height)
    return x_offset, y_offset


def _build_screen_maps(screens: list[object], monitors: list[dict[str, int]]) -> list[ScreenMap]:
    available = [(index, monitor) for index, monitor in enumerate(monitors)]
    screen_maps: list[ScreenMap] = []

    for screen in screens:
        logical = screen.geometry()
        dpr = max(float(screen.devicePixelRatio()), 0.001)
        expected_width = logical.width() * dpr
        expected_height = logical.height() * dpr

        best: tuple[int, dict[str, int]] | None = None
        best_score = float("inf")
        for candidate in available:
            _index, monitor = candidate
            size_score = abs(monitor["width"] - expected_width) + abs(monitor["height"] - expected_height)
            position_score = 0.02 * (
                abs(monitor["left"] - logical.x() * dpr)
                + abs(monitor["top"] - logical.y() * dpr)
            )
            score = size_score + position_score
            if score < best_score:
                best = candidate
                best_score = score

        if best is None:
            physical_left = round(logical.x() * dpr)
            physical_top = round(logical.y() * dpr)
            physical_width = round(logical.width() * dpr)
            physical_height = round(logical.height() * dpr)
        else:
            available.remove(best)
            monitor = best[1]
            physical_left = int(monitor["left"])
            physical_top = int(monitor["top"])
            physical_width = int(monitor["width"])
            physical_height = int(monitor["height"])

        scale_x = physical_width / max(logical.width(), 1)
        scale_y = physical_height / max(logical.height(), 1)
        screen_maps.append(
            ScreenMap(
                name=screen.name(),
                logical=logical,
                physical_left=physical_left,
                physical_top=physical_top,
                physical_width=physical_width,
                physical_height=physical_height,
                scale_x=scale_x,
                scale_y=scale_y,
            )
        )

    return screen_maps


def enable_per_monitor_dpi_awareness() -> None:
    if sys.platform != "win32":
        return

    try:
        # PROCESS_PER_MONITOR_DPI_AWARE. This must run before QApplication is created.
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass

    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _make_click_through(hwnd: int) -> None:
    if sys.platform != "win32" or hwnd == 0:
        return

    user32 = ctypes.windll.user32
    gwl_exstyle = -20
    ws_ex_transparent = 0x00000020
    ws_ex_layered = 0x00080000
    ws_ex_toolwindow = 0x00000080
    ws_ex_noactivate = 0x08000000

    get_window_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    set_window_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)

    style = get_window_long(hwnd, gwl_exstyle)
    style |= ws_ex_transparent | ws_ex_layered | ws_ex_toolwindow | ws_ex_noactivate
    set_window_long(hwnd, gwl_exstyle, style)


def _exclude_window_from_capture(hwnd: int) -> None:
    if sys.platform != "win32" or hwnd == 0:
        return

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_window_display_affinity = user32.SetWindowDisplayAffinity
        set_window_display_affinity.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        set_window_display_affinity.restype = ctypes.c_bool
    except Exception:
        logging.exception("SetWindowDisplayAffinity is not available")
        return

    wda_exclude_from_capture = 0x00000011
    ctypes.set_last_error(0)
    if set_window_display_affinity(hwnd, wda_exclude_from_capture):
        logging.info("Overlay window excluded from screen capture")
        return

    first_error = ctypes.get_last_error()
    wda_monitor = 0x00000001
    ctypes.set_last_error(0)
    if set_window_display_affinity(hwnd, wda_monitor):
        logging.warning(
            "Overlay capture exclusion fell back to monitor-only affinity; first_error=%s",
            first_error,
        )
        return

    logging.warning(
        "Failed to exclude overlay window from capture; first_error=%s fallback_error=%s",
        first_error,
        ctypes.get_last_error(),
    )


def scan_cameras(
    max_index: int = 8,
    device_names: list[str] | None = None,
) -> list[CameraDevice]:
    if device_names is None:
        device_names = _windows_camera_names()

    cameras = _scan_cameras_with_pygrabber(device_names, max_index)
    if cameras:
        return cameras

    for backend_name, backend in (("DSHOW", cv2.CAP_DSHOW), ("MSMF", cv2.CAP_MSMF)):
        cameras.extend(_scan_cameras_for_backend(backend, backend_name, device_names, max_index))

    return _dedupe_cameras(cameras)


def _scan_cameras_with_pygrabber(
    device_names: list[str],
    max_index: int,
) -> list[CameraDevice]:
    if sys.platform != "win32":
        return []

    try:
        from pygrabber.dshow_graph import FilterGraph
    except Exception:
        return []

    try:
        graph = FilterGraph()
        directshow_names = [
            str(name).strip()
            for name in graph.get_input_devices()
            if str(name).strip() and not _is_ignored_camera_name(str(name))
        ]
    except Exception:
        directshow_names = []

    names = directshow_names or device_names
    cameras: list[CameraDevice] = []
    for index, name in enumerate(names[:max_index]):
        frame = _grab_pygrabber_test_frame(index)
        if frame is None:
            continue
        height, width = frame.shape[:2]
        cameras.append(
            CameraDevice(
                index=index,
                backend=CAMERA_BACKEND_PYGRABBER,
                backend_name="DirectShow",
                name=name,
                width=width,
                height=height,
                external_score=_external_camera_score(index, name),
            )
        )

    return cameras


def _grab_pygrabber_test_frame(index: int) -> object | None:
    try:
        from pygrabber.dshow_graph import FilterGraph
    except Exception:
        return None

    frames: list[object] = []

    def on_frame(frame: object) -> None:
        if frame is not None and not frames:
            frames.append(frame.copy())

    graph = FilterGraph()
    try:
        graph.add_video_input_device(index)
        graph.add_sample_grabber(on_frame)
        graph.add_null_render()
        graph.prepare_preview_graph()
        graph.run()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not frames:
            graph.grab_frame()
            time.sleep(0.04)
    except Exception:
        return None
    finally:
        try:
            graph.stop()
        except Exception:
            pass

    return frames[0] if frames else None


def choose_camera(cameras: list[CameraDevice], explicit_index: int | None) -> CameraDevice:
    if explicit_index is not None:
        for camera in cameras:
            if camera.index == explicit_index:
                return camera
        return CameraDevice(
            index=explicit_index,
            backend=cv2.CAP_DSHOW,
            backend_name="DSHOW",
            name=f"Camera {explicit_index}",
            width=0,
            height=0,
            external_score=0.0,
        )

    if not cameras:
        return CameraDevice(
            index=0,
            backend=cv2.CAP_DSHOW,
            backend_name="DSHOW",
            name="Camera 0",
            width=0,
            height=0,
            external_score=0.0,
        )

    return max(cameras, key=lambda camera: (camera.external_score, camera.index))


def _scan_cameras_for_backend(
    backend: int,
    backend_name: str,
    device_names: list[str],
    max_index: int,
) -> list[CameraDevice]:
    cameras: list[CameraDevice] = []

    for index in range(max_index):
        cap = cv2.VideoCapture(index, backend)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        time.sleep(0.2)

        opened = cap.isOpened()
        ok = False
        frame = None
        if opened:
            for _ in range(8):
                ok, frame = cap.read()
                if ok and frame is not None:
                    break
                time.sleep(0.06)
        cap.release()

        if not opened or not ok or frame is None:
            continue

        height, width = frame.shape[:2]
        name = device_names[index] if index < len(device_names) else f"Camera {index}"
        cameras.append(
            CameraDevice(
                index=index,
                backend=backend,
                backend_name=backend_name,
                name=name,
                width=width,
                height=height,
                external_score=_external_camera_score(index, name),
            )
        )

    return cameras


def _dedupe_cameras(cameras: list[CameraDevice]) -> list[CameraDevice]:
    by_index: dict[int, CameraDevice] = {}
    backend_rank = {"DSHOW": 2, "MSMF": 1}

    for camera in cameras:
        existing = by_index.get(camera.index)
        if existing is None:
            by_index[camera.index] = camera
            continue

        existing_rank = backend_rank.get(existing.backend_name, 0)
        current_rank = backend_rank.get(camera.backend_name, 0)
        if current_rank > existing_rank:
            by_index[camera.index] = camera

    return [by_index[index] for index in sorted(by_index)]


def _windows_camera_names() -> list[str]:
    if sys.platform != "win32":
        return []

    try:
        from pygrabber.dshow_graph import FilterGraph

        names = [
            str(name).strip()
            for name in FilterGraph().get_input_devices()
            if str(name).strip() and not _is_ignored_camera_name(str(name))
        ]
        if names:
            return names
    except Exception:
        pass

    command = """
$items = Get-CimInstance Win32_PnPEntity |
  Where-Object {
    ($_.PNPClass -in @('Camera','Image')) -or
    ($_.Name -match '(?i)camera|webcam|usb video')
  } |
  Select-Object Name, PNPClass, PNPDeviceID
$items | ConvertTo-Json -Compress
""".strip()

    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            check=False,
            text=True,
            timeout=3,
        )
    except Exception:
        return []

    output = result.stdout.strip()
    if result.returncode != 0 or not output:
        return []

    try:
        parsed = json.loads(output)
    except json.JSONDecodeError:
        return []

    items = parsed if isinstance(parsed, list) else [parsed]
    names: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        pnp_class = str(item.get("PNPClass") or "").strip()
        if not name or _is_ignored_camera_name(name):
            continue
        if pnp_class not in {"Camera", "Image"} and not _looks_like_camera_name(name):
            continue
        names.append(name)

    return names


def _looks_like_camera_name(name: str) -> bool:
    lowered = name.lower()
    return any(token in lowered for token in ("camera", "webcam", "usb video"))


def _is_ignored_camera_name(name: str) -> bool:
    lowered = name.lower()
    ignored_tokens = (
        "dfu",
        "ir camera",
        "infrared",
        "studio effects",
        "effects camera",
        "software component",
        "virtual",
    )
    return any(token in lowered for token in ignored_tokens)


def _external_camera_score(index: int, name: str) -> float:
    lowered = name.lower()
    score = index * 0.1

    external_tokens = (
        "usb2",
        "usb 2",
        "usb3",
        "usb 3",
        "usb camera",
        "usb webcam",
        "usb video",
        "pc camera",
        "uvc camera",
        "capture",
        "cam link",
        "logitech",
        "brio",
        "c920",
        "c922",
        "elgato",
        "razer",
        "obsbot",
        "anker",
        "aver",
    )
    built_in_tokens = (
        "integrated",
        "internal",
        "built-in",
        "builtin",
        "facetime",
        "truevision",
        "asus fhd webcam",
        "ir camera",
        "studio effects",
    )

    if any(token in lowered for token in external_tokens):
        score += 20
    if any(token in lowered for token in built_in_tokens):
        score -= 20

    return score


def _format_camera_scan_summary(
    cameras: list[CameraDevice],
    selected_camera: CameraDevice,
    system_camera_names: list[str],
) -> str:
    system_summary = (
        "System cameras: " + ", ".join(system_camera_names)
        if system_camera_names
        else "System cameras: none listed"
    )

    if not cameras:
        return f"{system_summary}. Readable cameras: none."

    labels = []
    for camera in cameras:
        prefix = "selected" if camera.index == selected_camera.index else "available"
        labels.append(f"{prefix}: {camera.label}")
    return f"{system_summary}. Readable cameras: " + " | ".join(labels)


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    parser = argparse.ArgumentParser(description="Gesture-controlled fullscreen zoom.")
    parser.add_argument("--camera-index", type=int, default=None)
    parser.add_argument("--camera-scan-limit", type=int, default=8)
    parser.add_argument("--self-test-ms", type=int, default=0)
    parser.add_argument("--debug-force-magnifier-ms", type=int, default=0)
    parser.add_argument("--debug-force-zoom-ms", type=int, default=0)
    parser.add_argument("--lens-min-size", type=int, default=AppConfig.lens_min_size)
    parser.add_argument("--lens-max-size", type=int, default=AppConfig.lens_max_size)
    parser.add_argument("--lens-near-max-size", type=int, default=AppConfig.lens_near_max_size)
    parser.add_argument("--magnification-min", type=float, default=AppConfig.magnification_min)
    parser.add_argument("--magnification-max", type=float, default=AppConfig.magnification_max)
    parser.add_argument("--hand-close-threshold", type=float, default=AppConfig.hand_close_threshold)
    parser.add_argument("--hand-full-threshold", type=float, default=AppConfig.hand_full_threshold)
    parser.add_argument("--hand-near-threshold", type=float, default=AppConfig.hand_near_threshold)
    parser.add_argument("--lens-smoothing", type=float, default=AppConfig.lens_smoothing)
    parser.add_argument(
        "--magnification-smoothing",
        type=float,
        default=AppConfig.magnification_smoothing,
    )
    parser.add_argument("--hand-size-smoothing", type=float, default=AppConfig.hand_size_smoothing)
    parser.add_argument("--hand-size-step", type=float, default=AppConfig.hand_size_step)
    args = parser.parse_args(argv)

    system_camera_names = _windows_camera_names()
    cameras = scan_cameras(max_index=args.camera_scan_limit, device_names=system_camera_names)
    selected_camera = choose_camera(cameras, args.camera_index)
    logging.info("Log file: %s", LOG_PATH)
    logging.info(
        "Camera scan system=%s selected=%s",
        system_camera_names,
        selected_camera.label,
    )
    print("Camera scan:")
    print("  system cameras:", ", ".join(system_camera_names) if system_camera_names else "none")
    for camera in cameras:
        marker = "*" if camera.index == selected_camera.index else "-"
        print(f"  {marker} {camera.label}")
    if not cameras:
        print("  no readable cameras found")

    config = AppConfig(
        camera_index=selected_camera.index,
        camera_backend=selected_camera.backend,
        camera_backend_name=selected_camera.backend_name,
        camera_name=selected_camera.name,
        lens_min_size=args.lens_min_size,
        lens_max_size=args.lens_max_size,
        lens_near_max_size=args.lens_near_max_size,
        magnification_min=args.magnification_min,
        magnification_max=args.magnification_max,
        hand_close_threshold=args.hand_close_threshold,
        hand_full_threshold=args.hand_full_threshold,
        hand_near_threshold=args.hand_near_threshold,
        lens_smoothing=args.lens_smoothing,
        magnification_smoothing=args.magnification_smoothing,
        hand_size_smoothing=args.hand_size_smoothing,
        hand_size_step=args.hand_size_step,
    )
    logging.info(
        (
            "Zoom config lens_min=%s lens_max=%s lens_near_max=%s fullscreen_zoom=%.2f..%.2f "
            "close_threshold=%.3f full_threshold=%.3f near_threshold=%.3f "
            "smoothing(lens=%.2f, zoom=%.2f, hand=%.2f) hand_step=%.3f"
        ),
        config.lens_min_size,
        config.lens_max_size,
        config.lens_near_max_size,
        config.magnification_min,
        config.magnification_max,
        config.hand_close_threshold,
        config.hand_full_threshold,
        config.hand_near_threshold,
        config.lens_smoothing,
        config.magnification_smoothing,
        config.hand_size_smoothing,
        config.hand_size_step,
    )
    enable_per_monitor_dpi_awareness()
    try:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:
        logging.exception("Failed to set high DPI scale factor rounding policy")
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)

    fullscreen_zoom = FullscreenZoomController(config)
    controller = GestureController(config)
    panel = ControlPanel(selected_camera, cameras, system_camera_names)
    tray = TrayController(app, panel)
    worker = CameraWorker(config)

    controller.mode_changed.connect(fullscreen_zoom.set_mode)
    controller.mode_changed.connect(panel.update_status)
    controller.mode_changed.connect(tray.update_status)
    worker.gesture_changed.connect(controller.on_gesture)
    worker.camera_error.connect(panel.show_error)
    worker.preview_frame.connect(panel.update_preview)
    panel.pause_requested.connect(controller.toggle_pause)
    panel.quit_requested.connect(app.quit)

    def shutdown() -> None:
        worker.stop()
        worker.wait(5000)
        fullscreen_zoom.shutdown()

    app.aboutToQuit.connect(shutdown)
    panel.show()
    worker.start()
    debug_force_zoom_ms = max(args.debug_force_magnifier_ms, args.debug_force_zoom_ms)
    if debug_force_zoom_ms > 0:
        QTimer.singleShot(
            debug_force_zoom_ms,
            lambda: fullscreen_zoom.set_mode(
                OverlayMode.MAGNIFYING.value,
                Gesture.OPEN.value,
                1.0,
                5,
                config.lens_near_max_size,
                config.magnification_max,
                config.hand_near_threshold,
            ),
        )
    if args.self_test_ms > 0:
        QTimer.singleShot(args.self_test_ms, app.quit)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
