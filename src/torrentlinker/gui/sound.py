"""Music and audiobooks of the page, played by the system: its engine cannot read AAC."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QUrl
from PySide6.QtMultimedia import QMediaPlayer

from torrentlinker.gui.media_audio import create_audio_output

STATUS = QMediaPlayer.MediaStatus


class Sound(QObject):
    """One player. `tell` receives the events of the sound whose token was loaded last."""

    def __init__(self, tell: Callable[[dict[str, Any]], None], parent: QObject) -> None:
        super().__init__(parent)
        self.tell, self.token, self.said, self.loaded = tell, 0, -1000, False
        self.player = QMediaPlayer(self)
        self.output = create_audio_output(self)
        self.player.setAudioOutput(self.output)
        self.player.mediaStatusChanged.connect(self._status)
        self.player.playbackStateChanged.connect(self._state)
        self.player.positionChanged.connect(self._position)
        self.player.durationChanged.connect(self._duration)
        self.player.errorOccurred.connect(self._error)

    def command(self, body: dict[str, Any]) -> None:
        action, value = body["action"], float(body["value"])
        if action == "load":
            self.player.stop()
            self.token, self.said, self.loaded = body["token"], -1000, False
            self.player.setPlaybackRate(1.0)
            self.player.setSource(QUrl())
            self.player.setSource(QUrl.fromLocalFile(body["path"]))
        elif body["token"] != self.token:
            return  # of a sound already replaced
        elif action == "play":
            self.player.play()
        elif action == "pause":
            self.player.pause()
        elif action == "seek":
            self.said = -1000
            self.player.setPosition(round(value * 1000))
        elif action == "volume":
            self.output.setVolume(min(1.0, value))
        elif action == "rate":
            self.player.setPlaybackRate(max(0.25, min(4.0, value)))
        elif action == "stop":
            self.stop()

    def stop(self) -> None:
        self.token = 0
        self.player.stop()
        self.player.setSource(QUrl())

    def _say(self, name: str, **values: Any) -> None:
        if self.token:
            self.tell({"token": self.token, "name": name, **values})

    def _status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status in (STATUS.LoadedMedia, STATUS.BufferedMedia) and not self.loaded:
            self.loaded = True
            self._say("loaded", duration=self.player.duration() / 1000)
        elif status == STATUS.EndOfMedia:
            self._say("ended")

    def _state(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._say("playing")
        elif state == QMediaPlayer.PlaybackState.PausedState:
            self._say("paused")

    def _position(self, position: int) -> None:
        if abs(position - self.said) >= 200:
            self.said = position
            self._say("time", at=position / 1000)

    def _duration(self, duration: int) -> None:
        if self.loaded and duration > 0:
            self._say("duration", duration=duration / 1000)

    def _error(self, _error: Any, text: str) -> None:
        self._say("error", text=text or "This sound could not be played.")
