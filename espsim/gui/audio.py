"""Plays the firmware's I2S audio on the PC: the engine streams 16-bit mono samples, a QAudioSink plays them.

The sink's buffer holds a little audio (about 150 ms) so playback keeps up with the emulator without lagging
behind it; when the emulator runs slower than real time the sound has gaps, not a growing delay.

Sound is optional: Qt Multimedia needs the system's audio libraries (libpulse on Linux); without them espSim runs
the same, silent (`AVAILABLE` False, `WHY` says what is missing)."""
from __future__ import annotations

from PySide6.QtCore import QObject

try:
    from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
    AVAILABLE, WHY = True, ""
except ImportError as e:                       # e.g. libpulse.so.0 missing: no sound, everything else works
    AVAILABLE, WHY = False, str(e)


class AudioOut(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.sink: QAudioSink | None = None
        self.dev = None
        self.rate = 0
        self.volume = 0.8
        self.enabled = AVAILABLE

    def _open(self, rate: int) -> None:
        self.close()
        fmt = QAudioFormat()
        fmt.setSampleRate(rate)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.Int16)
        out = QMediaDevices.defaultAudioOutput()
        if out.isNull() or not out.isFormatSupported(fmt):
            return
        self.sink = QAudioSink(out, fmt, self)
        self.sink.setBufferSize(int(rate * 2 * 0.15))
        self.sink.setVolume(self.volume)
        self.dev = self.sink.start()
        self.rate = rate

    def feed(self, chunk: bytes, rate: int) -> None:
        if not self.enabled or not chunk or rate <= 0:
            return
        if self.sink is None or rate != self.rate:
            self._open(rate)
        if self.dev is None:
            return
        free = self.sink.bytesFree()
        if free > 0:
            self.dev.write(chunk[-(free - free % 2):] if len(chunk) > free else chunk)

    def set_volume(self, v: float) -> None:
        self.volume = max(0.0, min(1.0, v))
        if self.sink:
            self.sink.setVolume(self.volume)

    def close(self) -> None:
        if self.sink:
            self.sink.stop()
        self.sink = None
        self.dev = None
        self.rate = 0
