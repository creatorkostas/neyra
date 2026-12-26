"""Editing, pinning, tagging and correcting saved notes."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton

from neyra.data_transfer import create_backup, export_notes, validate_backup
from neyra.main import HistoryDashboard

APP = QApplication.instance() or QApplication([])


class NoteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="neyra-notes-")
        self.addCleanup(folder.cleanup)
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, folder.name)
        for target, value in (("neyra.main.input_devices", []), ("neyra.startup.is_enabled", False)):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def dashboard(self, records=()):
        settings = QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope, "Neyra", "Neyra")
        settings.setValue("history", json.dumps(list(records)))
        settings.sync()
        window = HistoryDashboard()
        self.addCleanup(window.close)
        window.items.refresh(window.records)
        return window

    def labels(self, window, name):
        return [label.text() for label in window.items.widget().findChildren(QLabel, name)]

    def test_edit_pin_tag_persist_search_backup_and_export(self):
        old = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        now = datetime.now().isoformat(timespec="seconds")
        window = self.dashboard([{"text": "older note", "time": old}, {"text": "newer note", "time": now}])
        self.assertEqual(self.labels(window, "sectionTitle"), ["Today", "Yesterday"])
        record = window.records[0]
        with patch("neyra.main.QInputDialog.getMultiLineText", return_value=("fixed note", True)):
            window.edit_transcript(record)
        with patch("neyra.main.QInputDialog.getText", return_value=("work, #idea, Work", True)):
            window.edit_tags(record)
        window.toggle_pin(record)
        self.assertEqual(self.labels(window, "sectionTitle"), ["Pinned", "Today"])
        self.assertEqual(self.labels(window, "rowTitle"), ["fixed note", "newer note"])
        window.items.refresh(query="idea")
        self.assertEqual(self.labels(window, "rowTitle"), ["fixed note"])

        saved = HistoryDashboard()
        self.addCleanup(saved.close)
        self.assertEqual(saved.records[0], {"text": "fixed note", "time": old, "tags": ["Work", "idea"], "pinned": True})
        payload = create_backup(saved.settings)
        validate_backup(payload)
        self.assertEqual(payload["data"]["history"], saved.records)
        exported = export_notes(saved.records, [], markdown=False)
        self.assertIn("Pinned\nTags: Work, idea", exported)
        payload["data"]["history"][0]["tags"] = "work"
        with self.assertRaises(ValueError):
            validate_backup(payload)

    def test_rows_build_once_when_shown_and_search_waits_for_typing(self):
        from neyra.ui import TranscriptFeed
        feed = TranscriptFeed()
        self.addCleanup(feed.close)
        note = {"text": "alpha", "time": datetime.now().isoformat()}
        with patch.object(feed, "build", wraps=feed.build) as build:
            feed.refresh([note])
            feed.refresh([note, note])
            build.assert_not_called()  # hidden
            feed.show()
            feed.refresh([note, note, note])
            APP.processEvents()
            build.assert_called_once()
            timeout = QSignalSpy(feed._typing.timeout)
            feed.refresh(query="a")
            feed.refresh(query="al")
            build.assert_called_once()
            self.assertTrue(feed._typing.isActive())
            self.assertTrue(timeout.wait(3000), "Search debounce timer did not fire")
            self.assertEqual(timeout.count(), 1)
            self.assertEqual(build.call_count, 2)
        self.assertEqual(len(feed.widget().findChildren(QFrame, "transcriptRow")), 3)

    def test_copy_button_shows_on_focus_and_copies(self):
        window = self.dashboard([{"text": "copy me", "time": datetime.now().isoformat()}])
        row = window.items.widget().findChild(QFrame, "transcriptRow")
        self.assertTrue(row.copy.icon().isNull())
        row.show_copy(True)
        self.assertFalse(row.copy.icon().isNull())
        row.copy.click()
        self.assertEqual(QApplication.clipboard().text(), "copy me")
        self.assertIn(row.copy, row.findChildren(QPushButton))

    def test_correction_and_word_from_note_use_existing_storage(self):
        window = self.dashboard()
        with patch("neyra.main.QInputDialog.getText", side_effect=[("near a", True), ("Neyra", True)]) as ask:
            window.correct_from_note("near\u2029a")
        self.assertEqual(ask.call_args_list[0].kwargs["text"], "near a")
        self.assertEqual(window.vocabulary_corrections(), {"near a": "Neyra"})
        with patch("neyra.main.QInputDialog.getText", return_value=("  ", True)):
            window.correct_from_note("")
            window.word_from_note("")
        with patch("neyra.main.QInputDialog.getText", return_value=("Neyra", True)):
            window.word_from_note("Neyra")
        self.assertEqual(window.dictionary_words(), ["Neyra"])
        self.assertEqual(len(window.vocabulary_corrections()), 1)

    def test_full_history_keeps_pinned_notes(self):
        time = datetime.now().isoformat()
        window = self.dashboard([{"text": "keep", "time": time, "pinned": True}]
                                + [{"text": str(i), "time": time} for i in range(499)])
        window.add_transcript("new")
        self.assertEqual(len(window.records), 500)
        self.assertEqual([window.records[0]["text"], window.records[1]["text"], window.records[-1]["text"]],
                         ["keep", "1", "new"])


if __name__ == "__main__":
    unittest.main()
