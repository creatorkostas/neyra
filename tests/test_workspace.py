"""The workspace keeps existing data and routes actions without recording itself."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import tempfile
import unittest
from unittest.mock import Mock, patch
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from neyra.main import HistoryDashboard

APP = QApplication.instance() or QApplication([])


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, folder.name)
        with patch("neyra.main.input_devices", return_value=[]), patch("neyra.startup.is_enabled", return_value=False):
            self.window = HistoryDashboard()
        self.addCleanup(self.window.close)

    def test_theme_toggle_persists_and_restores(self):
        from neyra.themes import current_theme
        self.window.theme_button.click()
        self.assertEqual(current_theme(), "dark")
        self.assertEqual(self.window.settings.value("theme"), "dark")
        self.assertIn("#151922", self.window.styleSheet())
        with patch("neyra.main.input_devices", return_value=[]), patch("neyra.startup.is_enabled", return_value=False):
            reopened = HistoryDashboard()
        self.addCleanup(reopened.close)
        self.assertEqual(current_theme(), "dark")
        self.assertEqual(reopened.theme_button.text(), "Use light theme")
        reopened.theme_button.click()
        self.assertEqual(current_theme(), "light")

    def test_home_is_default_and_notes_share_one_navigation_group(self):
        self.assertEqual(self.window.pages.currentIndex(), 9)
        self.assertTrue(self.window.home.isAncestorOf(self.window.capture))
        for page in (0, 1):
            self.window.show_page(page)
            self.assertTrue(self.window.nav_buttons[0].isChecked())
        self.window.show_page(3)
        self.assertTrue(self.window.nav_buttons[6].isChecked())
        self.assertNotIn(2, self.window.context_buttons)

    def test_home_tracks_note_addition_deletion_and_reminder_states(self):
        record = self.window.add_transcript("A fresh thought to keep")
        self.assertIn("A fresh thought", self.window.home.note_labels[0].text())
        self.window.delete_transcript(record)
        self.assertIn("first note", self.window.home.note_labels[0].text())
        reminder = {"id": "sample", "text": "Send the slides", "status": "pending", "due_at": 1900000000}
        self.window.reminders.refresh([reminder])
        self.assertIn("Send the slides", self.window.home.reminder_labels[0].text())
        self.window.reminders.refresh([{**reminder, "status": "fired"}])
        self.assertNotIn("Send the slides", self.window.home.reminder_labels[0].text())

    def test_quick_actions_route_to_existing_handlers(self):
        remind = Mock()
        meeting = Mock()
        self.window.reminders.speak_requested.connect(remind)
        self.window.notetaker_start.connect(meeting)
        self.window.home.remind.emit()
        self.assertEqual(self.window.pages.currentIndex(), 7)
        self.window.home.meeting.emit()
        self.assertEqual(self.window.pages.currentIndex(), 1)
        remind.assert_called_once()
        meeting.assert_called_once()
        self.window.home.ask_notes.emit()
        self.assertEqual(self.window.pages.currentIndex(), 8)
        self.assertEqual(self.window.assistant_panel.tabs.currentIndex(), 2)

    def test_settings_search_filters_rows_and_opens_the_matching_group(self):
        from PySide6.QtWidgets import QPushButton
        page = self.window.pages.widget(12)
        rows = {b.accessibleName(): b for b in page.findChildren(QPushButton) if b.objectName() == "settingRow"}
        self.window.settings_search.setText("microph")
        self.assertEqual([name for name, b in rows.items() if not b.isHidden()], ["Microphone"])
        self.window.settings_search.returnPressed.emit()
        self.assertEqual(self.window.pages.currentIndex(), 6)
        self.assertEqual(self.window.heading.text(), "Voice")
        self.assertFalse(self.window.microphone_card.isHidden())
        self.window.open_voice(self.window.theme_button)
        self.assertEqual(self.window.heading.text(), "General")
        self.assertTrue(self.window.microphone_card.isHidden())

    def test_setup_borrows_settings_cards_and_returns_them(self):
        from neyra.setup_ui import is_first_run
        closed = Mock()
        self.window.setup_closed.connect(closed)
        layout = self.window.voice_view.widget().layout()
        before = [layout.indexOf(self.window.microphone_card), layout.indexOf(self.window.speech_model_card)]
        self.window.show_setup()
        self.assertFalse(is_first_run())
        self.assertTrue(self.window.setup_dialog.isAncestorOf(self.window.mic_choice))
        self.window.transcript_ready.emit("hello there")
        self.assertIn("hello there", self.window.setup_dialog.heard.text())
        self.window.setup_dialog.reject()
        closed.assert_called_once()
        self.assertEqual([layout.indexOf(self.window.microphone_card), layout.indexOf(self.window.speech_model_card)], before)

    def test_first_run_is_only_a_profile_with_nothing_saved(self):
        from neyra.setup_ui import is_first_run
        self.window.settings.clear()
        self.window.settings.sync()
        self.assertTrue(is_first_run())
        self.window.settings.setValue("history", "[]")
        self.window.settings.sync()
        self.assertFalse(is_first_run())

    def test_empty_states_and_recent_meetings_are_actionable(self):
        from PySide6.QtWidgets import QPushButton
        self.window.show_page(7)
        self.window.reminders.empty_add.click()
        self.assertFalse(self.window.reminders.form.isHidden())
        names = lambda: [b.accessibleName() for b in self.window.meeting_view.widget(0).findChildren(QPushButton)
                         if not b.isHidden()]
        self.assertIn("No meetings yet. Record your first one", names())
        self.window.add_meeting("We agreed to ship", {"title": "Launch sync"})
        self.assertIn("Launch sync", names())
        self.assertIn("All meetings", names())

    def test_assistant_shows_connection_state(self):
        self.assertEqual(self.window.connection_status.text(), "ChatGPT not connected")
        self.window.assistant_panel.connection_changed.emit(True)
        self.assertEqual(self.window.connection_status.text(), "ChatGPT connected")
        self.assertEqual(self.window.connect_button.text(), "Manage account")
