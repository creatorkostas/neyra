import locale
import math
import sys
import queue
import json
import os
import time
import shutil
from pathlib import Path
import numpy as np
from datetime import datetime
from PySide6.QtCore import Qt, QTimer, QPoint, QPointF, Signal, QSize, QSettings, QObject, Slot, QProcess
from PySide6.QtGui import QColor, QPainter, QPen, QAction, QLinearGradient
from PySide6.QtWidgets import QApplication, QWidget, QSystemTrayIcon, QMenu, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QPushButton, QFrame, QStackedWidget, QLineEdit, QTableWidget, QTableWidgetItem, QMessageBox, QAbstractItemView, QCheckBox, QScrollArea, QFileDialog, QInputDialog
from .audio import Microphone, input_devices
from .audio_monitor import AudioMonitor
from .handsfree_control import HandsFreeController
from .handsfree import DEFAULT_WAKE_PHRASE
from .stt import Transcriber
from .desktop import foreground_app, insert_text, is_wayland
from .speaker_mute import SpeakerMute
from .speech import VOICE, VOICE_CATALOG
from .analytics import AnalyticsPanel
from .text_tools import CHATGPT_STYLE, DEFAULT_CLEANUP_PROMPT, apply_style, apply_voice_commands, clean_text, expand_snippets, load_app_styles
from .system_audio import SystemAudioRecorder
from .ui import THEME, TranscriptFeed, DashboardComboBox, NotetakerPanel, DictationPanel, InputMeter, icon, icon_button, app_icon
from .meeting import bridge_path, validated_words
from . import startup
from .reminders import ReminderStore, snooze_deadline
from .reminders_ui import RemindersPanel, ReminderAlert, due_label
from .assistant_ui import AssistantPanel
from .assistant_features import AssistantFeatures, BackgroundTask
from .home_ui import HomePanel
from .preferences_ui import ShortcutsPanel, DataPanel
from .companion_ui import CompanionController
from .shortcuts import load_bindings, validate_bindings, shortcut_label
from .update import UpdateCheckThread, UpdateDownloadThread, apply_staged_update, is_packaged
from .version import __version__


def load_setting(settings, key, expected, default):
    try:
        value = json.loads(settings.value(key, json.dumps(default)))
        return value if isinstance(value, expected) else default
    except (TypeError, ValueError):
        return default


def load_records(settings, key):
    records = []
    for record in load_setting(settings, key, list, []):
        try:
            if not isinstance(record, dict) or not isinstance(record.get("text"), str):
                continue
            datetime.fromisoformat(record["time"])
            if "pinned" in record:
                record["pinned"] = record["pinned"] is True
            if "tags" in record:
                record["tags"] = [tag for tag in record["tags"] if isinstance(tag, str) and tag.strip()] if isinstance(record["tags"], list) else []
            if key == "meetings":
                record = dict(record)
                record["title"] = record.get("title") if isinstance(record.get("title"), str) else ""
                record["topics"] = [topic for topic in record.get("topics", []) if isinstance(topic, dict) and isinstance(topic.get("name"), str) and isinstance(topic.get("slug"), str)] if isinstance(record.get("topics"), list) else []
                if "words" in record:
                    try:
                        words = validated_words(record["words"], 10_000_000)
                        for clean, original in zip(words, record["words"]):
                            clean["speakers"] = [speaker for speaker in original.get("speakers", []) if isinstance(speaker, int) and not isinstance(speaker, bool) and speaker >= 0] if isinstance(original.get("speakers"), list) else []
                        record["words"] = words
                    except (TypeError, ValueError):
                        record["words"] = []
                record["warnings"] = [message for message in record.get("warnings", []) if isinstance(message, str)] if isinstance(record.get("warnings"), list) else []
            records.append(record)
        except (TypeError, ValueError, KeyError):
            continue
    return records

class Overlay(QWidget):
    cancel_requested = Signal()
    start_requested = Signal()
    stop_requested = Signal()
    toggle_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedSize(410, 128)
        font = self.font()
        font.setPixelSize(14)
        self.setFont(font)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.move(90, 90)
        self.drag_offset = QPoint()
        self.level = 0.0
        self.phase = 0.0
        self._state = "Ready"
        self._text = "Hold Ctrl+Win to dictate"
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.animate)
        self.tick.setInterval(33)
        self.assistant_mode = False
        self.action_button = QPushButton("Cancel", self)
        self.action_button.setGeometry(326, 12, 64, 28)
        self.action_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.action_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_button.clicked.connect(self.cancel_requested.emit)
        self.action_button.hide()
        self.style_button()

    def style_button(self):
        from .themes import color
        self.action_button.setStyleSheet(
            f"QPushButton {{ color: {color('#005bbc')}; background: {color('#f0f3fc')}; border: none; border-radius: 14px; font-size: 12px; padding: 3px; }} "
            f"QPushButton:hover, QPushButton:pressed {{ background: {color('#dceaff')}; }}")

    @property
    def state(self):
        return self._state

    @state.setter
    def state(self, value):
        self._state = value
        self.update()

    @property
    def text(self):
        return self._text

    @text.setter
    def text(self, value):
        self._text = value
        self.update()

    def set_assistant_state(self, state, text=""):
        self.assistant_mode = True
        self.setAccessibleName("Neyra assistant " + state)
        self.setAccessibleDescription(text)
        self.state = state
        self.text = text
        self.action_button.setText("Stop" if state == "Speaking" else "Close" if state in ("Ready", "Error") else "Cancel")
        self.action_button.setAccessibleName(self.action_button.text() + " assistant")
        self.action_button.show()
        self.update()

    def set_plain_mode(self):
        self.assistant_mode = False
        self.action_button.hide()
        self.update()

    def set_level(self, value):
        self.level = value
        if self.isVisible() and not self.tick.isActive() and value > 0.001:
            self.tick.start()

    def showEvent(self, event):
        self.style_button()  # the theme may have changed since the last recording
        self.set_level(self.level)
        super().showEvent(event)

    def hideEvent(self, event):
        self.tick.stop()
        self.level = 0.0
        super().hideEvent(event)

    def animate(self):
        self.phase += 0.14
        self.level *= 0.89
        if self.level < 0.001:
            self.level = 0.0
            self.tick.stop()
        self.update()

    def paintEvent(self, event):
        from .themes import color
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(color("#ffffff")))
        p.setPen(QColor(color("#dde0e7")))
        p.drawRoundedRect(self.rect().adjusted(4, 4, -4, -4), 20, 20)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#e5484d" if self.state == "Error" else "#477dff"))
        p.drawEllipse(22, 22, 8, 8)
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(color("#171c2d")))
        p.drawText(40, 31, f"Neyra   ·   {self.state}")
        font.setBold(False)
        p.setFont(font)
        wave = QLinearGradient(22, 0, 388, 0)
        wave.setColorAt(0, QColor("#8fb4ff"))
        wave.setColorAt(0.5, QColor("#477dff"))
        wave.setColorAt(1, QColor("#a79bff"))
        p.setPen(QPen(wave, 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        amp = min(1.0, self.level * 9.0)
        for i in range(46):
            x = 23 + i * 8.1
            h = 3 + amp * (8 + abs(math.sin(i * 0.72 + self.phase) * math.cos(i * .25)) * 28)
            p.drawLine(QPointF(x, 66 - h / 2), QPointF(x, 66 + h / 2))
        p.setPen(QColor(color("#565a6a")))
        fm = p.fontMetrics()
        p.drawText(22, 105, fm.elidedText(self.text, Qt.TextElideMode.ElideRight if self.assistant_mode else Qt.TextElideMode.ElideLeft, 366))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_offset = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_offset)

class HistoryDashboard(QDialog):
    notetaker_start = Signal()
    notetaker_stop = Signal()
    closed = Signal()
    setup_closed = Signal()
    transcript_ready = Signal(str)
    companion_requested = Signal()
    update_check_requested = Signal()
    voz_settings_changed = Signal()
    history_cleared = Signal()
    transcript_deleted = Signal(object)
    transcript_edited = Signal(object)
    restore_data_requested = Signal(object)

    def __init__(self):
        super().__init__()
        from . import workspace_ui as workspace
        self.setObjectName("dashboard")
        self.setWindowTitle("Neyra")
        self.setWindowIcon(app_icon())
        self.resize(1120, 670)
        self.setMinimumSize(1000, 480)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setSizeGripEnabled(True)
        self.settings = QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope, "Neyra", "Neyra")
        self.shortcuts = load_bindings(self.settings)
        self.capture_busy = False
        self.records = load_records(self.settings, "history")[-500:]
        self.model_states = {"whistle": ("idle", "Whistle loads in the background and recognizes English.", -1),
                             "voz": ("idle", "Voz downloads its model on first use. Select it to start loading.", -1),
                             "cohere": ("idle", "Cohere downloads its model on first use. Select it to start loading.", -1)}
        from .tinyasr import LANGUAGES
        for key, language in LANGUAGES.items():
            self.model_states[key] = ("idle", f"TinyASR {language} downloads on first use.", -1)
        from .themes import apply_theme
        # The stylesheet is applied once, at the end: styling every widget as it is added is slower.
        QApplication.instance().setProperty("neyra_theme", "dark" if self.settings.value("theme", "light") == "dark" else "light")
        root = QVBoxLayout(self)
        root.setContentsMargins(9, 0, 9, 9)
        root.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("windowBar")
        bar.setFixedHeight(34)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(14, 2, 8, 2)
        bar_layout.addStretch()
        self.status_label = QLabel("Ready to dictate")
        self.status_label.setObjectName("muted")
        self.status_label.setMaximumWidth(420)
        bar_layout.addWidget(self.status_label)
        bar_layout.addSpacing(20)
        for name, tip, callback in (
            ("minimize", "Minimize", self.showMinimized),
            ("maximize", "Maximize or restore", self.toggle_maximized),
            ("close", "Close dashboard", self.close),
        ):
            button = icon_button(name, tip)
            button.clicked.connect(callback)
            bar_layout.addWidget(button)
        bar.mousePressEvent = self.begin_window_drag
        root.addWidget(bar)
        main = QHBoxLayout()
        main.setSpacing(6)
        root.addLayout(main, 1)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(12, 4, 12, 18)
        self.sidebar.setMinimumWidth(260)
        side.setSpacing(6)
        brand_row = QHBoxLayout()
        mark = QLabel()
        brand_row.setContentsMargins(10, 0, 0, 0)
        mark.setPixmap(app_icon().pixmap(32, 32))
        brand_row.addWidget(mark)
        brand = QLabel("Neyra")
        brand.setObjectName("brand")
        brand_row.addWidget(brand)
        brand_row.addStretch()
        side.addLayout(brand_row)
        side.addSpacing(18)
        self.nav_buttons = {}
        for index, name in ((9, "Home"), (0, "Notes"), (7, "Reminders"), (8, "Assistant")):
            button = QPushButton(name)
            button.setObjectName("nav")
            button.setProperty("neyra_icon", name.lower())
            button.setIcon(icon(name.lower()))
            button.setIconSize(QSize(20, 20))
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, page=index: self.show_page(page))
            side.addWidget(button)
            self.nav_buttons[index] = button
        self.nav_buttons[9].setChecked(True)
        for name, callback in (("Analytics", lambda: self.show_page(2)), ("Settings", lambda: self.show_page(12))):
            button = QPushButton(name)
            button.setObjectName("nav")
            button.setProperty("neyra_icon", {"Analytics": "insights", "Settings": "settings", "Help": "help"}[name])
            button.setIcon(icon(button.property("neyra_icon")))
            button.setIconSize(QSize(20, 20))
            button.clicked.connect(callback)
            if name == "Settings":
                side.addStretch(1)
            if name in ("Analytics", "Settings"):
                button.setCheckable(True)
                self.nav_buttons[2 if name == "Analytics" else 6] = button
            side.addWidget(button)
        side.addSpacing(8)
        self.dictation_key_hint = QLabel()
        self.assistant_key_hint = QLabel()
        for hint in (self.dictation_key_hint, self.assistant_key_hint):
            hint.setObjectName("muted")
            hint.setWordWrap(True)
            hint.setContentsMargins(18, 0, 0, 0)
            side.addWidget(hint)
        main.addWidget(self.sidebar)
        content = QFrame()
        content.setObjectName("surface")
        body = QVBoxLayout(content)
        body.setContentsMargins(32, 14, 32, 14)
        body.setSpacing(10)
        self.breadcrumb = QPushButton()
        self.breadcrumb.setObjectName("breadcrumb")
        self.breadcrumb.clicked.connect(lambda: self.show_page(12))
        body.addWidget(self.breadcrumb, 0, Qt.AlignmentFlag.AlignLeft)
        header = self.page_header = QHBoxLayout()
        self.heading = QLabel()
        self.heading.setObjectName("heading")
        header.addWidget(self.heading, 1)
        self.note_search = icon_button("search", "Search notes")
        self.note_search.clicked.connect(self.toggle_search)
        header.addWidget(self.note_search)
        self.new_note = icon_button("plus", "Start dictation")
        self.new_note.setObjectName("round")
        self.new_note.setFixedSize(44, 44)
        self.new_note.clicked.connect(self.new_dictation)
        header.addWidget(self.new_note)
        body.addLayout(header)
        self.context_nav = QWidget()
        context = QHBoxLayout(self.context_nav)
        context.setContentsMargins(0, 0, 0, 0)
        self.context_buttons = {}
        self.all_notes = True
        for page, title in ((0, "All"), (1, "Meetings"), (-1, "Dictations")):
            button = QPushButton(title)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.clicked.connect(lambda _=False, i=page: self.filter_notes(i))
            context.addWidget(button)
            self.context_buttons[page] = button
        context.addStretch()
        self.export_notes_button = QPushButton("Export notes")
        self.export_notes_button.setObjectName("textButton")
        self.export_notes_button.clicked.connect(self.export_notes_file)
        context.addWidget(self.export_notes_button)
        body.addWidget(self.context_nav)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        main.addWidget(content, 1)

        # Dictation history
        dictation = QWidget()
        dictation_layout = QVBoxLayout(dictation)
        dictation_layout.setContentsMargins(0, 0, 0, 0)
        dictation_layout.setSpacing(20)
        self.capture = DictationPanel()
        self.capture.settings_requested.connect(lambda: self.open_voice(self.mic_choice))
        dictation_layout.addWidget(self.capture)
        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(24)
        feed = QVBoxLayout()
        feed.setSpacing(0)
        search_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search your transcriptions")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedHeight(36)
        self.search_input.hide()
        search_row.addWidget(self.search_input, 1)

        self.clear_history_button = QPushButton("Clear history")
        self.clear_history_button.setObjectName("textButton")
        self.clear_history_button.clicked.connect(self.clear_history)
        search_row.addWidget(self.clear_history_button)
        feed.addLayout(search_row)
        self.items = TranscriptFeed()
        self.items.show_first_date = False
        self.items.open_meeting.connect(lambda record: self.notetaker.open_meeting(record))
        self.items.delete_requested.connect(self.delete_transcript)
        self.items.edit_requested.connect(self.edit_transcript)
        self.items.pin_requested.connect(self.toggle_pin)
        self.items.tags_requested.connect(self.edit_tags)
        self.items.correction_requested.connect(self.correct_from_note)
        self.items.word_requested.connect(self.word_from_note)
        self.search_input.textChanged.connect(self.search_history)
        feed.addWidget(self.items, 1)
        columns.addLayout(feed, 1)
        dictation_layout.addLayout(columns, 1)
        self.pages.addWidget(dictation)

        # Meeting notes
        self.meeting_records = load_records(self.settings, "meetings")[-100:]
        show_intro = not self.settings.value("notetaker_intro_dismissed", False, type=bool)
        self.notetaker = NotetakerPanel(self.meeting_records, show_intro=show_intro)
        for toggle, key, default in ((self.notetaker.speaker_toggle, "speakers", False), (self.notetaker.cleanup_toggle, "cleanup", False), (self.notetaker.organize_toggle, "organize", True)):
            toggle.setChecked(self.settings.value(f"meeting_{key}", default, type=bool))
        language_index = self.notetaker.language_choice.findData(self.settings.value("meeting_language", "en"))
        self.notetaker.language_choice.setCurrentIndex(max(0, language_index))
        self.notetaker.options_changed.connect(self.save_meeting_options)
        self.notetaker.record_updated.connect(self.save_meetings)
        self.notetaker.start_requested.connect(self.notetaker_start.emit)
        self.notetaker.stop_requested.connect(self.notetaker_stop.emit)
        self.notetaker.settings_requested.connect(lambda: self.open_voice())
        self.notetaker.delete_requested.connect(self.delete_meeting)
        self.notetaker.intro_dismissed.connect(lambda: self.settings.setValue("notetaker_intro_dismissed", True))
        self.notetaker_status = self.notetaker.status
        self.meeting_view = workspace.meeting(self)
        self.pages.addWidget(self.meeting_view)

        self.analytics_usage = {}
        self.analytics_panel = AnalyticsPanel()
        self.pages.addWidget(workspace.analytics(self))

        # Personal dictionary
        dictionary = QWidget()
        dictionary_layout = QVBoxLayout(dictionary)
        dictionary_layout.addWidget(QLabel("Names and technical terms guide Whistle and TinyASR recognition. Voz and Cohere do not support dictionary hints."))
        word_row = QHBoxLayout()
        self.dictionary_input = QLineEdit()
        self.dictionary_input.setPlaceholderText("Word or phrase")
        add_word = QPushButton("Add word")
        add_word.setObjectName("primary")
        add_word.clicked.connect(self.add_dictionary_word)
        self.dictionary_input.returnPressed.connect(self.add_dictionary_word)
        word_row.addWidget(self.dictionary_input, 1)
        word_row.addWidget(add_word)
        dictionary_layout.addLayout(word_row)
        self.dictionary_items = QListWidget()
        self.dictionary_items.addItems(self.dictionary_words())
        dictionary_layout.addWidget(self.dictionary_items, 1)
        remove_word = QPushButton("Remove selected")
        remove_word.clicked.connect(self.remove_dictionary_word)
        dictionary_layout.addWidget(remove_word, 0, Qt.AlignmentFlag.AlignRight)
        corrections = QLabel("Vocabulary corrections")
        corrections.setObjectName("sectionTitle")
        dictionary_layout.addWidget(corrections)
        correction_hint = QLabel("Replace a misheard word or phrase in new dictations. Works with both engines; meeting timestamps stay unchanged.")
        correction_hint.setObjectName("muted")
        correction_hint.setWordWrap(True)
        dictionary_layout.addWidget(correction_hint)
        self.corrections_table = QTableWidget(0, 2)
        self.corrections_table.setAccessibleName("Vocabulary corrections")
        self.corrections_table.setHorizontalHeaderLabels(["Heard as", "Write as"])
        self.corrections_table.horizontalHeader().setStretchLastSection(True)
        self.corrections_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.corrections_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        dictionary_layout.addWidget(self.corrections_table, 1)
        correction_row = QHBoxLayout()
        self.correction_heard = QLineEdit()
        self.correction_heard.setPlaceholderText("Heard as, e.g. near a")
        self.correction_written = QLineEdit()
        self.correction_written.setPlaceholderText("Write as, e.g. Neyra")
        save_correction = QPushButton("Save correction")
        save_correction.setObjectName("primary")
        save_correction.clicked.connect(self.save_correction)
        self.correction_written.returnPressed.connect(self.save_correction)
        correction_row.addWidget(self.correction_heard, 1)
        correction_row.addWidget(self.correction_written, 1)
        correction_row.addWidget(save_correction)
        dictionary_layout.addLayout(correction_row)
        remove_correction = QPushButton("Remove correction")
        remove_correction.clicked.connect(self.remove_correction)
        dictionary_layout.addWidget(remove_correction, 0, Qt.AlignmentFlag.AlignRight)
        self.corrections_table.itemSelectionChanged.connect(self.select_correction)
        self.refresh_corrections()
        self.pages.addWidget(workspace.dictionary(self, dictionary))

        # Spoken snippets
        snippets_page = QWidget()
        snippets_layout = QVBoxLayout(snippets_page)
        snippets_layout.addWidget(QLabel("Say a trigger phrase and Neyra expands it after transcription."))
        self.snippets_table = QTableWidget(0, 2)
        self.snippets_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.snippets_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.snippets_table.setHorizontalHeaderLabels(["Spoken trigger", "Expanded text"])
        trigger_width = self.snippets_table.fontMetrics().horizontalAdvance("Spoken trigger") + 48
        self.snippets_table.setColumnWidth(0, max(180, trigger_width))
        self.snippets_table.horizontalHeader().setStretchLastSection(True)
        snippets_layout.addWidget(self.snippets_table, 1)
        snippet_row = QHBoxLayout()
        self.snippet_trigger = QLineEdit()
        self.snippet_trigger.setPlaceholderText("Trigger phrase")
        self.snippet_text = QLineEdit()
        self.snippet_text.setPlaceholderText("Text to insert")
        add_snippet = QPushButton("Add snippet")
        add_snippet.setObjectName("primary")
        add_snippet.clicked.connect(self.add_snippet)
        snippet_row.addWidget(self.snippet_trigger)
        snippet_row.addWidget(self.snippet_text, 1)
        snippet_row.addWidget(add_snippet)
        snippets_layout.addLayout(snippet_row)
        remove_snippet = QPushButton("Remove selected")
        remove_snippet.clicked.connect(self.remove_snippet)
        snippets_layout.addWidget(remove_snippet, 0, Qt.AlignmentFlag.AlignRight)
        self.refresh_snippets()
        self.snippet_view = workspace.snippets(self, snippets_page)
        self.pages.addWidget(self.snippet_view)

        # Output style
        self.style_choice = DashboardComboBox()
        self.style_choice.addItems(["Natural", "Clean up speech", "Formal", CHATGPT_STYLE])
        self.style_choice.setCurrentText(self.settings.value("style", "Clean up speech"))
        self.style_choice.currentTextChanged.connect(lambda value: self.settings.setValue("style", value))
        self.pages.addWidget(workspace.formatting(self))
        self.settings_group = "Voice"
        self.voice_view = self.create_settings_page()
        self.pages.addWidget(self.voice_view)
        self.reminders = RemindersPanel()
        self.pages.addWidget(self.reminders)
        self.assistant_panel = AssistantPanel()
        self.assistant_view = workspace.assistant(self)
        self.pages.addWidget(self.assistant_view)
        self.home_reminders = []
        self.home = HomePanel(self.capture)
        self.pages.addWidget(self.home)
        self.home.navigate.connect(self.show_page)
        self.capture.search.clicked.connect(self.search_notes)
        self.home.remind.connect(self.speak_home_reminder)
        self.home.meeting.connect(self.start_home_meeting)
        self.home.ask_notes.connect(self.open_note_question)
        self.reminders.records_changed.connect(self.refresh_home)
        self.shortcut_panel = ShortcutsPanel(self.settings)
        self.pages.addWidget(workspace.shortcuts(self))
        self.data_panel = DataPanel()
        self.pages.addWidget(workspace.data(self))
        self.pages.addWidget(workspace.settings(self))
        self.data_panel.export_requested.connect(self.export_notes_file)
        self.data_panel.backup_requested.connect(self.backup_file)
        self.data_panel.restore_requested.connect(self.restore_file)

        self.items.refresh(self.records)
        self.refresh_notes_state()
        self.set_shortcut_hints(self.shortcuts)
        self.show_page(9)
        self.capture.record_button.setFocus(Qt.FocusReason.OtherFocusReason)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        for field in self.findChildren(QLineEdit):
            field.setAccessibleName(field.placeholderText())
        for label in self.findChildren(QLabel):
            if len(label.text()) > 80:
                label.setWordWrap(True)
        apply_theme(self, self.settings.value("theme", "light"))

    def create_settings_page(self):
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        page.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(16)

        self.settings_cards = []

        def card(title, description, group):
            frame = QFrame()
            self.settings_cards.append((frame, group))
            frame.setObjectName("settingsCard")
            box = QVBoxLayout(frame)
            box.setContentsMargins(22, 18, 22, 18)
            box.setSpacing(10)
            heading = QLabel(title)
            heading.setObjectName("sectionTitle")
            box.addWidget(heading)
            note = QLabel(description)
            note.setObjectName("muted")
            note.setWordWrap(True)
            box.addWidget(note)
            layout.addWidget(frame)
            return box

        from .themes import apply_theme
        appearance = card("Theme", "Choose a light or dark workspace. Your choice is saved.", "General")
        self.theme_button = QPushButton("Use light theme" if self.settings.value("theme", "light") == "dark" else "Use dark theme")
        def toggle_theme():
            theme = "light" if self.settings.value("theme", "light") == "dark" else "dark"
            self.settings.setValue("theme", theme)
            apply_theme(self, theme)
            self.theme_button.setText("Use light theme" if theme == "dark" else "Use dark theme")
        self.theme_button.clicked.connect(toggle_theme)
        appearance.addWidget(self.theme_button)
        from .preferences_ui import ProviderPanel
        provider = card("Assistant provider", "Needle 3 handles local tool requests independently of the assistant.", "AI")
        self.provider_panel = ProviderPanel(self.settings)
        provider.addWidget(self.provider_panel)

        microphone = card("Microphone", "Choose the input used for dictation and meetings. Test it without saving any audio.", "Voice")
        self.microphone_card = microphone.parentWidget()
        row = QHBoxLayout()
        self.mic_choice = DashboardComboBox()
        self.mic_choice.setAccessibleName("Microphone")
        row.addWidget(self.mic_choice, 1)
        self.refresh_mics_button = icon_button("refresh", "Refresh microphones")
        row.addWidget(self.refresh_mics_button)
        microphone.addLayout(row)
        meter_row = QHBoxLayout()
        self.test_mic_button = QPushButton("Test microphone")
        meter_row.addWidget(self.test_mic_button)
        self.input_meter = InputMeter()
        meter_row.addWidget(self.input_meter, 1)
        microphone.addLayout(meter_row)
        self.mic_status = QLabel("The meter lights up while testing or recording.")
        self.mic_status.setObjectName("settingStatus")
        self.mic_status.setTextFormat(Qt.TextFormat.PlainText)
        self.mic_status.setWordWrap(True)
        microphone.addWidget(self.mic_status)
        self.refresh_microphones()
        self.mic_choice.currentIndexChanged.connect(lambda _: self.settings.setValue("microphone", self.mic_choice.currentText() if self.mic_choice.currentData() is not None else ""))

        self.mute_while_speaking_toggle = QCheckBox("Mute PC audio while I speak")
        self.mute_while_speaking_toggle.setChecked(self.settings.value("mute_while_speaking", True, type=bool))
        self.mute_while_speaking_toggle.toggled.connect(lambda value: self.settings.setValue("mute_while_speaking", value))
        microphone.addWidget(self.mute_while_speaking_toggle)

        engine = card("Speech model", "Whistle and TinyASR show live text. Voz (25 languages) and Cohere (14) return text when you stop recording.", "Voice")
        self.speech_model_card = engine.parentWidget()
        self.engine_choice = DashboardComboBox()
        self.engine_choice.setAccessibleName("Transcription engine")
        self.engine_choice.addItem("Whistle · Lightweight, live English text", "whistle")
        self.engine_choice.addItem("Voz · Multilingual, final transcript", "voz")
        if sys.platform != "darwin":  # its engine is Vulkan only
            self.engine_choice.addItem("Cohere · Multilingual, final transcript", "cohere")
            from .tinyasr import LANGUAGES
            for key, language in LANGUAGES.items():
                self.engine_choice.addItem(f"TinyASR · {language}, live text", key)
        saved_engine = self.settings.value("transcription_engine", "whistle")
        engine_index = self.engine_choice.findData(saved_engine)
        self.engine_choice.setCurrentIndex(engine_index if engine_index >= 0 else 0)
        self.engine_choice.currentIndexChanged.connect(
            lambda _: self.settings.setValue("transcription_engine", self.engine_choice.currentData()))
        self.engine_choice.currentIndexChanged.connect(self.refresh_model_status)
        engine.addWidget(self.engine_choice)
        self.tiny_open = QPushButton("Open TinyASR transcript")
        engine.addWidget(self.tiny_open)
        self.model_status_label = QLabel()
        self.model_status_label.setObjectName("settingStatus")
        self.model_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.model_status_label.setWordWrap(True)
        engine.addWidget(self.model_status_label)
        self.retry_model_button = QPushButton("Load / retry model")
        self.manage_downloads_button = QPushButton("Manage downloads…")
        actions = QHBoxLayout()
        actions.addWidget(self.retry_model_button)
        actions.addWidget(self.manage_downloads_button)
        actions.addStretch()
        engine.addLayout(actions)
        requirements = QLabel("Models download on first use. Cohere needs Vulkan. TinyASR requires a discrete Vulkan GPU. Auto downloads both language packs and TinyLID (about 72 MB total).")
        requirements.setWordWrap(True)
        engine.addWidget(requirements)
        from .voz import runtime_choices
        self.voz_runtime_choice = DashboardComboBox()
        self.voz_runtime_choice.setAccessibleName("Model runtime")
        for label, value in runtime_choices():
            self.voz_runtime_choice.addItem(label, value)
        self.voz_unload_choice = DashboardComboBox()
        self.voz_unload_choice.setAccessibleName("Unload model when idle")
        self.voz_unload_choice.setToolTip("Frees the memory the model uses. It reloads when you start recording.")
        for minutes in (0, 1, 5, 15, 30, 60):
            label = "Unlimited (keep loaded)" if not minutes else f"{minutes} minute" + ("s" if minutes > 1 else "")
            self.voz_unload_choice.addItem(label, str(minutes))
        for label, choice, key, default in (("Model runtime", self.voz_runtime_choice, "voz_runtime", "auto"),
                                            ("Unload model after idle for", self.voz_unload_choice, "voz_unload_minutes", "0")):
            choice.setCurrentIndex(max(0, choice.findData(str(self.settings.value(key, default)))))
            choice.currentIndexChanged.connect(lambda _, choice=choice, key=key: (
                self.settings.setValue(key, choice.currentData()), self.voz_settings_changed.emit()))
            voz_row = QHBoxLayout()
            voz_row.addWidget(QLabel(label))
            voz_row.addWidget(choice, 1)
            engine.addLayout(voz_row)
        overrides = [name for name in ("NEYRA_VOZ_DEVICE", "NEYRA_VOZ_ONNX_PROVIDER") if os.environ.get(name)]
        if overrides:
            self.voz_runtime_choice.setEnabled(False)
            self.voz_runtime_choice.setToolTip(f"Set by the {overrides[0]} environment variable.")
        attribution = QLabel('Voz is powered by <a href="https://desertant.com">Desert Ant Labs</a>.')
        attribution.setOpenExternalLinks(True)
        engine.addWidget(attribution)
        self.refresh_model_status()

        desktop = card("Startup & tray", "Keep Neyra available in the system tray. Login startup uses your current app location.", "General")
        self.autostart_toggle = QCheckBox("Start Neyra at login")
        try:
            self.autostart_toggle.setChecked(startup.is_enabled())
        except OSError:
            self.autostart_toggle.setEnabled(False)
        self.autostart_toggle.toggled.connect(self.change_autostart)
        desktop.addWidget(self.autostart_toggle)
        self.close_to_tray_toggle = QCheckBox("Keep running in the tray when I close the window")
        self.close_to_tray_toggle.setChecked(self.settings.value("close_to_tray", True, type=bool))
        self.close_to_tray_toggle.toggled.connect(lambda value: self.settings.setValue("close_to_tray", value))
        desktop.addWidget(self.close_to_tray_toggle)
        self.desktop_status = QLabel("Autostart opens in the tray when your desktop supports a tray icon.")
        self.desktop_status.setObjectName("settingStatus")
        self.desktop_status.setWordWrap(True)
        desktop.addWidget(self.desktop_status)

        updates = card("Updates", f"Current version: {__version__}", "General")
        self.check_updates_button = QPushButton("Check for updates")
        self.check_updates_button.clicked.connect(self.update_check_requested.emit)
        updates.addWidget(self.check_updates_button, 0, Qt.AlignmentFlag.AlignLeft)

        spoken = card("Assistant voice", "Piper reads replies locally. Its English voice downloads once on first use.", "Voice")
        self.spoken_answers_toggle = QCheckBox("Read assistant answers aloud")
        self.spoken_answers_toggle.setChecked(self.settings.value("spoken_assistant_answers", True, type=bool))
        self.spoken_answers_toggle.toggled.connect(lambda value: self.settings.setValue("spoken_assistant_answers", value))
        spoken.addWidget(self.spoken_answers_toggle)
        voice_row = QHBoxLayout()
        voice_row.addWidget(QLabel("Voice"))
        self.piper_voice_choice = DashboardComboBox()
        for identity, details in VOICE_CATALOG.items():
            self.piper_voice_choice.addItem(details["label"], identity)
        self.piper_voice_choice.setCurrentIndex(max(0, self.piper_voice_choice.findData(self.settings.value("piper_voice", VOICE))))
        self.piper_voice_choice.setAccessibleName("Piper voice")
        voice_row.addWidget(self.piper_voice_choice, 1)
        self.preview_voice_button = QPushButton("Preview voice")
        voice_row.addWidget(self.preview_voice_button)
        spoken.addLayout(voice_row)
        speed_row = QHBoxLayout()
        speed_row.addWidget(QLabel("Speaking speed"))
        self.piper_speed_choice = DashboardComboBox()
        for value in (0.75, 0.9, 1.0, 1.1, 1.25, 1.5):
            self.piper_speed_choice.addItem(f"{value:g}×" + (" · Normal" if value == 1 else ""), value)
        try:
            saved_speed = float(self.settings.value("piper_speed", 1.0))
        except (TypeError, ValueError):
            saved_speed = 1.0
        speed_index = self.piper_speed_choice.findData(saved_speed)
        self.piper_speed_choice.setCurrentIndex(speed_index if speed_index >= 0 else self.piper_speed_choice.findData(1.0))
        self.piper_speed_choice.setAccessibleName("Piper speaking speed")
        speed_row.addWidget(self.piper_speed_choice)
        speed_row.addStretch()
        spoken.addLayout(speed_row)
        self.translation_voice_toggle = QCheckBox("Use a matching voice for supported translations")
        self.translation_voice_toggle.setChecked(self.settings.value("translation_voice", True, type=bool))
        self.translation_voice_toggle.toggled.connect(lambda value: self.settings.setValue("translation_voice", value))
        spoken.addWidget(self.translation_voice_toggle)
        self.conversation_memory_toggle = QCheckBox("Remember recent conversation for 10 minutes")
        self.conversation_memory_toggle.setChecked(self.settings.value("conversation_memory", True, type=bool))
        self.conversation_memory_toggle.toggled.connect(lambda value: self.settings.setValue("conversation_memory", value))
        spoken.addWidget(self.conversation_memory_toggle)
        self.clear_conversation_button = QPushButton("Clear conversation")
        spoken.addWidget(self.clear_conversation_button, 0, Qt.AlignmentFlag.AlignLeft)

        hands_free = card("Hands-free assistant", "Say the wake phrase, then your request. Pause to send it automatically.", "Voice")
        self.hands_free_toggle = QCheckBox("Always listen for a wake phrase")
        self.hands_free_toggle.setChecked(self.settings.value("hands_free_enabled", False, type=bool))
        hands_free.addWidget(self.hands_free_toggle)
        wake_row = QHBoxLayout()
        wake_row.addWidget(QLabel("Wake phrase"))
        saved_phrase = self.settings.value("wake_phrase", DEFAULT_WAKE_PHRASE)
        self.wake_phrase_input = QLineEdit(saved_phrase if isinstance(saved_phrase, str) else DEFAULT_WAKE_PHRASE)
        self.wake_phrase_input.setMaxLength(64)
        self.wake_phrase_input.setAccessibleName("English wake phrase")
        wake_row.addWidget(self.wake_phrase_input, 1)
        hands_free.addLayout(wake_row)
        pause_row = QHBoxLayout()
        pause_row.addWidget(QLabel("Pause before sending"))
        self.hands_free_pause = DashboardComboBox()
        self.hands_free_pause.setAccessibleName("Hands-free pause before sending")
        for seconds in (1.0, 1.5, 2.0, 3.0):
            self.hands_free_pause.addItem(f"{seconds:g} seconds", seconds)
        try:
            saved_pause = float(self.settings.value("hands_free_pause", 1.5))
        except (TypeError, ValueError):
            saved_pause = 1.5
        pause_index = self.hands_free_pause.findData(saved_pause)
        self.hands_free_pause.setCurrentIndex(pause_index if pause_index >= 0 else 1)
        pause_row.addWidget(self.hands_free_pause)
        pause_row.addStretch()
        hands_free.addLayout(pause_row)
        self.hands_free_status = QLabel("Off. Wake detection runs locally and does not save ambient speech. Anyone nearby can use the wake phrase.")
        self.hands_free_status.setObjectName("settingStatus")
        self.hands_free_status.setWordWrap(True)
        self.hands_free_status.setTextFormat(Qt.TextFormat.PlainText)
        hands_free.addWidget(self.hands_free_status)
        self.hands_free_retry_button = QPushButton("Restart listening")
        hands_free.addWidget(self.hands_free_retry_button, 0, Qt.AlignmentFlag.AlignLeft)

        account_usage = card("ChatGPT account", "Current plan limits are managed by ChatGPT.", "AI")
        self.account_five_hour_usage = QLabel("5-hour · Not connected")
        self.account_weekly_usage = QLabel("Weekly · Not connected")
        account_usage.addWidget(self.account_five_hour_usage)
        account_usage.addWidget(self.account_weekly_usage)
        account_link = QLabel('<a href="https://chatgpt.com/settings/usage">View account limits in ChatGPT ↗</a>')
        account_link.setOpenExternalLinks(True)
        account_usage.addWidget(account_link)

        privacy = card("Local history", "Keep up to 500 dictations on this computer. Meeting notes are saved separately in Notetaker.", "Data")
        self.save_history_toggle = QCheckBox("Save new dictations to history")
        self.save_history_toggle.setChecked(self.settings.value("save_history", True, type=bool))
        self.save_history_toggle.toggled.connect(lambda value: self.settings.setValue("save_history", value))
        privacy.addWidget(self.save_history_toggle)
        clear = QPushButton("Clear dictation history")
        clear.setObjectName("danger")
        clear.clicked.connect(self.clear_history)
        privacy.addWidget(clear, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return page

    def refresh_microphones(self):
        saved = self.settings.value("microphone", "")
        self.mic_choice.blockSignals(True)
        self.mic_choice.clear()
        self.mic_choice.addItem("System default", None)
        try:
            for device, name in input_devices():
                self.mic_choice.addItem(name, device)
            index = self.mic_choice.findText(saved) if saved else 0
            if index < 0:
                self.mic_choice.addItem(saved, "missing")
                index = self.mic_choice.count() - 1
                self.mic_status.setText("Your saved microphone is unavailable. Reconnect it or choose another input.")
            else:
                self.mic_status.setText("The meter lights up while testing or recording.")
            self.mic_choice.setCurrentIndex(index)
        except Exception as exc:
            if saved:
                self.mic_choice.addItem(saved, "missing")
                self.mic_choice.setCurrentIndex(1)
            self.mic_status.setText(f"Could not list microphones: {exc}")
        finally:
            self.mic_choice.blockSignals(False)

    def selected_microphone(self):
        device = self.mic_choice.currentData()
        if device == "missing":
            raise RuntimeError("Your selected microphone is unavailable. Choose another input in Settings.")
        return device

    def change_autostart(self, enabled):
        try:
            startup.set_enabled(enabled)
            self.desktop_status.setText("Neyra will start at login." if enabled else "Login startup is off.")
        except (OSError, RuntimeError) as exc:
            self.autostart_toggle.blockSignals(True)
            self.autostart_toggle.setChecked(not enabled)
            self.autostart_toggle.blockSignals(False)
            self.desktop_status.setText(f"Could not change login startup: {exc}")

    @Slot(str, str, str, int)
    def set_model_status(self, model, state, detail, percent=-1):
        self.model_states[model] = (state, detail, percent)
        if self.engine_choice.currentData() == model:
            self.refresh_model_status()

    def refresh_model_status(self, *_):
        model = self.engine_choice.currentData()
        state, detail, percent = self.model_states[model]
        self.capture.set_model_status(model, state, detail, percent)
        self.model_status_label.setText(detail)
        tiny = model.startswith("tiny_")
        self.tiny_open.setVisible(tiny)
        if not (os.environ.get("NEYRA_VOZ_DEVICE") or os.environ.get("NEYRA_VOZ_ONNX_PROVIDER")):
            self.voz_runtime_choice.setEnabled(not tiny)
            self.voz_runtime_choice.setToolTip("TinyASR uses Vulkan only." if tiny else "")
        self.retry_model_button.setEnabled(state not in ("loading", "downloading", "transcribing", "ready"))

    def set_capture_busy(self, busy):
        self.capture_busy = busy
        self.shortcut_panel.set_busy(busy)
        self.data_panel.set_busy(busy)
        self.export_notes_button.setEnabled(not busy)
        for control in (self.mic_choice, self.refresh_mics_button, self.test_mic_button, self.engine_choice,
                        self.manage_downloads_button):
            control.setEnabled(not busy)
        if busy:
            self.retry_model_button.setEnabled(False)
        else:
            self.refresh_model_status()

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def show_settings_group(self, group):
        self.settings_group = group
        for frame, name in self.settings_cards:
            frame.setVisible(name == group)

    def show_setup(self):
        from .setup_ui import SetupDialog
        self.setup_dialog = SetupDialog(self)
        self.setup_dialog.open()

    def show_page(self, index):
        if index == 6:
            self.show_settings_group(self.settings_group)
        self.pages.setCurrentIndex(index)
        from .workspace_ui import Overview
        current = self.pages.currentWidget()
        if isinstance(current, Overview):
            current.setCurrentIndex(0)
        if index == 1 and (self.notetaker.state != "idle" or not self.notetaker.retry_button.isHidden()):
            self.meeting_view.show_section("all")
        self.heading.setVisible(index != 9)
        title = ("Notes", "Meeting notes", "Analytics", "Dictionary", "Snippets", "Formatting",
                 self.settings_group, "Reminders", "Assistant", "Home", "Shortcuts", "Data & backup", "Settings")[index]
        self.heading.setText(title)
        group = 0 if index in (0, 1) else 6 if index in (3, 4, 5, 6, 10, 11, 12) else index
        from .themes import color
        for i, button in self.nav_buttons.items():
            button.setChecked(i == group)
            button.setIcon(icon(button.property("neyra_icon"), color=color("#005bbc") if i == group else None))
        self.breadcrumb.setVisible(group == 6 and index != 12)
        self.breadcrumb.setText("Settings    ›    " + title.replace("&", "&&"))
        self.context_nav.setVisible(index == 0)
        self.note_search.setVisible(index == 0)
        self.new_note.setVisible(index == 0)
        self.add_snippet_button.setVisible(index == 4)
        self.assistant_tools.setVisible(index == 8)
        if index == 0:
            self.filter_notes(0)
        if index == 9:
            self.refresh_home()
        elif index == 2:
            self.refresh_analytics()

    def open_voice(self, field=None):
        """Open the settings group holding field (Voice by default) and scroll to it."""
        self.settings_group = next((group for frame, group in self.settings_cards
                                    if field is not None and frame.isAncestorOf(field)), "Voice")
        self.show_page(6)
        self.voice_view.widget().layout().activate()
        if field is None:
            self.voice_view.verticalScrollBar().setValue(0)
        else:
            field.setFocus()
            self.voice_view.ensureWidgetVisible(field)

    def filter_notes(self, index):
        if index == 1:
            self.show_page(1)
            return
        self.all_notes = index == 0
        for i, button in self.context_buttons.items():
            button.setChecked(i == index)
        meetings = self.meeting_records if self.all_notes else []
        if self.items.meetings is not meetings:
            self.items.meetings = meetings
            self.items.refresh(self.records)
        self.clear_history_button.setVisible(not self.all_notes)

    def search_notes(self):
        self.show_page(0)
        self.search_input.show()
        self.search_input.setFocus()

    def new_dictation(self):
        self.show_page(9)
        if self.capture.session_state in ("idle", "error"):
            self.capture.record_button.click()

    def open_assistant(self, tab):
        self.show_page(8)
        self.assistant_view.open()
        self.assistant_panel.tabs.setCurrentIndex(tab)

    def open_note_question(self):
        self.open_assistant(2)
        self.assistant_panel.question.setFocus()

    def new_reminder(self):
        self.show_page(7)
        self.reminders.form.show()
        self.reminders.command.setFocus()

    def speak_home_reminder(self):
        self.show_page(7)
        self.reminders.form.show()
        self.reminders.speak_requested.emit()

    def start_home_meeting(self):
        self.show_page(1)
        self.notetaker_start.emit()

    def refresh_home(self, reminders=None):
        if reminders is not None:
            self.home_reminders = list(reminders)
        self.home.refresh(self.records, self.meeting_records, self.home_reminders)
        if self.pages.currentIndex() == 2:
            self.refresh_analytics()

    def set_shortcut_hints(self, bindings):
        self.shortcuts = dict(bindings)
        label = lambda action: shortcut_label(bindings, action)
        verb = "Press" if self.settings.value("dictation_mode", "hold") == "toggle" else "Hold"
        self.dictation_key_hint.setText(f"Dictate · {verb} {label('dictation')}")
        self.assistant_key_hint.setText(f"Assistant · Hold {label('assistant')}")
        self.capture.shortcut_hint = "Record here, or dictate into another app."
        if self.capture.session_state == "idle":
            self.capture.detail.setText(self.capture.shortcut_hint)
        self.reminders.shortcut_hint.setText('Say "remind me in an hour to take out the garbage", or type it below.')
        self.assistant_panel.command_hint.setText('Speak naturally with local Needle 3 tools. Try "summarize selected text" or "daily briefing".')
        self.assistant_panel.selection_hint.setText('Ask the assistant to explain, summarize, or translate selected text. You can also paste below.')

    def export_notes_file(self):
        if self.capture_busy:
            return
        path, selected = QFileDialog.getSaveFileName(self, "Export notes", "Neyra-notes.md", "Markdown (*.md);;Plain text (*.txt)")
        if not path:
            return
        from .data_transfer import export_notes, write_text_atomic
        target = Path(path)
        if not target.suffix:
            target = target.with_suffix(".txt" if "*.txt" in selected else ".md")
        try:
            if target.suffix.lower() not in (".md", ".txt"):
                raise ValueError("Choose a .md or .txt file.")
            write_text_atomic(target, export_notes(self.records, self.meeting_records, markdown=target.suffix.lower() == ".md"))
            self.data_panel.status.setText(f"Notes exported to {target}")
            self.status_label.setText(f"Notes exported: {target.name}")
        except (OSError, ValueError) as exc:
            self.data_panel.status.setText(f"Export failed: {exc}")
            self.status_label.setText("Notes could not be exported. See Data & backup.")

    def backup_file(self):
        if self.capture_busy:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Create backup", "Neyra-backup.json", "Neyra backup (*.json)")
        if not path:
            return
        from .data_transfer import create_backup, write_text_atomic
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            write_text_atomic(path, json.dumps(create_backup(self.settings), ensure_ascii=False, allow_nan=False, indent=2) + "\n")
            self.data_panel.status.setText(f"Backup saved to {path}")
        except (OSError, ValueError) as exc:
            self.data_panel.status.setText(f"Backup failed: {exc}")

    def restore_file(self):
        if self.capture_busy:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Restore backup", "", "Neyra backup (*.json)")
        if not path:
            return
        from .data_transfer import validate_backup
        try:
            with open(path, "rb") as backup:
                raw = backup.read(64 * 1024 * 1024 + 1)
            if len(raw) > 64 * 1024 * 1024:
                raise ValueError("Choose a backup smaller than 64 MiB.")
            payload = json.loads(raw.decode("utf-8"))
            validate_backup(payload)
            data = payload["data"]
            message = (f'Replace local data with {len(data["history"])} dictations, '
                       f'{len(data["meetings"])} meeting notes, {len(data["reminders"])} reminders, '
                       'vocabulary, agenda, and portable settings?\n\n'
                       'This replaces the included data and settings. Create a backup first if you want to keep them. '
                       'Neyra will quit after restoration. Reopen it to use the restored data.')
            if QMessageBox.question(self, "Replace data from backup?", message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                self.restore_data_requested.emit(payload)
        except (OSError, ValueError, UnicodeError) as exc:
            self.data_panel.status.setText(f"Restore failed: {exc}")

    def toggle_maximized(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def resizeEvent(self, event):
        super().resizeEvent(event)

    def search_history(self, text):
        self.items.refresh(query=text)

    def begin_window_drag(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.windowHandle():
            self.windowHandle().startSystemMove()

    def show_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Using Neyra")
        dialog.setWindowIcon(app_icon())
        dialog.setStyleSheet(self.styleSheet())
        dialog.resize(560, 620)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(16)
        heading = QLabel("Make room for your voice")
        heading.setObjectName("heading")
        heading.setWordWrap(True)
        layout.addWidget(heading)
        intro = QLabel("Your shortcuts, notes, and reminders in one place.")
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(16)
        card = QFrame()
        card.setObjectName("settingsCard")
        shortcuts = QVBoxLayout(card)
        shortcuts.setContentsMargins(18, 16, 18, 16)
        shortcuts.setSpacing(14)
        for action, title, detail in (
            ("dictation", "Dictate anywhere", "Speak and your text is pasted. Choose hold or toggle in Settings → General → Shortcuts."),
            ("assistant", "Ask your assistant", "Hold to speak an assistant command."),
        ):
            row = QHBoxLayout()
            text = QVBoxLayout()
            name = QLabel(title)
            name.setStyleSheet("font-weight: 600;")
            text.addWidget(name)
            hint = QLabel(detail)
            hint.setObjectName("muted")
            hint.setWordWrap(True)
            text.addWidget(hint)
            row.addLayout(text, 1)
            key = QLabel(shortcut_label(self.shortcuts, action))
            key.setObjectName("keycap")
            row.addWidget(key)
            shortcuts.addLayout(row)
        body.addWidget(card)
        for title, detail in (
            ("Make it yours", "Change key combinations in Settings → General → Shortcuts. Snooze or complete tasks in Reminders → Actions."),
            ("Keep your words", "Export from Notes. Create or restore a backup in Settings → Data → Data & backup."),
            ("Stay connected", "Keep Neyra running in the tray for on-time notifications. Only text you choose to send is shared with ChatGPT."),
        ):
            name = QLabel(title)
            name.setObjectName("sectionTitle")
            body.addWidget(name)
            hint = QLabel(detail)
            hint.setObjectName("muted")
            hint.setWordWrap(True)
            body.addWidget(hint)
        body.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        footer = QHBoxLayout()
        setup = QPushButton("Run setup again")
        setup.setAutoDefault(False)
        setup.clicked.connect(lambda: dialog.done(2))
        footer.addWidget(setup)
        footer.addStretch()
        done = QPushButton("Got it")
        done.setObjectName("primary")
        done.setDefault(True)
        done.clicked.connect(dialog.accept)
        footer.addWidget(done)
        layout.addLayout(footer)
        if dialog.exec() == 2:
            self.show_setup()

    def toggle_search(self):
        self.search_input.setVisible(not self.search_input.isVisible())
        if self.search_input.isVisible():
            self.search_input.setFocus()
        else:
            self.search_input.clear()

    def delete_transcript(self, record):
        index = next((i for i, item in enumerate(self.records) if item is record), None)
        if index is None:
            return
        self.records.pop(index)
        self.settings.setValue("history", json.dumps(self.records))
        self.items.refresh(self.records)
        self.refresh_notes_state()
        self.transcript_deleted.emit(record)

    def clear_history(self):
        if not self.records:
            return
        answer = QMessageBox.question(self, "Clear dictation history?",
                                      "Delete all saved dictations from this computer? Meeting notes and your system clipboard are unchanged.",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.records.clear()
        self.settings.setValue("history", "[]")
        self.items.refresh(self.records)
        self.refresh_notes_state()
        self.history_cleared.emit()

    def add_transcript(self, text, duration=0, remote_key=None):
        if not self.save_history_toggle.isChecked():
            return
        if remote_key:
            existing = next((item for item in self.records if item.get('companion_request') == remote_key), None)
            if existing:
                self.settings.sync()
                if self.settings.status() != QSettings.Status.NoError:
                    raise OSError("Could not persist the remote note.")
                return existing
        record = {"text": text, "time": datetime.now().isoformat(timespec="seconds"), "duration": max(0, duration)}
        if remote_key:
            record['companion_request'] = remote_key
        self.records.append(record)
        if len(self.records) > 500:
            # Drop the oldest unpinned note; pinned ones go only when nothing else is left.
            self.records.pop(next((i for i, item in enumerate(self.records[:-1]) if not item.get("pinned")), 0))
        self.settings.setValue("history", json.dumps(self.records))
        if remote_key:
            self.settings.sync()
            if self.settings.status() != QSettings.Status.NoError:
                raise OSError("Could not persist the remote note.")
        self.items.refresh(self.records)
        self.refresh_notes_state()
        return record

    def save_meeting_options(self):
        for key, value in self.notetaker.processing_options().items():
            self.settings.setValue(f"meeting_{key}", value)

    def save_meetings(self):
        self.settings.setValue("meetings", json.dumps(self.meeting_records))
        if self.all_notes:
            self.items.meetings = self.meeting_records
            self.items.refresh(self.records)
        self.refresh_home()

    def add_meeting(self, text, metadata=None):
        record = dict(metadata or {})
        record.update(text=text, time=datetime.now().isoformat(timespec="seconds"))
        self.meeting_records.append(record)
        self.meeting_records = self.meeting_records[-100:]
        self.notetaker.records = self.meeting_records
        self.notetaker.refresh()
        self.save_meetings()

    def delete_meeting(self, record):
        self.meeting_records.remove(record)
        self.notetaker.refresh()
        self.save_meetings()

    def set_meeting_state(self, state, message=None):
        self.notetaker.set_state(state, message)
        self.meeting_view.back_button.setVisible(state == "idle")
        self.meeting_view.open()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        from .themes import color
        painter.setPen(QPen(QColor(color("#dde0e7")), 1))
        painter.setBrush(QColor(color("#f2f4fb")))
        radius = 0 if self.isMaximized() else 16
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), radius, radius)

    def refresh_analytics(self):
        self.analytics_panel.refresh(self.records, self.meeting_records, self.analytics_usage)
        self.metrics[0].setText(str(len(self.records) + len(self.meeting_records)))
        self.metrics[1].setText(self.analytics_panel.values["duration"].text())
        self.metrics[2].setText(self.analytics_panel.values["words"].text())
        self.activity.refresh(self.records + self.meeting_records)

    def refresh_notes_state(self):
        self.clear_history_button.setEnabled(bool(self.records))
        self.refresh_home()  # includes Analytics when that page is open

    def dictionary_words(self):
        return [value for value in load_setting(self.settings, "dictionary", list, []) if isinstance(value, str)]

    def add_dictionary_word(self):
        self.store_dictionary_word(self.dictionary_input.text())
        self.dictionary_input.clear()

    def store_dictionary_word(self, word):
        word = word.strip()
        words = self.dictionary_words()
        if word and word.casefold() not in {value.casefold() for value in words}:
            words.append(word)
            self.settings.setValue("dictionary", json.dumps(words))
            self.dictionary_items.addItem(word)

    def remove_dictionary_word(self):
        row = self.dictionary_items.currentRow()
        if row >= 0:
            self.dictionary_items.takeItem(row)
            self.settings.setValue("dictionary", json.dumps([self.dictionary_items.item(i).text() for i in range(self.dictionary_items.count())]))

    def vocabulary_corrections(self):
        return {key: value for key, value in load_setting(self.settings, "vocabulary_corrections", dict, {}).items()
                if isinstance(key, str) and key.strip() and isinstance(value, str) and value.strip()}

    def refresh_corrections(self):
        self.corrections_table.setRowCount(0)
        for heard, written in self.vocabulary_corrections().items():
            row = self.corrections_table.rowCount()
            self.corrections_table.insertRow(row)
            self.corrections_table.setItem(row, 0, QTableWidgetItem(heard))
            self.corrections_table.setItem(row, 1, QTableWidgetItem(written))

    def select_correction(self):
        row = self.corrections_table.currentRow()
        if row >= 0 and self.corrections_table.item(row, 1):
            self.correction_heard.setText(self.corrections_table.item(row, 0).text())
            self.correction_written.setText(self.corrections_table.item(row, 1).text())

    def save_correction(self):
        if self.store_correction(self.correction_heard.text(), self.correction_written.text()):
            self.correction_heard.clear()
            self.correction_written.clear()

    def store_correction(self, heard, written):
        heard, written = heard.strip(), written.strip()
        if not heard or not written:
            return False
        corrections = {key: value for key, value in self.vocabulary_corrections().items() if key.casefold() != heard.casefold()}
        corrections[heard] = written
        self.settings.setValue("vocabulary_corrections", json.dumps(corrections))
        self.refresh_corrections()
        return True

    def correct_from_note(self, selected):
        heard, ok = QInputDialog.getText(self, "Add correction", "Heard as:", text=" ".join(selected.split()))
        if not ok or not heard.strip():
            return
        written, ok = QInputDialog.getText(self, "Add correction", f'Write "{heard.strip()}" as:')
        if ok and self.store_correction(heard, written):
            self.status_label.setText("Correction saved for new dictations")

    def word_from_note(self, selected):
        word, ok = QInputDialog.getText(self, "Add to dictionary", "Word or phrase:", text=" ".join(selected.split()))
        if ok and word.strip():
            self.store_dictionary_word(word)
            self.status_label.setText("Added to dictionary")

    def _has_record(self, records, record):
        return any(item is record for item in records)

    def save_note(self, record):
        if self._has_record(self.records, record):
            self.settings.setValue("history", json.dumps(self.records))
            self.items.refresh(self.records)
            self.refresh_notes_state()
        elif self._has_record(self.meeting_records, record):
            self.save_meetings()

    def edit_transcript(self, record):
        text, ok = QInputDialog.getMultiLineText(self, "Edit transcript", "Transcript:", record["text"])
        # A new dictation can trim the record away while the dialog is open.
        if ok and text.strip() and self._has_record(self.records, record):
            record["text"] = text.strip()
            self.save_note(record)
            self.transcript_edited.emit(record)

    def toggle_pin(self, record):
        record["pinned"] = not record.get("pinned")
        self.save_note(record)

    def edit_tags(self, record):
        value, ok = QInputDialog.getText(self, "Edit tags", "Tags, separated by commas:", text=", ".join(record.get("tags", [])))
        if ok:
            tags = [tag.strip().lstrip("#").strip() for tag in value.split(",")]
            record["tags"] = list({tag.casefold(): tag for tag in tags if tag}.values())
            self.save_note(record)

    def remove_correction(self):
        row = self.corrections_table.currentRow()
        if row >= 0:
            corrections = self.vocabulary_corrections()
            corrections.pop(self.corrections_table.item(row, 0).text(), None)
            self.settings.setValue("vocabulary_corrections", json.dumps(corrections))
            self.refresh_corrections()
            self.correction_heard.clear()
            self.correction_written.clear()

    def snippets(self):
        return {key: value for key, value in load_setting(self.settings, "snippets", dict, {}).items()
                if isinstance(key, str) and isinstance(value, str)}

    def refresh_snippets(self):
        self.snippets_table.setRowCount(0)
        for trigger, replacement in self.snippets().items():
            row = self.snippets_table.rowCount()
            self.snippets_table.insertRow(row)
            self.snippets_table.setItem(row, 0, QTableWidgetItem(trigger))
            self.snippets_table.setItem(row, 1, QTableWidgetItem(replacement))

        if hasattr(self, "snippet_view"):
            self.snippet_view.refresh_rows()

    def add_snippet(self):
        trigger, replacement = self.snippet_trigger.text().strip(), self.snippet_text.text().strip()
        if trigger and replacement:
            snippets = self.snippets()
            snippets[trigger] = replacement
            self.settings.setValue("snippets", json.dumps(snippets))
            self.refresh_snippets()
        self.snippet_trigger.clear()
        self.snippet_text.clear()

    def remove_snippet(self):
        row = self.snippets_table.currentRow()
        if row >= 0:
            trigger = self.snippets_table.item(row, 0).text()
            snippets = self.snippets()
            snippets.pop(trigger, None)
            self.settings.setValue("snippets", json.dumps(snippets))
            self.refresh_snippets()
class Assistant(QObject):
    level_changed = Signal(float)
    speaker_mute_error = Signal(str)

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.closing = False
        self._update_worker = None
        self.recording_duration = 0
        self.recording_started = 0
        self._pending_paste = ""
        self._paste_on_complete = True
        self._target_app = ""
        self._audio_interruption = ""
        self._hands_free_turn = False
        self.mic_test = None
        self.reminder_command_time = None
        self.notification_alerts = []
        self._reminders_in_flight = set()
        self.feedback_timer = QTimer(self)
        self.feedback_timer.setSingleShot(True)
        self.feedback_timer.timeout.connect(self.overlay_feedback_finished)
        self.paste_timer = QTimer(self)
        self.paste_timer.setInterval(10)
        self.paste_timer.timeout.connect(self.paste_when_released)
        self.overlay = Overlay()
        self.overlay.cancel_requested.connect(self.cancel_assistant)
        self.assistant_overlay_timer = QTimer(self)
        self.assistant_overlay_timer.setSingleShot(True)
        self.assistant_overlay_timer.timeout.connect(self.hide_assistant_overlay)
        self._discard_assistant_transcript = False
        self.level_changed.connect(self.set_level)
        self.recorder = None
        self.engine = Transcriber()
        self.engine.partial.connect(self.preview)
        self.engine.finished.connect(self.complete)
        self.engine.failed.connect(self.error)
        self.recording = False
        self.processing = False
        self.notetaker_active = False
        self.active_mode = "dictation"
        self.last_text = ""
        self.notetaker_mic = None
        self.system_audio = None
        self._meeting_audio = None
        self._meeting_capture_warnings = []
        self.history = HistoryDashboard()
        self.history.update_check_requested.connect(lambda: self.check_for_updates(manual=True))
        self.companion = CompanionController(self)
        self.history.companion_requested.connect(self.companion.show)
        self.history.home.companion.connect(self.companion.show)
        self.speaker_mute = SpeakerMute(on_error=self.speaker_mute_error.emit)
        self.speaker_mute_error.connect(lambda message: self.history.desktop_status.setText(message))
        self.history.mute_while_speaking_toggle.toggled.connect(self.change_recording_mute)
        self.reminder_store = ReminderStore(self.history.settings)
        self.history.reminders.refresh(self.reminder_store.records)
        self.history.reminders.speak_requested.connect(self.toggle_reminder)
        self.history.reminders.command_submitted.connect(self.submit_reminder)
        self.history.reminders.remove_requested.connect(self.remove_reminder)
        self.history.reminders.snooze_requested.connect(self.snooze_reminder)
        self.history.reminders.done_requested.connect(self.complete_reminder)
        self.history.restore_data_requested.connect(self.restore_data)
        self.reminder_timer = QTimer(self)
        self.reminder_timer.setInterval(1000)
        self.reminder_timer.timeout.connect(self.check_reminders)
        self.engine.model_status.connect(self.history.set_model_status)
        self.history.capture.toggle_requested.connect(self.toggle_capture)
        self.tiny_window = None
        self.history.tiny_open.clicked.connect(self.open_tiny)
        self.history.capture.tiny_open.clicked.connect(self.open_tiny)
        self.history.test_mic_button.clicked.connect(self.toggle_microphone_test)
        self.history.refresh_mics_button.clicked.connect(self.refresh_microphones)
        self.history.mic_choice.currentIndexChanged.connect(self.stop_microphone_test)
        self.history.pages.currentChanged.connect(self.stop_microphone_test)
        self.history.setup_closed.connect(self.stop_microphone_test)
        self.downloads_dialog = None
        self.history.manage_downloads_button.clicked.connect(self.manage_downloads)
        self.history.retry_model_button.clicked.connect(self.prepare_selected_engine)
        self.history.closed.connect(self.dashboard_closed)
        self.history.history_cleared.connect(self.clear_last_transcript)
        self.history.transcript_deleted.connect(self.transcript_deleted)
        self.history.transcript_edited.connect(self.transcript_edited)
        self._last_record = self.history.records[-1] if self.history.records else None
        self.last_text = self._last_record["text"] if self._last_record else ""
        self.app.aboutToQuit.connect(self.cleanup)
        self.history.notetaker_start.connect(self.start_notetaker)
        self.history.notetaker_stop.connect(self.stop_notetaker)
        self.history.notetaker.retry_requested.connect(self.process_meeting)
        self.history.notetaker.discard_requested.connect(self.discard_meeting)
        self.assistant_features = AssistantFeatures(self)
        self._polish_text = ""
        self.polish_job = BackgroundTask(self)
        self.polish_job.done.connect(self.polished)
        self.polish_job.failed.connect(self.polish_failed)
        self.assistant_features.voice_state.connect(self.set_assistant_voice_state)
        self.history.notetaker.followups_requested.connect(self.assistant_features.show_followups)
        self.tray = QSystemTrayIcon(app_icon(), app)
        menu = self.tray_menu = QMenu()
        self.tray_status = menu.addAction("Ready to dictate")
        self.tray_status.setEnabled(False)
        self.hands_free_action = menu.addAction("Hands-free listening")
        self.hands_free_action.setCheckable(True)
        self.hands_free_action.setChecked(self.history.hands_free_toggle.isChecked())
        self.hands_free_action.toggled.connect(self.history.hands_free_toggle.setChecked)
        menu.addSeparator()
        for title, action in [("Start dictation", self.toggle), ("Speak a reminder", self.toggle_reminder), ("Speak a command", self.toggle_assistant), ("Assistant", self.assistant_features.show), ("Reminders", self.show_reminders), ("Stop Notetaker", self.stop_notetaker), ("Android companion", self.companion.show), ("Open Neyra", self.show_history), ("Copy last transcript", self.copy_last), ("Settings", self.show_settings), ("Check for updates (.update)", lambda: self.check_for_updates(manual=True)), ("Quit Neyra", self.quit)]:
            item = QAction(title, menu)
            item.triggered.connect(action)
            menu.addAction(item)
            if title == "Start dictation":
                self.record_action = item
            elif title == "Stop Notetaker":
                self.meeting_action = item
            elif title == "Copy last transcript":
                self.copy_action = item
            elif title == "Speak a reminder":
                self.reminder_action = item
            elif title == "Speak a command":
                self.assistant_action = item
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Neyra")
        self.tray.activated.connect(self.tray_activated)
        self.tray.messageClicked.connect(self.show_reminders)
        self.tray.show()
        tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.history.close_to_tray_toggle.setEnabled(tray_available)
        if not tray_available:
            self.history.desktop_status.setText("This desktop has no system tray. Closing the dashboard will quit Neyra.")
        self.history.engine_choice.currentIndexChanged.connect(self.prepare_selected_engine)
        self.history.voz_settings_changed.connect(self.apply_voz_settings)
        # Also retries when the previous runtime could not load.
        self.history.voz_runtime_choice.currentIndexChanged.connect(self.prepare_selected_engine)
        self.hotkeys = None
        self.hotkeys_available = False
        self.overlay.text = self.dictation_hint(self.history.shortcuts)
        if not is_wayland():
            try:
                from .hotkeys import Hotkeys
                self.hotkeys = Hotkeys(self.history.shortcuts)
                self.hotkeys.hold_start.connect(self.dictation_key_pressed)
                self.hotkeys.hold_stop.connect(self.dictation_key_released)
                self.hotkeys.toggle.connect(self.toggle)
                self.hotkeys.reminder_start.connect(self.start_reminder)
                self.hotkeys.reminder_stop.connect(self.stop_reminder)
                self.hotkeys.assistant_start.connect(self.start_assistant)
                self.hotkeys.assistant_stop.connect(self.stop_assistant)
                self.hotkeys.selection_requested.connect(self.assistant_features.capture_selection)
                self.hotkeys.paste_last_requested.connect(self.paste_last)
                self.hotkeys.start()
                self.hotkeys_available = True
            except Exception as exc:
                self.overlay.text = f"Hotkeys unavailable: {exc}. Use tray menu."
        else:
            self.overlay.text = "Wayland: use tray menu; compositor shortcuts can be configured externally"
        self.history.shortcut_panel.apply_requested.connect(self.apply_shortcut_settings)
        self.history.shortcut_panel.mode_changed.connect(self.dictation_mode_changed)
        self.apply_voz_settings()
        self.prepare_selected_engine()
        self.update_controls()
        self.reminder_timer.start()
        QTimer.singleShot(0, self.check_reminders)
        self.audio_monitor = AudioMonitor(self)
        self.audio_monitor.inputs_changed.connect(self.audio_inputs_changed)
        self.audio_monitor.outputs_changed.connect(self.audio_outputs_changed)
        self.audio_monitor.resumed.connect(self.audio_resumed)
        self.audio_monitor.tick.connect(self.check_audio_health)
        self.audio_monitor.refreshed.connect(self.history.refresh_microphones)
        self.audio_monitor.failed.connect(self.history.mic_status.setText)
        self.assistant_features.job.before_delivery = self.audio_monitor.check_resume
        self.handsfree = HandsFreeController(self)
        QTimer.singleShot(0, self.handsfree.manage)
        if is_packaged():
            QTimer.singleShot(8000, lambda: self.check_for_updates(manual=False))

    def check_for_updates(self, manual=False):
        if not is_packaged():
            if manual:
                QMessageBox.information(self.history, "Neyra updates",
                                        "Automatic updates are available in packaged Neyra releases.")
            return
        if self._update_worker is not None and self._update_worker.isRunning():
            return
        worker = self._update_worker = UpdateCheckThread(self)
        worker.completed.connect(lambda release: self._update_check_complete(release, manual))
        worker.failed.connect(lambda message: self._update_check_failed(message, manual))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _update_check_failed(self, message, manual):
        self._update_worker = None
        if manual:
            QMessageBox.warning(self.history, "Neyra updates", f"Could not check for updates.\n\n{message}")

    def _update_check_complete(self, release, manual):
        self._update_worker = None
        if not release.get("available"):
            if manual:
                QMessageBox.information(self.history, "Neyra updates",
                                        f"Neyra {release.get('current')} is the latest stable release.")
            return
        notes = release.get("notes", "").strip()
        summary = notes[:1200] + ("…" if len(notes) > 1200 else "")
        prompt = f"Neyra {release['latest']} is available (installed: {release['current']}).\n\nDownload and install this stable release?"
        if summary:
            prompt += f"\n\nRelease notes:\n{summary}"
        answer = QMessageBox.question(self.history, "Neyra update available", prompt,
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.Yes)
        if answer != QMessageBox.StandardButton.Yes:
            return
        worker = self._update_worker = UpdateDownloadThread(release, self)
        worker.completed.connect(self._update_download_complete)
        worker.failed.connect(self._update_download_failed)
        worker.finished.connect(worker.deleteLater)
        self.tray.showMessage("Neyra update", f"Downloading version {release['latest']}…")
        worker.start()

    def _update_download_failed(self, message):
        self._update_worker = None
        QMessageBox.warning(self.history, "Neyra update failed", message)

    def _update_download_complete(self, staged_path):
        self._update_worker = None
        try:
            apply_staged_update(staged_path)
        except Exception as exc:
            QMessageBox.warning(self.history, "Neyra update failed", str(exc))
            return
        answer = QMessageBox.question(
            self.history, "Update ready",
            "The verified update is staged. Restart Neyra now to finish installing it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.app.quit()

    def dictation_toggles(self):
        return self.history.settings.value("dictation_mode", "hold") == "toggle"

    def dictation_hint(self, bindings):
        verb = "Press" if self.dictation_toggles() else "Hold"
        return f"{verb} {shortcut_label(bindings, 'dictation')} to dictate"

    def dictation_key_pressed(self):
        self.toggle() if self.dictation_toggles() else self.start()

    def dictation_key_released(self):
        if not self.dictation_toggles():
            self.stop_dictation()

    def dictation_mode_changed(self):
        self.history.set_shortcut_hints(self.history.shortcuts)
        if self.overlay.state == "Ready" and not is_wayland():
            self.overlay.text = self.dictation_hint(self.history.shortcuts)

    def apply_voz_settings(self):
        self.engine.configure_voz(self.history.voz_runtime_choice.currentData(),
                                  int(self.history.voz_unload_choice.currentData()))

    def manage_downloads(self):
        if self.closing or self.history.capture_busy:
            return
        if self.downloads_dialog is None:
            from .downloads_ui import DownloadsDialog
            self.downloads_dialog = DownloadsDialog(self)
        self.downloads_dialog.open()
        self.downloads_dialog.scan()

    def prepare_selected_engine(self, *_):
        if self.history.engine_choice.currentData() == "whistle":
            self.engine.prepare_whistle()
            self.engine.release_voz()
        else:
            self.engine.prepare_voz(self.history.engine_choice.currentData())

    def apply_shortcut_settings(self, bindings):
        if self.closing:
            return
        settings = self.history.settings
        existed = settings.contains("shortcuts")
        saved = settings.value("shortcuts")
        writing = False
        def persist(canonical):
            nonlocal writing
            writing = True
            settings.setValue("shortcuts", json.dumps(canonical))
            settings.sync()
            if settings.status() != QSettings.Status.NoError:
                raise OSError("Settings could not be saved. Check file access and disk space.")
        try:
            if self.recording or self.processing or self.notetaker_active:
                raise ValueError("Finish the current recording before changing shortcuts.")
            canonical = validate_bindings(bindings)
            if self.hotkeys:
                self.hotkeys.set_bindings(canonical, persist=lambda: persist(canonical))
            else:
                persist(canonical)
            self.history.set_shortcut_hints(canonical)
            for action, value in canonical.items():
                self.history.shortcut_panel.fields[action].setText(value)
            message = ("Shortcuts saved and applied." if self.hotkeys_available else
                       "Shortcuts saved. Global shortcuts are unavailable in this session; use the app controls.")
            self.history.shortcut_panel.status.setText(message)
            if self.overlay.state == "Ready" and not is_wayland():
                self.overlay.text = self.dictation_hint(canonical)
        except (ValueError, OSError) as exc:
            if writing:
                try:
                    settings.setValue("shortcuts", saved) if existed else settings.remove("shortcuts")
                    settings.sync()
                except OSError:
                    pass
            self.history.shortcut_panel.status.setText(f"Shortcuts not changed: {exc}")

    def restore_data(self, payload):
        if self.closing:
            return
        if (self.recording or self.processing or self.notetaker_active or self._meeting_audio is not None
                or self.assistant_features.job.running):
            self.history.data_panel.status.setText("Finish recordings and assistant requests before restoring a backup.")
            return
        from .data_transfer import restore_backup
        try:
            restore_backup(self.history.settings, payload)
        except (OSError, ValueError, RuntimeError) as exc:
            self.history.data_panel.status.setText(f"Restore failed: {exc}")
            return
        try:
            self.cleanup()
        finally:
            self.quit()

    def create_microphone(self, chunks, level):
        if self.audio_monitor.pending or self.audio_monitor.refreshing:
            raise RuntimeError("Audio devices are updating. Try recording again in a moment.")
        self.history.refresh_microphones()
        device = self.history.selected_microphone()
        return Microphone(chunks, level) if device is None else Microphone(chunks, level, device=device)

    def toggle_microphone_test(self):
        if self.mic_test:
            self.stop_microphone_test()
            return
        if self.recording or self.notetaker_active or self.processing:
            return
        self.handsfree.pause()
        try:
            self.mic_test = self.create_microphone(None, self.level_changed.emit)
            self.mic_test.start()
            self.history.test_mic_button.setText("Stop microphone test")
            self.history.mic_status.setText("Listening for input. This test does not save audio or create a transcript.")
        except Exception as exc:
            self.stop_microphone_test()
            self.history.mic_status.setText(f"Microphone test failed: {exc}")

    def stop_microphone_test(self, *_):
        microphone, self.mic_test = self.mic_test, None
        self.history.test_mic_button.setText("Test microphone")
        self.history.input_meter.reset()
        self.history.mic_status.setText("The meter lights up while testing or recording.")
        if microphone:
            try:
                microphone.stop()
            except Exception as exc:
                self.history.mic_status.setText(f"Could not close the microphone test: {exc}")

    def refresh_microphones(self):
        self.stop_microphone_test()
        self.audio_monitor.request_refresh()
        self.history.mic_status.setText("Refreshing audio devices...")

    def check_audio_health(self):
        if self.closing:
            return
        if self.speaker_mute.needs_restore is True:
            self.speaker_mute.refresh()
        for microphone in (self.mic_test, self.recorder if self.recording else None,
                           self.notetaker_mic if self.notetaker_active else None):
            if microphone:
                message = microphone.check_health()
                if isinstance(message, str) and message:
                    self.audio_monitor.request_refresh()
                    self.interrupt_audio_capture(message)
                    break
        if self.notetaker_active and self.system_audio and isinstance(self.system_audio.error, Exception):
            self.audio_monitor.request_refresh()
            self.interrupt_audio_capture("Meeting audio input was interrupted.")

    def audio_inputs_changed(self, removed, default_changed):
        if self.closing:
            return
        using_default = self.history.mic_choice.currentData() is None
        if default_changed and using_default:
            self.interrupt_audio_capture("The microphone connection changed. Start a new recording when it is ready.")
        elif removed:
            self.check_audio_health()

    def audio_outputs_changed(self):
        if self.closing:
            return
        self.assistant_features.stop_speech()
        self.speaker_mute.refresh()
        if self.notetaker_active:
            self.interrupt_audio_capture("The meeting output device changed. Available audio has been kept.")
        self.history.desktop_status.setText("Audio output changed. New spoken answers will use the current system output.")

    def audio_resumed(self):
        if self.closing:
            return
        self._pending_paste = ""
        self.paste_timer.stop()
        self._paste_on_complete = False
        self.assistant_features.interrupt_voice()
        self.speaker_mute.end()
        if self.processing and self.active_mode in ("assistant", "reminder"):
            self._discard_assistant_transcript = True
            self._audio_interruption = "Audio was interrupted by sleep or a long system pause. Repeat your command."
        self.interrupt_audio_capture("Audio was interrupted by sleep or a long system pause. Start a new recording.")

    def interrupt_audio_capture(self, message):
        if self.closing:
            return
        if self.mic_test:
            self.stop_microphone_test()
            self.history.mic_status.setText(message)
        if self.recording:
            self._audio_interruption = message
            self._paste_on_complete = False
            if self.active_mode in ("assistant", "reminder"):
                self._discard_assistant_transcript = True
            self.stop()
            self.history.capture.detail.setText(message + " Finishing the captured audio.")
        if self.notetaker_active:
            self._meeting_capture_warnings.append(message)
            self.stop_notetaker()
        self.speaker_mute.end()
        self.history.status_label.setText(message)

    def update_controls(self, message=None):
        busy = self.recording or self.processing or self.notetaker_active
        state = "meeting" if self.notetaker_active or (self.processing and self.active_mode == "notetaker") else "recording" if self.recording else "processing" if self.processing else "idle"
        self.history.capture.set_session(state, message)
        reminder_recording = self.recording and self.active_mode == "reminder"
        reminder_busy = (self.recording or self.processing) and self.active_mode == "reminder"
        if reminder_busy:
            self.history.capture.title.setText("Listening for a reminder" if self.recording else "Understanding your reminder")
            self.history.capture.detail.setText(message or ('Say "remind me in an hour to take out the garbage".' if self.recording else "Transcribing your reminder command locally..."))
            if self.recording:
                self.history.capture.record_button.setText("Stop and set reminder")
        self.history.set_capture_busy(busy)
        self.history.reminders.set_capture_state(reminder_recording, busy)
        assistant_recording = self.recording and self.active_mode == "assistant"
        self.history.assistant_panel.set_capture_state(assistant_recording, busy)
        self.assistant_action.setText("Finish command" if assistant_recording else "Speak a command")
        self.assistant_action.setEnabled(assistant_recording or not busy)
        self.record_action.setText("Stop dictation" if self.recording and not reminder_recording else "Start dictation")
        self.record_action.setEnabled(not self.processing and not self.notetaker_active and not reminder_recording and not assistant_recording)
        self.reminder_action.setText("Stop reminder command" if reminder_recording else "Speak a reminder")
        self.reminder_action.setEnabled(reminder_recording or not busy)
        self.meeting_action.setEnabled(self.notetaker_active)
        self.copy_action.setEnabled(bool(self.last_text))
        label = {"idle": "Ready to dictate", "recording": "Recording dictation", "processing": "Transcribing", "meeting": "Notetaker active"}[state]
        if reminder_busy:
            label = "Recording reminder" if self.recording else "Setting reminder"
        if self.active_mode == "assistant" and (self.recording or self.processing):
            label = "Listening for a command" if self.recording else "Transcribing command"
            self.history.capture.title.setText(label)
            self.history.capture.detail.setText("Pause when you finish speaking to send your request." if self._hands_free_turn else f"Release {shortcut_label(self.history.shortcuts, 'assistant')} when you finish speaking.")
        self.tray_status.setText(label)
        self.tray.setToolTip(f"Neyra · {label}")
        if hasattr(self, "handsfree") and self.history.hands_free_toggle.isChecked() and not busy:
            self.handsfree.sync_status()

    def dashboard_closed(self):
        self.stop_microphone_test()
        if not self.closing and (not QSystemTrayIcon.isSystemTrayAvailable() or not self.history.close_to_tray_toggle.isChecked()):
            self.app.quit()

    def clear_last_transcript(self):
        self._last_record = None
        self.last_text = ""
        self._pending_paste = ""
        self.paste_timer.stop()
        self.copy_action.setEnabled(False)

    def transcript_edited(self, record):
        if record is self._last_record:
            self.last_text = record["text"]

    def transcript_deleted(self, record):
        if record is self._last_record:
            self.clear_last_transcript()

    def show_settings(self):
        self.history.show_page(12)
        self.show_history()

    def show_reminders(self):
        self.history.show_page(7)
        self.show_history()

    @Slot()
    def start_reminder(self):
        if not self.recording and not self.processing and not self.notetaker_active:
            self.start("reminder")

    @Slot()
    def start_assistant(self):
        self.start("assistant")

    @Slot()
    def stop_assistant(self):
        if self.active_mode == "assistant":
            self.stop()

    @Slot()
    def toggle_assistant(self):
        if self.recording:
            self.stop_assistant()
        else:
            self.start_assistant()

    @Slot()
    def stop_reminder(self):
        if self.active_mode == "reminder":
            self.stop()

    @Slot()
    def stop_dictation(self):
        if self.active_mode == "dictation":
            self.stop()

    def toggle_reminder(self):
        if self.recording and self.active_mode == "reminder":
            self.stop_reminder()
        else:
            self.start_reminder()

    def open_tiny(self):
        if self.tiny_window is None:
            from .tiny_ui import TranscriptWindow
            self.tiny_window = TranscriptWindow(self)
        window = self.tiny_window
        window.languages.setCurrentIndex(max(0, window.languages.findData(self.history.engine_choice.currentData())))
        window.show()
        window.raise_()
        window.activateWindow()

    @Slot()
    def toggle_capture(self):
        self.stop() if self.recording else self.toggle()

    @Slot(str)
    def submit_reminder(self, command, now=None, spoken=False):
        try:
            record = self.reminder_store.add(command, now=now)
        except (ValueError, OSError) as exc:
            message = f"Reminder not saved. {exc}"
            self.history.reminders.status.setText(message)
            self.history.reminders.command.setText(command)
            if spoken:
                self.history.status_label.setText("Reminder not saved")
                self.show_notification("Reminder not saved", str(exc))
            return False
        self.history.reminders.refresh(self.reminder_store.records)
        self.history.reminders.command.clear()
        message = f"Reminder set for {due_label(record['due_at'])}: {record['text']}"
        self.history.reminders.status.setText(message)
        if spoken:
            self.history.status_label.setText("Reminder set")
            self.history.capture.detail.setText(message[:400])
            self.overlay.state = "Reminder set"
            self.overlay.text = f"{due_label(record['due_at'])} · {record['text']}"
            self.overlay.show()
            self.feedback_timer.start(3500)
        self.check_reminders()
        return True

    def overlay_feedback_finished(self):
        if not self.recording and not self.processing and self.overlay.state == "Reminder set":
            self.overlay.hide()

    @Slot(str)
    def remove_reminder(self, identity):
        if self.reminder_store.remove(identity):
            self._reminders_in_flight.discard(identity)
            self.history.reminders.refresh(self.reminder_store.records)
            self.history.reminders.status.setText("Reminder removed.")

    def snooze_reminder(self, identity, preset):
        try:
            deadline = snooze_deadline(preset)
            if self.reminder_store.snooze(identity, deadline):
                self._reminders_in_flight.discard(identity)
                self.history.reminders.refresh(self.reminder_store.records)
                self.history.reminders.status.setText(f"Snoozed until {due_label(deadline)}.")
        except (ValueError, OSError) as exc:
            self.history.reminders.status.setText(f"Could not snooze reminder: {exc}")

    def complete_reminder(self, identity):
        try:
            if self.reminder_store.complete(identity):
                self._reminders_in_flight.discard(identity)
                self.history.reminders.refresh(self.reminder_store.records)
                self.history.reminders.status.setText("Reminder marked done.")
        except OSError as exc:
            self.history.reminders.status.setText(f"Could not complete reminder: {exc}")

    @Slot()
    def check_reminders(self):
        if self.closing:
            return
        due = [record for record in self.reminder_store.pending_due() if record["id"] not in self._reminders_in_flight]
        if not due:
            return
        self.history.reminders.status.setText(f"{len(due)} reminder{'s are' if len(due) != 1 else ' is'} due. See Recent reminders below.")
        identities = [record["id"] for record in due]
        self._reminders_in_flight.update(identities)
        deadlines = {record["id"]: record["due_at"] for record in due}
        acknowledged = lambda: self.reminder_notification_sent(identities, deadlines)
        if len(due) == 1:
            self.show_notification("Neyra reminder", due[0]["text"] + "\nOpen Reminders to snooze or mark done.", on_shown=acknowledged)
        else:
            message = "\n".join(record["text"][:200] for record in due[:3])
            if len(due) > 3:
                message += "\nOpen Reminders to see all of them."
            self.show_notification(f"Neyra · {len(due)} reminders due", message, on_shown=acknowledged)

    def reminder_notification_sent(self, identities, deadlines=None):
        if self.closing:
            return
        if deadlines is not None:
            identities = [record["id"] for record in self.reminder_store.records
                          if record["id"] in deadlines and record["due_at"] == deadlines[record["id"]]
                          and record["status"] == "pending"]
        self._reminders_in_flight.difference_update(identities)
        self.reminder_store.mark_fired(identities)
        self.history.reminders.refresh(self.reminder_store.records)

    def show_notification(self, title, message, on_shown=None):
        if self.closing:
            return
        if QSystemTrayIcon.isSystemTrayAvailable() and QSystemTrayIcon.supportsMessages():
            self.tray.showMessage(title, message[:1500], QSystemTrayIcon.MessageIcon.Information, 15000)
            if on_shown:
                on_shown()
            return
        notifier = shutil.which("notify-send") if sys.platform.startswith("linux") else None
        if notifier:
            process = QProcess(self)
            timer = QTimer(process)
            timer.setSingleShot(True)
            timer.timeout.connect(process.kill)
            def finished(code, status):
                if code != 0 or status == QProcess.ExitStatus.CrashExit:
                    self.show_reminder_alert(title, message, on_shown)
                elif on_shown:
                    on_shown()
                process.deleteLater()
            def failed(error):
                if error == QProcess.ProcessError.FailedToStart:
                    self.show_reminder_alert(title, message, on_shown)
                    process.deleteLater()
            process.finished.connect(finished)
            process.errorOccurred.connect(failed)
            process.start(notifier, ["--app-name=Neyra", "--", title, message[:1500]])
            timer.start(10000)
        else:
            self.show_reminder_alert(title, message, on_shown)

    def show_reminder_alert(self, title, message, on_shown=None):
        if self.closing:
            return
        alert = ReminderAlert(title, message)
        alert.open_requested.connect(self.show_reminders)
        self.notification_alerts.append(alert)
        alert.finished.connect(lambda _result: self.notification_alerts.remove(alert))
        alert.show()
        if on_shown:
            on_shown()

    @Slot(float)
    def set_level(self, value):
        self.overlay.set_level(value)
        if self.recording or self.notetaker_active or self.mic_test:
            self.history.input_meter.set_level(value)
        if self.recording:
            self.history.capture.meter.set_level(value)

    @Slot(str, str)
    def set_assistant_voice_state(self, state, message):
        if self.closing or self.recording or (self.processing and self.active_mode == "assistant"):
            return
        self.assistant_overlay_timer.stop()
        self.overlay.set_assistant_state(state, message)
        self.overlay.show()
        if state in ("Ready", "Error"):
            self.assistant_overlay_timer.start(5000 if state == "Error" else 1600)

    def hide_assistant_overlay(self):
        if not self.recording and not self.processing and not self.assistant_features.job.running and not self.assistant_features.speech_active:
            self.overlay.hide()

    @Slot()
    def cancel_assistant(self):
        if self.closing:
            return
        self.assistant_overlay_timer.stop()
        self.assistant_features.interrupt_voice()
        if self.active_mode == "assistant" and (self.recording or self.processing):
            self._discard_assistant_transcript = True
            if self.recording:
                self.stop()
        self.overlay.hide()
        self.history.status_label.setText("Assistant cancelled")

    @Slot(bool)
    def change_recording_mute(self, enabled):
        if self.recording and enabled:
            self.speaker_mute.begin()
        elif not enabled:
            self.speaker_mute.end()

    @Slot()
    def start(self, mode="dictation", *, hands_free_id=None, file_path=None):
        if self.closing or self.recording or self.notetaker_active:
            return
        if self.processing:
            if mode == "assistant" or self.active_mode == "assistant":
                self.overlay.set_assistant_state("Thinking", "Finishing the previous audio request...")
            else:
                self.overlay.set_plain_mode()
                self.overlay.state = "Transcribing"
            self.overlay.show()
            return
        self._pending_paste = ""
        if hands_free_id is None:
            self.handsfree.pause()
        self.paste_timer.stop()
        self.feedback_timer.stop()
        self.assistant_overlay_timer.stop()
        self.stop_microphone_test()
        if mode == "assistant":
            self.assistant_features.interrupt_voice()
        else:
            self.assistant_features.stop_speech()
        self.active_mode = mode
        self._hands_free_turn = hands_free_id is not None
        self._audio_interruption = ""
        self._discard_assistant_transcript = False
        self.overlay.set_plain_mode()
        self.reminder_command_time = None
        self._paste_on_complete = mode == "dictation" and not self.history.isActiveWindow()
        # Taken now: focus may move elsewhere while the dictation is transcribed.
        self._target_app = foreground_app() if self._paste_on_complete and load_app_styles(self.history.settings) else ""
        self.overlay.state = "Reminder" if mode == "reminder" else "Listening"
        self.overlay.text = 'Say "remind me in an hour to..."' if mode == "reminder" else "Speak now..."
        if mode == "assistant":
            self.overlay.set_assistant_state("Listening", "Speak naturally. Pause when you finish." if self._hands_free_turn else "Speak naturally. Release the keys when you finish.")
        if mode != "tiny":
            self.overlay.show()
        try:
            chunks = self.tiny_window.prepare(file_path) if mode == "tiny" else queue.Queue()
            if mode == "tiny" and file_path:
                self.processing = True
                self.update_controls()
                self.run_capture(chunks)
                self.tiny_window.start_file()
                return
            self.recorder = self.handsfree.handoff(hands_free_id, chunks) if self._hands_free_turn else self.create_microphone(chunks, self.level_changed.emit)
            if self._hands_free_turn:
                self.recorder.level = self.level_changed.emit
            if self.history.mute_while_speaking_toggle.isChecked():
                self.speaker_mute.begin()
            if not self._hands_free_turn:
                self.recorder.start()
            self.recording = True
            self.recording_started = time.monotonic()
            self.history.status_label.setText("Listening...")
            self.update_controls()
            self.run_capture(chunks)
        except Exception as exc:
            self.error(str(exc))

    def run_capture(self, chunks):
        hints = self.history.dictionary_words() + list(self.history.vocabulary_corrections().values()) + list(self.history.snippets())
        self.engine.run(chunks, keywords=hints, model=self.history.engine_choice.currentData())

    @Slot()
    def stop(self):
        if not self.recording: return
        self.recording = False
        if self.active_mode in ("reminder", "assistant"):
            self.reminder_command_time = time.time()
        if self.active_mode == "tiny":
            self.tiny_window.record.setEnabled(False)
            self.tiny_window.status.setText("Finishing transcript…")
        self.recording_duration = time.monotonic() - self.recording_started
        self.processing = True
        self.history.status_label.setText("Transcribing...")
        if self.active_mode == "assistant":
            self.overlay.set_assistant_state("Thinking", "Understanding your speech...")
            self.overlay.show()
        else:
            self.overlay.state = "Transcribing"
            self.overlay.hide()
        self.history.input_meter.reset()
        self.update_controls()
        try:
            self.recorder.stop()
        except Exception as exc:
            self._audio_interruption = self._audio_interruption or f"Microphone interrupted: {exc}"
            self._paste_on_complete = False
            if self.active_mode in ("assistant", "reminder"):
                self._discard_assistant_transcript = True
            self.history.status_label.setText(self._audio_interruption)
        finally:
            self.speaker_mute.end()

    @Slot()
    def toggle(self):
        if self.recording and self.active_mode != "dictation":
            return
        if self.recording: self.stop()
        else: self.start()

    @Slot(str)
    def preview(self, text):
        remote = getattr(self, '_companion_audio_owner', None)
        if remote is not None:
            remote.audio_partial(text)
            return
        if self.closing or self._discard_assistant_transcript:
            return
        if self.active_mode == "tiny":
            self.tiny_window.preview(text)
            return
        self.history.status_label.setText("Listening..." if self.recording else "Processing meeting..." if self.active_mode == "notetaker" else "Transcribing..." if self.processing else "Preparing model...")
        self.history.status_label.setToolTip(text)
        if self.active_mode == "notetaker":
            self.history.notetaker_status.setText(text or "Transcribing meeting audio...")
        else:
            self.overlay.text = text or "Listening..."
            if self.recording or self.processing:
                self.history.capture.detail.setText(text[-400:] or "Listening...")

    @Slot(str)
    def complete(self, text):
        remote = getattr(self, '_companion_audio_owner', None)
        if remote is not None:
            remote.audio_finished(text)
            return
        if self.closing:
            return
        self.audio_monitor.check_resume()
        self.processing = False
        self.history.input_meter.reset()
        if self.active_mode == "tiny":
            self.active_mode = "dictation"
            self.tiny_window.finish(text, self._audio_interruption)
            self._audio_interruption = ""
            self.history.status_label.setText("Ready")
            self.update_controls()
            return
        if self._discard_assistant_transcript:
            self._discard_assistant_transcript = False
            self._hands_free_turn = False
            self.active_mode = "dictation"
            self.update_controls()
            self.history.status_label.setText(self._audio_interruption or "Assistant cancelled")
            if self._audio_interruption:
                self.history.capture.set_session("error", self._audio_interruption)
            self._audio_interruption = ""
            return
        if self.active_mode == "assistant":
            hands_free_turn, self._hands_free_turn = self._hands_free_turn, False
            self.active_mode = "dictation"
            self.update_controls()
            self.history.status_label.setText("Ready to dictate")
            if hands_free_turn:
                text = self.handsfree.completed(text)
                if text is None:
                    return
            self.assistant_features.command(text, now=self.reminder_command_time, spoken=True)
            return
        if self.active_mode == "reminder":
            self.active_mode = "dictation"
            self.update_controls()
            self.submit_reminder(text, now=self.reminder_command_time, spoken=True)
            return
        self.update_controls("Your transcript is ready." if text else "No speech detected. Check the microphone meter and try again.")
        self.history.status_label.setText("Ready to dictate" if text else "No speech detected")
        if self.active_mode == "notetaker":
            metadata = dict(self.engine.meeting_result or {})
            metadata["warnings"] = [*metadata.get("warnings", []), *self._meeting_capture_warnings]
            self.history.add_meeting(text or "No speech detected.", metadata)
            warnings = metadata.get("warnings", []) if metadata else []
            self.history.set_meeting_state("idle", "Meeting saved. " + " ".join(warnings) if warnings else "Meeting transcript saved." if text else "No speech detected.")
            self._meeting_audio = None
            self._meeting_capture_warnings = []
            self.history.notetaker.set_recovery(False)
            self.active_mode = "dictation"
            return
        text = expand_snippets(text, self.history.vocabulary_corrections())
        if self.history.settings.value("voice_commands", True, type=bool):
            text = apply_voice_commands(text)
        style = load_app_styles(self.history.settings).get(self._target_app) or self.history.style_choice.currentText()
        if style == CHATGPT_STYLE and text.strip():
            self.polish(text)
            return
        self.deliver_transcript(apply_style(text, style))

    def polish(self, text):
        """Clean a dictation with the signed-in ChatGPT account, off the UI thread."""
        self._polish_text = text
        self.processing = True
        self.update_controls()
        self.history.status_label.setText("Cleaning up with ChatGPT...")
        prompt = self.history.settings.value("cleanup_prompt", "").strip() or DEFAULT_CLEANUP_PROMPT
        if "\n" in text:
            prompt += " Keep the existing line breaks."
        try:
            client = self.assistant_features.get_client()
        except Exception as exc:
            self.polish_failed(str(exc))
            return
        # shortcut: no cancel button, a stalled request ends at the client's network timeout; add one if that bites.
        self.polish_job.start(lambda cancel: client.respond(prompt, text, cancel, lambda _: None))

    @Slot(object)
    def polished(self, answer):
        if not answer.strip():
            self.polish_failed("ChatGPT returned no text.")
            return
        self._finish_polish(answer.strip(), "Your transcript is ready.")

    @Slot(str)
    def polish_failed(self, message):
        self._finish_polish(clean_text(self._polish_text), f"{message} Used local cleanup instead.")

    def _finish_polish(self, text, message):
        self.polish_job.running = False
        self.processing = False
        self.update_controls(message)
        self.history.status_label.setText(message)
        self.deliver_transcript(text)

    def deliver_transcript(self, text):
        text = expand_snippets(text, self.history.snippets())
        self.last_text = text
        self._last_record = None
        self.copy_action.setEnabled(bool(text))
        self.history.transcript_ready.emit(text)
        self.overlay.state = "Ready"
        self.overlay.text = text or "No speech detected"
        if text:
            if text.strip():  # A lone "new line" is pasted but is not a note.
                self._last_record = self.history.add_transcript(text, self.recording_duration)
            QApplication.clipboard().setText(text)
            self.copy_action.setEnabled(True)
            if self._paste_on_complete:
                self._pending_paste = text
                self.paste_timer.start()
        if self._audio_interruption:
            message = self._audio_interruption + (" Captured text is available in Notes and on the clipboard." if text else " No text was captured.")
            self.history.status_label.setText(message)
            self.history.capture.set_session("error", message)
            self._audio_interruption = ""

    @Slot()
    def paste_when_released(self):
        if self.hotkeys and self.hotkeys.modifiers_active():
            return
        self.paste_timer.stop()
        text, self._pending_paste = self._pending_paste, ""
        if text and not self.closing:
            if self.history.isActiveWindow():
                return
            try:
                insert_text(text)
            except Exception as exc:
                self.error(f"Transcript copied, but paste failed: {exc}")

    def start_notetaker(self):
        if self.closing or self.notetaker_active or self.recording or self.processing or self._meeting_audio is not None:
            return
        try:
            self.handsfree.pause()
            self.stop_microphone_test()
            self.assistant_features.stop_speech()
            bridge_path()
            self.meeting_options = self.history.notetaker.processing_options()
            self._meeting_capture_warnings = []
            self.notetaker_chunks = queue.Queue()
            self.notetaker_mic = self.create_microphone(self.notetaker_chunks, self.level_changed.emit)
            self.system_audio = SystemAudioRecorder()
            self.system_audio.start()
            self.notetaker_mic.start()
            self.notetaker_active = True
            self.update_controls()
            self.history.status_label.setText("Recording meeting...")
            self.history.set_meeting_state("recording", "Recording microphone and computer audio. Stop when your meeting ends.")
        except Exception as exc:
            self.stop_meeting_capture()
            self.update_controls()
            self.history.set_meeting_state("idle", f"Could not start meeting capture: {exc}")

    def discard_meeting(self):
        if self.processing:
            return
        self._meeting_audio = None
        self._meeting_capture_warnings = []
        self.history.notetaker.set_recovery(False)
        self.history.set_meeting_state("idle", "Recording discarded.")

    def process_meeting(self):
        if self.closing or self.processing or self.recording or self._meeting_audio is None:
            return
        try:
            # Retry uses the current toggles so a failed optional model can be disabled.
            self.meeting_options = self.history.notetaker.processing_options()
            chunks = queue.Queue()
            for offset in range(0, len(self._meeting_audio), 3 * 16_000):
                chunks.put(self._meeting_audio[offset:offset + 3 * 16_000])
            chunks.put(None)
            self.processing = True
            self.active_mode = "notetaker"
            self.update_controls()
            self.history.notetaker.set_recovery(False)
            self.history.set_meeting_state("transcribing", "Processing meeting audio locally...")
            self.history.status_label.setText("Transcribing meeting...")
            # Whistle has no word times, so meetings fall back to Voz.
            model = "cohere" if self.history.engine_choice.currentData() == "cohere" else "voz"
            self.engine.run(chunks, model=model, meeting_options=self.meeting_options)
        except Exception as exc:
            self.error(str(exc))

    def stop_meeting_capture(self):
        errors = []
        system = np.empty(0, dtype=np.float32)
        for recorder in (self.notetaker_mic, self.system_audio):
            if recorder:
                try:
                    result = recorder.stop()
                    if recorder is self.system_audio:
                        system = result
                except Exception as exc:
                    errors.append(str(exc))
                    if recorder is self.system_audio:
                        available = recorder.captured_audio()
                        if isinstance(available, np.ndarray):
                            system = available
        return system, errors

    def stop_notetaker(self):
        if not self.notetaker_active:
            return
        try:
            self.notetaker_active = False
            self.history.input_meter.reset()
            system, errors = self.stop_meeting_capture()
            mic_chunks = []
            while not self.notetaker_chunks.empty():
                chunk = self.notetaker_chunks.get_nowait()
                if chunk is None:
                    break
                mic_chunks.append(chunk)
            mic = np.concatenate(mic_chunks) if mic_chunks else np.empty(0, dtype=np.float32)
            length = max(len(mic), len(system))
            if not length:
                self.history.set_meeting_state("idle", "Capture failed: " + "; ".join(errors) if errors else "No meeting audio was captured.")
                self.history.status_label.setText("No meeting audio captured")
                self.update_controls()
                return
            # Both are private copies: mix in place, a long meeting holds hundreds of megabytes.
            mixed, other = (mic, system) if len(mic) == length else (system, mic)
            mixed *= 0.5
            other *= 0.5
            mixed[:len(other)] += other
            self._meeting_audio = mixed
            if errors:
                self._meeting_capture_warnings.append("Capture error: " + "; ".join(errors) + ". Some audio may be missing.")
                self.history.set_meeting_state("idle", self._meeting_capture_warnings[0] + " Available audio is kept for Retry processing.")
                self.history.notetaker.set_recovery(True)
                self.update_controls()
            else:
                self.process_meeting()
        except Exception as exc:
            self.processing = False
            self.active_mode = "dictation"
            self.update_controls()
            self.history.set_meeting_state("idle", f"Meeting transcription failed: {exc}")

    @Slot(str)
    def error(self, message):
        remote = getattr(self, '_companion_audio_owner', None)
        if remote is not None:
            remote.audio_failed(message)
            return
        if self.closing:
            return
        self.speaker_mute.end()
        self._hands_free_turn = False
        if self.recorder and self.recorder.stream:
            try:
                self.recorder.stop()
            except Exception as exc:
                message += f"; microphone cleanup: {exc}"
        if self.active_mode == "tiny":
            self.tiny_window.finish("", message)
            self.active_mode = "dictation"
        if self._discard_assistant_transcript:
            self._discard_assistant_transcript = False
            self.processing = False
            self.recording = False
            self.active_mode = "dictation"
            self.update_controls()
            self.history.status_label.setText(self._audio_interruption or message)
            self._audio_interruption = ""
            return
        if self._audio_interruption:
            message = self._audio_interruption + " " + message
            self._audio_interruption = ""
        self.processing = False
        self.recording = False
        if self.active_mode == "reminder":
            self.history.reminders.status.setText(f"Reminder not saved. {message}")
            self.active_mode = "dictation"
        elif self.active_mode == "assistant":
            self.history.assistant_panel.status.setText(message)
            self.active_mode = "dictation"
        self.history.input_meter.reset()
        self.update_controls()
        self.history.capture.set_session("error", message)
        self.history.status_label.setText(message[:120])
        if self.active_mode == "notetaker":
            self.history.set_meeting_state("idle", f"Meeting transcription failed: {message}")
            self.history.notetaker.set_recovery(self._meeting_audio is not None)
            self.active_mode = "dictation"
            return
        self.overlay.state = "Error"
        self.overlay.text = message
        self.tray.showMessage("Neyra", message, QSystemTrayIcon.MessageIcon.Warning)

    def copy_last(self):
        if self.last_text:
            QApplication.clipboard().setText(self.last_text)

    def paste_last(self):
        # Same path as dictation: waits for the hotkey's modifiers to be released.
        if self.last_text and not self.closing:
            self._pending_paste = self.last_text
            self.paste_timer.start()

    def show_history(self):
        if self.history.isMinimized():
            self.history.showNormal()
        else:
            self.history.show()
        self.history.raise_()
        self.history.activateWindow()

    def tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.show_history()

    def quit(self):
        self.app.quit()

    @Slot()
    def cleanup(self):
        if self.closing:
            return
        self.closing = True
        if getattr(self, "tiny_window", None):
            self.tiny_window.stop_playback()
            if self.tiny_window.decoder:
                self.tiny_window.decoded()
        self.handsfree.close()
        self.audio_monitor.close()
        self.assistant_overlay_timer.stop()
        self.companion.close()
        if self._update_worker is not None:
            self._update_worker.close()
        if self.polish_job.running:
            # Quitting mid-request must not lose the dictation.
            self.history.add_transcript(clean_text(self._polish_text), self.recording_duration)
        self.polish_job.close()
        self.assistant_features.cleanup()
        self.reminder_timer.stop()
        self.feedback_timer.stop()
        for alert in tuple(self.notification_alerts):
            alert.close()
        for process in self.findChildren(QProcess):
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
                process.waitForFinished(1000)
        self.stop_microphone_test()
        self.history.notetaker.timer.stop()
        self.paste_timer.stop()
        if self.recorder:
            try:
                self.recorder.stop()
            except Exception:
                pass
        self.stop_meeting_capture()
        self.speaker_mute.close()
        self._meeting_audio = None
        self.engine.close()
        if self.hotkeys:
            self.hotkeys.stop()
        self.tray.hide()
        self.overlay.hide()
        self.history.hide()

def main():
    app = QApplication(sys.argv)
    app.setWindowIcon(app_icon())
    # Qt adopts the user's process locale on Unix. Keep C numeric formatting
    # locale-independent for JSON emitted by the native Whistle engine.
    locale.setlocale(locale.LC_NUMERIC, "C")
    app.setQuitOnLastWindowClosed(False)
    from .setup_ui import is_first_run
    # Ask before Assistant writes any settings of its own.
    first_run = "--background" not in sys.argv and is_first_run()
    controller = Assistant(app)
    if "--background" not in sys.argv or not QSystemTrayIcon.isSystemTrayAvailable():
        controller.show_history()
    if first_run:
        controller.history.show_setup()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
