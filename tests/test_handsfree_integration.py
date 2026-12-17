"""Hands-free GUI ownership and voice dispatch without opening a microphone."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QApplication
from neyra.main import Assistant

APP = QApplication.instance() or QApplication([])


class Listener(QObject):
    activated = Signal(int)
    finished = Signal(int, str)
    failed = Signal(int, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.run_id = 0
        self.listening = self.running = self.closed = False
        self.starts = []
        self.mic = Mock()
        self.mic.check_health.return_value = None
        self.output = None
        self.health = None

    def start(self, **options):
        self.starts.append(options)
        self.run_id += 1
        self.listening = self.running = True
        self.mic.start()
        return self.run_id

    def handoff(self, run_id, chunks):
        assert run_id == self.run_id
        self.listening = False
        self.output = chunks
        self.mic.stop.side_effect = lambda: chunks.put(None)
        return self.mic

    def pause(self):
        self.run_id += 1
        self.listening = self.running = False

    def close(self):
        self.closed = True
        self.pause()

    def check_health(self):
        return self.health


class HandsFreeIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, folder.name)
        for target, value in (
            ("neyra.main.input_devices", [(7, "USB mic (WASAPI)")]),
            ("neyra.startup.is_enabled", False),
            ("neyra.stt.Transcriber.prepare_whistle", None),
            ("neyra.stt.Transcriber.prepare_voz", None),
            ("neyra.hotkeys.Hotkeys.start", None),
            ("neyra.main.QSystemTrayIcon.show", None),
            ("neyra.main.SpeakerMute", Mock()),
            ("neyra.assistant_features.PiperSpeech", Mock()),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        listener = patch("neyra.handsfree_control.HandsFreeListener", Listener)
        listener.start()
        self.addCleanup(listener.stop)
        self.owner = Assistant(APP)
        self.addCleanup(self.owner.cleanup)
        self.owner.engine.run = Mock()
        self.control = self.owner.handsfree
        self.listener = self.control.listener
        self.ui = self.owner.history

    def activate(self):
        self.ui.hands_free_toggle.setChecked(True)
        run_id = self.listener.run_id
        self.listener.activated.emit(run_id)
        return run_id

    def test_mode_defaults_off_without_opening_a_microphone(self):
        self.control.manage()
        self.assertFalse(self.ui.hands_free_toggle.isChecked())
        self.assertEqual(self.listener.starts, [])
        self.assertFalse(self.owner.recording)

    def test_enable_persists_preference_and_shows_microphone_state(self):
        self.ui.hands_free_toggle.setChecked(True)
        self.assertTrue(self.ui.settings.value("hands_free_enabled", type=bool))
        self.assertTrue(self.owner.hands_free_action.isChecked())
        self.assertTrue(self.listener.listening)
        self.assertIn("Hey computer", self.ui.capture.detail.text())
        self.assertIn("microphone on", self.owner.tray.toolTip())

    def test_wake_handoff_uses_selected_engine_without_reopening_the_microphone(self):
        self.ui.engine_choice.setCurrentIndex(self.ui.engine_choice.findData("voz"))
        run_id = self.activate()
        self.assertTrue(self.owner.recording)
        self.assertTrue(self.owner._hands_free_turn)
        self.assertIs(self.owner.recorder, self.listener.mic)
        self.assertEqual(self.listener.mic.start.call_count, 1)
        self.assertEqual(self.owner.engine.run.call_args.kwargs["model"], "voz")
        self.assertIn("Pause", self.ui.capture.detail.text())
        self.listener.finished.emit(run_id, "silence")
        with patch.object(self.owner.assistant_features, "command") as command:
            self.owner.complete("Hey computer, open calculator")
        self.assertEqual(command.call_args.args[0], "open calculator")
        self.assertTrue(command.call_args.kwargs["spoken"])

    def test_empty_or_too_long_requests_cannot_dispatch(self):
        for reason in ("empty", "limit"):
            with self.subTest(reason=reason):
                self.control._rearm_at = 0
                run_id = self.activate() if not self.ui.hands_free_toggle.isChecked() else self.reactivate()
                self.listener.finished.emit(run_id, reason)
                with patch.object(self.owner.assistant_features, "command") as command:
                    self.owner.complete("invented partial command")
                command.assert_not_called()
                self.assertFalse(self.owner.processing)

    def reactivate(self):
        self.control.manage()
        run_id = self.listener.run_id
        self.listener.activated.emit(run_id)
        return run_id

    def test_disabling_during_a_request_discards_the_transcript(self):
        self.activate()
        self.ui.hands_free_toggle.setChecked(False)
        with patch.object(self.owner.assistant_features, "command") as command:
            self.owner.complete("open calculator")
        command.assert_not_called()
        self.assertFalse(self.owner.hands_free_action.isChecked())
        self.assertEqual(self.ui.records, [])

    def test_spoken_stop_listening_disables_the_mode_without_chatgpt(self):
        run_id = self.activate()
        self.listener.finished.emit(run_id, "silence")
        with patch.object(self.owner.assistant_features, "command") as command, patch.object(self.owner.assistant_features, "speak_answer") as speak:
            self.owner.complete("Stop listening.")
        command.assert_not_called()
        speak.assert_called_once_with("Hands-free listening is off.")
        self.assertFalse(self.ui.hands_free_toggle.isChecked())

    def test_spoken_mode_control_respects_the_spoken_answers_toggle(self):
        self.ui.spoken_answers_toggle.setChecked(False)
        run_id = self.activate()
        self.listener.finished.emit(run_id, "silence")
        self.owner.complete("Stop listening.")
        self.assertFalse(self.ui.hands_free_toggle.isChecked())
        self.assertIsNone(self.owner.assistant_features.speech)

    def test_spoken_reply_pauses_wake_detection_until_rearm(self):
        self.ui.hands_free_toggle.setChecked(True)
        self.owner.assistant_features.speech_active = True
        self.control.manage()
        self.assertFalse(self.listener.listening)
        self.assertIn("microphone off", self.owner.tray.toolTip())
        self.owner.assistant_features.speech_active = False
        self.control._rearm_at = 0
        self.control.manage()
        self.assertTrue(self.listener.listening)

    def test_queued_activation_after_disable_cannot_start_a_request(self):
        self.ui.hands_free_toggle.setChecked(True)
        old_run = self.listener.run_id
        self.ui.hands_free_toggle.setChecked(False)
        self.listener.activated.emit(old_run)
        self.owner.engine.run.assert_not_called()
        self.assertFalse(self.owner.recording)

    def test_device_refresh_closes_passive_capture_and_rearms_afterwards(self):
        self.ui.hands_free_toggle.setChecked(True)
        self.owner.audio_monitor.pending = True
        self.control.manage()
        self.assertFalse(self.listener.listening)
        self.owner.audio_monitor.pending = False
        self.control.devices_refreshed()
        self.assertTrue(self.listener.listening)

    def test_invalid_phrase_stops_listening_without_overwriting_saved_phrase(self):
        self.ui.hands_free_toggle.setChecked(True)
        self.ui.wake_phrase_input.setText("Hey 2")
        self.ui.wake_phrase_input.editingFinished.emit()
        self.assertFalse(self.listener.listening)
        self.assertEqual(self.ui.settings.value("wake_phrase"), "Hey computer")
        self.assertIn("English words", self.ui.hands_free_status.text())

    def test_native_listener_error_cannot_dispatch_a_partial_command(self):
        run_id = self.activate()
        self.listener.failed.emit(run_id, "Microphone disconnected")
        with patch.object(self.owner.assistant_features, "command") as command:
            self.owner.complete("open calculator")
        command.assert_not_called()
        self.assertFalse(self.listener.listening)
        self.assertIn("disconnected", self.ui.hands_free_status.text())


if __name__ == "__main__":
    unittest.main()
