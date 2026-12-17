"""Native topology notifications and suspend detection without real devices."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication
from neyra import audio_monitor

APP = QApplication.instance() or QApplication([])


class Devices(QObject):
    audioInputsChanged = Signal()
    audioOutputsChanged = Signal()
    inputs = [b"usb"]
    default = b"usb"

    @classmethod
    def audioInputs(cls):
        return [Mock(id=Mock(return_value=item)) for item in cls.inputs]

    @classmethod
    def defaultAudioInput(cls):
        return Mock(id=Mock(return_value=cls.default))


class AudioMonitorTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            APP.processEvents()
            threading.Event().wait(0.005)
        self.assertTrue(predicate())

    def setUp(self):
        Devices.inputs, Devices.default = [b"usb"], b"usb"
        devices = patch.object(audio_monitor, "QMediaDevices", Devices)
        devices.start()
        self.addCleanup(devices.stop)
        refresh = patch.object(audio_monitor, "refresh_devices", return_value=False)
        self.refresh = refresh.start()
        self.addCleanup(refresh.stop)
        self.monitor = audio_monitor.AudioMonitor()
        self.monitor.timer.stop()
        self.addCleanup(self.monitor.close)

    def test_native_removal_reports_input_and_default_change(self):
        observed = []
        self.monitor.inputs_changed.connect(lambda *args: observed.append(args))
        Devices.inputs, Devices.default = [], b""
        self.monitor.devices.audioInputsChanged.emit()
        self.assertEqual(observed, [(True, True)])
        self.assertTrue(self.monitor.pending)

    def test_busy_backend_defers_refresh_then_publishes_fresh_inventory(self):
        self.monitor.request_refresh()
        self.monitor._poll()
        self.wait_for(lambda: not self.monitor.refreshing)
        self.assertTrue(self.monitor.pending)
        self.refresh.return_value = True
        ready = QSignalSpy(self.monitor.refreshed)
        self.monitor._poll()
        self.wait_for(lambda: ready.count() == 1)
        self.assertFalse(self.monitor.pending)

    def test_sleep_detection_uses_wall_time_when_monotonic_excludes_suspend(self):
        resumed = QSignalSpy(self.monitor.resumed)
        self.monitor._wall = self.monitor._monotonic = 1000
        with patch.object(audio_monitor.time, "time", return_value=1030), patch.object(audio_monitor.time, "monotonic", return_value=1001):
            self.monitor.check_resume()
        self.assertEqual(resumed.count(), 1)
        self.assertTrue(self.monitor.pending)

    def test_closed_monitor_ignores_a_refresh_finishing_later(self):
        started, release = threading.Event(), threading.Event()
        self.refresh.side_effect = lambda: (started.set(), release.wait(2), True)[2]
        ready = QSignalSpy(self.monitor.refreshed)
        self.monitor.request_refresh()
        self.monitor._poll()
        self.assertTrue(started.wait(1))
        self.monitor.close()
        release.set()
        APP.processEvents()
        self.assertEqual(ready.count(), 0)


if __name__ == "__main__":
    unittest.main()
