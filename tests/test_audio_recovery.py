"""Device/suspend events use synthetic streams and never access host audio."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QApplication
from neyra.main import Assistant
from neyra.system_audio import SystemAudioRecorder

APP = QApplication.instance() or QApplication([])


class FakeMonitor(QObject):
    inputs_changed = Signal(bool, bool)
    outputs_changed = Signal()
    resumed = Signal()
    tick = Signal()
    refreshed = Signal()
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.pending = self.refreshing = self.closed = False

    def request_refresh(self):
        self.pending = True

    def check_resume(self):
        pass

    def close(self):
        self.closed = True


class AudioRecoveryTests(unittest.TestCase):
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
        monitor = patch("neyra.main.AudioMonitor", FakeMonitor)
        monitor.start()
        self.addCleanup(monitor.stop)
        self.owner = Assistant(APP)
        self.addCleanup(self.owner.cleanup)
        self.owner.engine.run = Mock()
        self.microphone = Mock()
        self.microphone.check_health.return_value = None
        mic = patch("neyra.main.Microphone", return_value=self.microphone)
        self.create = mic.start()
        self.addCleanup(mic.stop)

    def test_manage_downloads_cancel_and_delete_selected_model(self):
        from pathlib import Path
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QMessageBox, QPushButton
        from neyra.downloads_ui import DownloadsDialog
        from neyra.model_downloads import catalog

        history = self.owner.history
        choice = history.engine_choice
        choice.setCurrentIndex(choice.findData("voz"))
        dialog = self.owner.downloads_dialog = DownloadsDialog(self.owner)

        def wait_for_scan():
            for _ in range(200):
                QTest.qWait(10)
                if not dialog.busy:
                    return
            self.fail("Download manager did not refresh")

        with tempfile.TemporaryDirectory() as folder:
            dialog.root = Path(folder)
            pack = next(item for item in catalog() if "voz" in item.modes)
            file = dialog.root / pack.files[0]
            file.parent.mkdir(parents=True)
            file.write_bytes(b"fixture")
            history.manage_downloads_button.click()
            wait_for_scan()
            self.assertEqual(dialog.rows.count(), 1)
            button = dialog.rows.itemAt(0).widget().findChild(QPushButton)
            with patch("neyra.downloads_ui.QMessageBox.question",
                       side_effect=[QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]):
                button.click()
                self.assertTrue(file.exists())
                self.assertEqual(choice.currentData(), "voz")
                button.click()
            wait_for_scan()
            self.assertEqual(choice.currentData(), "whistle")
            self.assertFalse(file.exists(), dialog.status.text())
            self.assertEqual(dialog.rows.count(), 0)
            dialog.reject()

    def test_tiny_transcript_stays_in_window_and_can_replay_words(self):
        from PySide6.QtCore import QUrl
        from neyra.tinyasr import TranscriptQueue
        choice = self.owner.history.engine_choice
        index = choice.findData("tiny_auto_el_en")
        if index < 0:
            self.skipTest("TinyASR unavailable on this platform")
        choice.setCurrentIndex(index)
        self.owner.open_tiny()
        panel = self.owner.tiny_window
        self.addCleanup(panel.reject)
        panel.record.click()
        self.assertTrue(self.owner.recording)
        self.assertFalse(self.owner._paste_on_complete)
        chunks = self.owner.engine.run.call_args.args[0]
        self.assertIsInstance(chunks, TranscriptQueue)
        chunks.put(np.ones(16000, np.float32))
        chunks.get()
        chunks.starts.extend([0, 8000])
        self.owner.preview("hello <draft>")
        self.assertEqual(panel.out.toPlainText(), "hello <draft>")
        panel.record.click()
        with patch.object(self.owner.history, "add_transcript") as add:
            self.owner.complete("Hello κόσμε.")
            add.assert_not_called()
        self.assertEqual(panel.out.toPlainText(), "Hello κόσμε.")
        self.assertFalse(self.owner.processing)
        with patch.object(panel, "play_at") as seek:
            panel.seek_word(QUrl("word:0/1"))
            seek.assert_called_once_with(0, 8000)
        panel.clear.click()
        self.assertFalse(panel.sessions)
        self.assertFalse(panel.out.toPlainText())

    def test_new_recording_resolves_saved_device_name_again(self):
        self.owner.history.mic_choice.setCurrentIndex(1)
        with patch("neyra.main.input_devices", return_value=[(12, "USB mic (WASAPI)")]):
            self.owner.start()
        self.assertEqual(self.create.call_args.kwargs["device"], 12)

    def test_missing_saved_input_does_not_silently_switch_microphones(self):
        self.owner.history.mic_choice.setCurrentIndex(1)
        with patch("neyra.main.input_devices", return_value=[]):
            self.owner.start()
        self.create.assert_not_called()
        self.assertFalse(self.owner.recording)
        self.assertIn("unavailable", self.owner.history.status_label.text())

    def test_device_loss_keeps_partial_dictation_without_pasting(self):
        self.owner.start()
        self.microphone.check_health.return_value = "Microphone disconnected"
        self.owner.check_audio_health()
        self.assertFalse(self.owner.recording)
        self.assertTrue(self.owner.processing)
        self.owner.complete("Captured before disconnect")
        self.assertEqual(self.owner.history.records[-1]["text"], "Captured before disconnect.")
        self.assertFalse(self.owner.paste_timer.isActive())
        self.assertEqual(self.owner._pending_paste, "")
        self.assertIn("disconnected", self.owner.history.status_label.text())
        self.owner.speaker_mute.end.assert_called()

    def test_interrupted_voice_commands_never_dispatch_partial_transcripts(self):
        for mode in ("assistant", "reminder"):
            with self.subTest(mode=mode), patch.object(self.owner.assistant_features, "command") as command, patch.object(self.owner, "submit_reminder") as reminder:
                self.owner.start(mode)
                self.microphone.check_health.return_value = "Microphone disconnected"
                self.owner.audio_inputs_changed(True, False)
                self.owner.complete("remind me in an hour to send the draft")
                command.assert_not_called()
                reminder.assert_not_called()
                self.assertFalse(self.owner.processing)
                self.assertFalse(self.owner.paste_timer.isActive())
                self.microphone.check_health.return_value = None

    def test_new_default_does_not_interrupt_an_explicitly_selected_microphone(self):
        self.owner.history.mic_choice.setCurrentIndex(1)
        self.owner.start()
        self.owner.audio_inputs_changed(False, True)
        self.assertTrue(self.owner.recording)
        self.microphone.stop.assert_not_called()

    def test_unplugging_an_unused_input_keeps_the_healthy_capture_running(self):
        self.owner.history.mic_choice.setCurrentIndex(1)
        self.owner.start()
        self.owner.audio_inputs_changed(True, False)
        self.assertTrue(self.owner.recording)
        self.microphone.stop.assert_not_called()

    def test_native_close_error_waits_for_transcription_and_discards_partial_command(self):
        self.owner.start("assistant")
        self.microphone.stop.side_effect = RuntimeError("device disconnected")
        self.owner.stop()
        self.assertTrue(self.owner.processing)
        with patch.object(self.owner.assistant_features, "command") as command:
            self.owner.complete("open calculator")
        command.assert_not_called()
        self.assertEqual(self.owner.history.records, [])
        self.assertFalse(self.owner.processing)
        self.owner.speaker_mute.end.assert_called()

    def test_default_input_switch_stops_capture_and_restores_mute(self):
        self.owner.start()
        self.owner.audio_inputs_changed(False, True)
        self.assertFalse(self.owner.recording)
        self.microphone.stop.assert_called_once()
        self.owner.speaker_mute.end.assert_called()

    def test_output_switch_stops_old_speech_and_updates_temporary_muting(self):
        with patch.object(self.owner.assistant_features, "stop_speech") as stop:
            self.owner.audio_outputs_changed()
        stop.assert_called_once()
        self.owner.speaker_mute.refresh.assert_called_once()

    def test_resume_discards_pending_voice_command_and_queued_paste(self):
        self.owner.start("assistant")
        self.owner.stop()
        self.owner._pending_paste = "do not paste after resume"
        self.owner.paste_timer.start()
        with patch.object(self.owner.assistant_features, "command") as command:
            self.owner.audio_resumed()
            self.owner.complete("open calculator")
        command.assert_not_called()
        self.assertEqual(self.owner._pending_paste, "")
        self.assertFalse(self.owner.paste_timer.isActive())
        self.assertIn("sleep", self.owner.history.status_label.text())

    def test_loopback_failure_preserves_available_computer_audio(self):
        recorder = SystemAudioRecorder()
        recorder.chunks = [np.ones(4, dtype=np.float32)]
        recorder.error = RuntimeError("output disconnected")
        self.owner.system_audio = recorder
        available, errors = self.owner.stop_meeting_capture()
        np.testing.assert_array_equal(available, np.ones(4, dtype=np.float32))
        self.assertIn("disconnected", errors[0])

    def test_cleanup_closes_monitor_and_late_events_do_nothing(self):
        self.owner.cleanup()
        self.assertTrue(self.owner.audio_monitor.closed)
        self.owner.speaker_mute.reset_mock()
        self.owner.audio_outputs_changed()
        self.owner.audio_resumed()
        self.owner.speaker_mute.refresh.assert_not_called()
        self.owner.speaker_mute.end.assert_not_called()


if __name__ == "__main__":
    unittest.main()
