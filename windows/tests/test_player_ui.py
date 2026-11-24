"""Regression tests for slider seeking and non-blocking player close."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QThreadPool, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from kinoki import ui  # noqa: E402
from kinoki.cast import CastHost  # noqa: E402
from kinoki.storage import State  # noqa: E402


class FakePlayer(QObject):
    timeChanged = Signal(int)
    lengthChanged = Signal(int)
    playingChanged = Signal(bool)
    ended = Signal()
    failed = Signal(str)

    def __init__(self, parent=None):  # noqa: ANN001
        super().__init__(parent)
        self.seek_calls: list[int] = []
        self.stop_calls = 0
        self.position = 0
        self.url = ""

    def attach_window(self, widget) -> None:  # noqa: ANN001
        pass

    def detach_window(self) -> None:
        pass

    def play(self, url: str, start_ms: int = 0) -> None:
        self.url = url
        self.position = start_ms

    def stop(self) -> None:
        self.stop_calls += 1
        self.url = ""

    def position_ms(self) -> int:
        return self.position

    def length_ms(self) -> int:
        return 100_000

    def seek_ms(self, position_ms: int) -> bool:
        self.seek_calls.append(position_ms)
        self.position = position_ms
        return True

    def is_playing(self) -> bool:
        return False

    def set_paused(self, paused: bool) -> None:  # noqa: ARG002
        pass

    def set_volume(self, percent: int) -> None:  # noqa: ARG002
        pass

    def shutdown(self) -> None:
        pass


class _MainStub:
    def mark_episode_watched(self, url: str) -> None:  # noqa: ARG002
        pass


class PlayerWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls._real_player = ui.VlcPlayer
        ui.VlcPlayer = FakePlayer

    @classmethod
    def tearDownClass(cls):
        ui.VlcPlayer = cls._real_player

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.state = State(Path(self.folder.name) / "state.json")
        self.window = ui.PlayerWindow(self.state, CastHost("Test PC"), _MainStub())
        self.window.duration_ms = 100_000
        self.window.seek_slider.setEnabled(True)

    def tearDown(self):
        self.window.shutdown()
        QThreadPool.globalInstance().waitForDone()
        self.window.deleteLater()
        self.app.processEvents()
        self.folder.cleanup()

    def test_click_on_slider_seeks(self):
        self.window.seek_slider.setValue(500)
        self.assertEqual(self.window.player.seek_calls, [50_000])
        self.assertEqual(self.window.time_label.text(), "0:50 / 1:40")

    def test_drag_seeks_on_release(self):
        self.window.seek_slider.sliderPressed.emit()
        self.window.seek_slider.setValue(750)
        self.assertEqual(self.window.player.seek_calls, [])
        self.window.seek_slider.sliderReleased.emit()
        self.assertEqual(self.window.player.seek_calls, [75_000])

    def test_stale_time_event_does_not_snap_handle_back(self):
        self.window._perform_seek(50_000)
        self.assertEqual(self.window.seek_slider.value(), 500)
        self.window._on_time(1_000)
        self.assertEqual(self.window.seek_slider.value(), 500)

    def test_x_hides_window_without_blocking_on_vlc(self):
        self.window.show()
        started = time.monotonic()
        self.window.close()
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.5)
        self.assertFalse(self.window.isVisible())
        self.assertGreaterEqual(self.window.player.stop_calls, 0)
        self.window._player_pool.waitForDone()
        self.assertEqual(self.window.player.stop_calls, 1)


if __name__ == "__main__":
    unittest.main()
