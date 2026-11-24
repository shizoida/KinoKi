"""VLC-backed video player used by the Windows client.

VLC handles the HLS (.m3u8) streams the site serves, just as ExoPlayer does on
Android.  libvlc callbacks arrive on its own threads; Qt signals deliver them
to the GUI thread.  Callbacks only read values from the event itself — libvlc
is not reentrant, so calling back into it from a callback can deadlock or crash.
"""

from __future__ import annotations

import vlc
from PySide6.QtCore import QObject, Signal


class VlcPlayer(QObject):
    timeChanged = Signal(int)
    lengthChanged = Signal(int)
    playingChanged = Signal(bool)
    ended = Signal()
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._instance = vlc.Instance(
            "--quiet",
            "--verbose=0",
            "--no-video-title-show",
            "--no-one-instance",
            "--no-qt-privacy-ask",
            "--network-caching=1000",
        )
        self._player = self._instance.media_player_new()
        self._manager = self._player.event_manager()
        self._url = ""
        # Keep the callback objects alive for as long as libvlc knows about them.
        self._events: list[tuple] = []
        self._callbacks: list = []
        self._shutdown = False

        events = (
            (vlc.EventType.MediaPlayerTimeChanged, self._on_time),
            (vlc.EventType.MediaPlayerLengthChanged, self._on_length),
            (vlc.EventType.MediaPlayerEndReached, self._on_end),
            (vlc.EventType.MediaPlayerEncounteredError, self._on_error),
            (vlc.EventType.MediaPlayerPlaying, self._on_playing),
            (vlc.EventType.MediaPlayerPaused, self._on_paused),
        )
        for event, callback in events:
            self._manager.event_attach(event, callback)
            self._events.append((event, callback))
            self._callbacks.append(callback)

    def attach_window(self, widget) -> None:
        """Embeds video output into a native Win32 window handle."""
        if self._player is not None:
            self._player.set_hwnd(int(widget.winId()))

    def detach_window(self) -> None:
        """Releases the video widget's HWND before the widget can be hidden."""
        if self._player is not None:
            try:
                self._player.set_hwnd(0)
            except Exception:
                pass

    def play(self, url: str, start_ms: int = 0) -> None:
        if self._player is None:
            return
        self._url = url
        media = self._instance.media_new(url)
        if start_ms > 0:
            media.add_option(f":start-time={start_ms / 1000:.3f}")
        self._player.set_media(media)
        self._player.play()

    def stop(self) -> None:
        """Safe to call from a worker thread; the GUI never waits for libvlc."""
        if self._player is not None:
            self._player.stop()
        self._url = ""

    @property
    def url(self) -> str:
        return self._url

    def is_playing(self) -> bool:
        return bool(self._player is not None and self._player.is_playing())

    def set_paused(self, paused: bool) -> None:
        if self._player is not None:
            self._player.set_pause(paused)

    def seek_ms(self, position_ms: int) -> bool:
        if self._player is None:
            return False
        target = max(0, int(position_ms))
        # For HLS VOD, set_position is reliable across repeated seeks; set_time
        # can be accepted once and then snapped back by the demuxer.
        length = self.length_ms()
        if length > 0:
            self._player.set_position(min(1.0, target / length))
            return True
        return self._player.set_time(target) >= 0

    def position_ms(self) -> int:
        try:
            return max(0, int(self._player.get_time())) if self._player is not None else 0
        except Exception:
            return 0

    def length_ms(self) -> int:
        try:
            return max(0, int(self._player.get_length())) if self._player is not None else 0
        except Exception:
            return 0

    def set_volume(self, percent: int) -> None:
        if self._player is not None:
            self._player.audio_set_volume(int(max(0, min(200, percent))))

    def volume(self) -> int:
        try:
            return int(self._player.audio_get_volume()) if self._player is not None else 100
        except Exception:
            return 100

    def shutdown(self) -> None:
        """Detach libvlc callbacks and free the player before Qt destroys widgets."""
        if self._shutdown:
            return
        self._shutdown = True
        for event, _ in self._events:
            try:
                self._manager.event_detach(event)
            except Exception:
                pass
        self._events.clear()
        self._callbacks.clear()
        self.stop()
        if self._player is not None:
            try:
                self._player.set_hwnd(0)
            except Exception:
                pass
            try:
                self._player.release()
            except Exception:
                pass
            self._player = None

    # ---- libvlc callbacks ----------------------------------------------------------------------------------------

    def _on_time(self, event) -> None:  # noqa: ANN001
        # event.u.new_time is supplied by libvlc; no reentrant libvlc call here.
        self.timeChanged.emit(max(0, int(event.u.new_time)))

    def _on_length(self, event) -> None:  # noqa: ANN001
        self.lengthChanged.emit(max(0, int(event.u.new_length)))

    def _on_end(self, event) -> None:  # noqa: ANN001
        self.ended.emit()

    def _on_error(self, event) -> None:  # noqa: ANN001
        self.failed.emit("ვიდეოს დაკვრა ვერ მოხერხდა")

    def _on_playing(self, event) -> None:  # noqa: ANN001
        self.playingChanged.emit(True)

    def _on_paused(self, event) -> None:  # noqa: ANN001
        self.playingChanged.emit(False)
