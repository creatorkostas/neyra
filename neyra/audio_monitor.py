"""Native device notifications and deferred PortAudio refresh, outside capture callbacks."""
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtMultimedia import QMediaDevices

from .audio_runtime import refresh_devices


class AudioMonitor(QObject):
    inputs_changed = Signal(bool, bool)
    outputs_changed = Signal()
    resumed = Signal()
    tick = Signal()
    refreshed = Signal()
    failed = Signal(str)
    _finished = Signal(int, bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.closed = False
        self.pending = False
        self.refreshing = False
        self._generation = 0
        self._wall = time.time()
        self._monotonic = time.monotonic()
        self._inputs = {bytes(device.id()) for device in QMediaDevices.audioInputs()}
        self._default_input = bytes(QMediaDevices.defaultAudioInput().id())
        self.devices = QMediaDevices(self)
        self.devices.audioInputsChanged.connect(self._input_changed)
        self.devices.audioOutputsChanged.connect(self._output_changed)
        self._finished.connect(self._finish_refresh)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    def _input_changed(self):
        if self.closed:
            return
        inputs = {bytes(device.id()) for device in QMediaDevices.audioInputs()}
        default = bytes(QMediaDevices.defaultAudioInput().id())
        removed, changed = bool(self._inputs - inputs), default != self._default_input
        self._inputs, self._default_input = inputs, default
        self.request_refresh()
        self.inputs_changed.emit(removed, changed)

    def _output_changed(self):
        if not self.closed:
            self.request_refresh()
            self.outputs_changed.emit()

    def request_refresh(self):
        if not self.closed:
            self._generation += 1
            self.pending = True

    def _poll(self):
        if self.closed:
            return
        self.check_resume()
        self.tick.emit()
        self._start_refresh()

    def check_resume(self):
        if self.closed:
            return
        wall, monotonic = time.time(), time.monotonic()
        # CLOCK_MONOTONIC excludes suspend on some systems; wall time covers those.
        delayed = max(wall - self._wall, monotonic - self._monotonic) > 8
        self._wall, self._monotonic = wall, monotonic
        if delayed:
            self.request_refresh()
            self.resumed.emit()

    def _start_refresh(self):
        if self.pending and not self.refreshing:
            self.refreshing = True
            generation = self._generation

            def refresh():
                try:
                    done, error = refresh_devices(), ""
                except Exception as exc:
                    done, error = False, str(exc)
                if not self.closed:
                    try:
                        self._finished.emit(generation, done, error)
                    except RuntimeError:
                        pass  # The Qt application may have already destroyed this monitor.

            threading.Thread(target=refresh, name="audio-device-refresh", daemon=True).start()

    def _finish_refresh(self, generation, done, error):
        if self.closed:
            return
        self.refreshing = False
        if error:
            self.pending = False
            self.failed.emit(f"Could not refresh audio devices: {error}. Use Refresh in Settings → Voice to retry.")
        elif done and generation == self._generation:
            self.pending = False
            self.refreshed.emit()

    def close(self):
        self.closed = True
        self.timer.stop()
