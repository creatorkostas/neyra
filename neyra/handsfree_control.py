"""GUI coordination for opt-in local wake listening and assistant turn ownership."""
import re
import time

from PySide6.QtCore import QObject

from .handsfree import DEFAULT_WAKE_PHRASE, HandsFreeListener, validate_wake_phrase, strip_wake_phrase


class HandsFreeController(QObject):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.ui = owner.history
        self.listener = HandsFreeListener(self)
        self.listener.activated.connect(self.activated)
        self.listener.finished.connect(self.finished)
        self.listener.failed.connect(self.failed)
        self.error = ""
        self.phrase = DEFAULT_WAKE_PHRASE
        self.turn_phrase = self.phrase
        self._status_key = None
        self._rearm_at = 0
        self.ui.hands_free_toggle.toggled.connect(self.change)
        self.ui.wake_phrase_input.editingFinished.connect(self.restart)
        self.ui.hands_free_pause.currentIndexChanged.connect(self.restart)
        self.ui.hands_free_retry_button.clicked.connect(self.restart)
        self.ui.mic_choice.currentIndexChanged.connect(self.restart)
        owner.audio_monitor.tick.connect(self.manage)
        owner.audio_monitor.refreshed.connect(self.devices_refreshed)
        owner.audio_monitor.resumed.connect(self.suspended)

    def change(self, enabled):
        self.ui.settings.setValue("hands_free_enabled", enabled)
        self.owner.hands_free_action.blockSignals(True)
        self.owner.hands_free_action.setChecked(enabled)
        self.owner.hands_free_action.blockSignals(False)
        self.restart()
        if enabled and not self.error:
            self.owner.engine.prepare_whistle()

    def restart(self, *_):
        if self.owner.closing:
            return
        self.error = ""
        try:
            self.phrase = validate_wake_phrase(self.ui.wake_phrase_input.text())
            self.ui.settings.setValue("wake_phrase", self.phrase)
            self.ui.settings.setValue("hands_free_pause", self.ui.hands_free_pause.currentData())
        except ValueError as exc:
            self.error = str(exc)
        if self.owner._hands_free_turn:
            self.owner._discard_assistant_transcript = True
            self.owner._audio_interruption = "Hands-free request cancelled."
            if self.owner.recording:
                self.owner.stop()
        self.pause()
        self.manage()

    def pause(self):
        self.listener.pause()

    def suspended(self):
        self.pause()
        self._rearm_at = time.monotonic() + 0.5

    def devices_refreshed(self):
        self.error = ""
        self.manage()

    def manage(self):
        owner = self.owner
        if owner.closing:
            return
        enabled = self.ui.hands_free_toggle.isChecked()
        features = owner.assistant_features
        busy = (owner.recording or owner.processing or owner.notetaker_active or owner.mic_test is not None
                or features.job.running or features.speech_active or features.continuation_pending
                or features.screen_pending or features.selection_timer.isActive())
        if busy:
            self._rearm_at = time.monotonic() + 0.5
        if not enabled or self.error or busy or owner.audio_monitor.pending or owner.audio_monitor.refreshing or time.monotonic() < self._rearm_at:
            if not owner._hands_free_turn:
                self.pause()
            self.status("off" if not enabled else "error" if self.error else "recording" if owner._hands_free_turn and owner.recording else "paused")
            return
        if self.listener.listening:
            reason = self.listener.check_health()
            if reason:
                self.pause()
                self.error = reason
                owner.audio_monitor.request_refresh()
                self.status("error")
                return
        elif not self.listener.running:
            try:
                self.phrase = validate_wake_phrase(self.ui.wake_phrase_input.text())
                self.ui.refresh_microphones()
                self.listener.start(device=self.ui.selected_microphone(), phrase=self.phrase,
                                    silence_seconds=self.ui.hands_free_pause.currentData())
            except Exception as exc:
                self.error = str(exc)
                self.pause()
        self.status("error" if self.error else "listening" if self.listener.listening else "paused")

    def activated(self, run_id):
        owner = self.owner
        if owner.closing or run_id != self.listener.run_id:
            return
        features = owner.assistant_features
        if (not self.ui.hands_free_toggle.isChecked() or owner.recording or owner.processing or owner.notetaker_active
                or owner.mic_test is not None or features.job.running or features.speech_active
                or features.continuation_pending or features.screen_pending or features.selection_timer.isActive()
                or owner.audio_monitor.pending or owner.audio_monitor.refreshing):
            self.pause()
            return
        self.turn_phrase = self.phrase
        owner.start("assistant", hands_free_id=run_id)

    def handoff(self, run_id, chunks):
        return self.listener.handoff(run_id, chunks)

    def finished(self, run_id, reason):
        owner = self.owner
        if owner.closing or run_id != self.listener.run_id or not owner._hands_free_turn or not owner.recording:
            return
        if reason != "silence":
            owner._discard_assistant_transcript = True
            owner._audio_interruption = "No request heard. Say the wake phrase to try again." if reason == "empty" else "Hands-free request was too long. Please try a shorter request."
        owner.stop()

    def failed(self, run_id, message):
        if self.owner.closing or run_id != self.listener.run_id:
            return
        self.error = message
        if self.owner._hands_free_turn:
            self.owner._discard_assistant_transcript = True
            self.owner.interrupt_audio_capture(message)
        self.pause()
        self.status("error")

    def completed(self, text):
        text = strip_wake_phrase(text, self.turn_phrase).strip()
        command = " ".join(re.findall(r"[^\W_]+", text.casefold()))
        if command in ("stop listening", "turn off hands free", "disable hands free", "go to sleep"):
            self.ui.hands_free_toggle.setChecked(False)
            self.owner.assistant_features.speak_answer("Hands-free listening is off.")
            return None
        if not text or command in ("cancel", "never mind", "nevermind"):
            self.ui.status_label.setText("Hands-free request cancelled.")
            return None
        return text

    def sync_status(self):
        state = "error" if self.error else "listening" if self.listener.listening else "paused"
        self.status(state, force=True)

    def status(self, state, force=False):
        key = state, self.phrase, self.error
        if not force and self._status_key == key:
            return
        previous = self._status_key[0] if self._status_key else None
        self._status_key = key
        messages = {
            "off": "Off. Wake detection runs locally and does not save ambient speech. Anyone nearby can use the wake phrase.",
            "listening": f'Listening locally for “{self.phrase}”. Say the phrase, then your request, or “{self.phrase}, stop listening” to turn this off. Anyone nearby can use it.',
            "recording": "Assistant is listening. Pause when you finish to send your request.",
            "paused": "Wake listening is paused while audio or the assistant is busy. It resumes automatically.",
            "error": f"Listening stopped: {self.error} Use Restart listening to retry.",
        }
        self.ui.hands_free_status.setText(messages[state])
        self.ui.hands_free_retry_button.setEnabled(self.ui.hands_free_toggle.isChecked())
        owner = self.owner
        if not (owner.recording or owner.processing or owner.notetaker_active or owner.mic_test):
            if state == "listening":
                self.ui.capture.title.setText("Hands-free is listening")
                self.ui.capture.detail.setText(f'Say “{self.phrase}”, then your request. Pause to send.')
                self.ui.status_label.setText("Listening for wake phrase")
                owner.tray_status.setText(f'Listening for “{self.phrase}”')
                owner.tray.setToolTip("Neyra · Hands-free microphone on")
            elif state == "off" and previous not in (None, "off"):
                self.ui.capture.set_session("idle")
                self.ui.status_label.setText("Ready to dictate")
                owner.tray_status.setText("Ready to dictate")
                owner.tray.setToolTip("Neyra")
            elif state in ("paused", "error"):
                self.ui.capture.title.setText("Hands-free paused" if state == "paused" else "Hands-free needs attention")
                self.ui.capture.detail.setText(messages[state])
                self.ui.status_label.setText("Hands-free paused")
                owner.tray_status.setText("Hands-free paused")
                owner.tray.setToolTip("Neyra · Hands-free microphone off")

    def close(self):
        self.listener.close()
