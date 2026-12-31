"""Dashboard icons, theme and the dated transcript feed."""
import atexit
from datetime import date, datetime, timedelta
from functools import lru_cache
import math
import time
from PySide6.QtCore import Qt, QSize, QByteArray, Signal, QTimer, QEvent
from PySide6.QtGui import QIcon, QPixmap, QPainter, QPen, QColor
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication, QWidget, QScrollArea, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFrame, QMenu, QComboBox, QListView, QLineEdit,
    QSizePolicy, QToolButton, QDialog, QMessageBox, QTextEdit, QTabWidget, QCheckBox, QTableWidget,
    QTableWidgetItem, QAbstractItemView, QHeaderView, QProgressBar,
)
from .themes import THEME, color as theme_color
from .text_tools import meeting_brief
from .meeting import meeting_transcript, timestamp, speaker_label

PATHS = {
    "check": '<path d="m3 13 5 5L21 5"/>',
    "plus": '<path d="M4 12h16M12 4v16"/>',
    "forward": '<path d="m9 5 7 7-7 7"/>',
    "send": '<path d="M4 12 20 4l-7 17-2-8zM11 13l9-9"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
    "phone": '<rect x="6" y="2" width="12" height="20" rx="3"/><path d="M11 18h2"/>',
    "home": '<path d="m3 10 9-7 9 7v11H3zM9 21v-8h6v8"/>',
    "notes": '<path d="M5 3h14v18H5zM9 8h6M9 12h6M9 16h4"/>',
    "brand": '<path d="M3 9v6M7.5 4v16M12 7v10M16.5 2v20M21 10v4"/>',
    "assistant": '<path d="m12 2 2.8 7.2L22 12l-7.2 2.8L12 22l-2.8-7.2L2 12l7.2-2.8z"/>',
    "dictation": '<rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M9 22h6"/>',
    "notetaker": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/>',
    "reminders": '<path d="M5 17h14l-2-3V9a5 5 0 0 0-10 0v5zM10 20a2 2 0 0 0 4 0M12 2v2"/>',
    "insights": '<path d="M4 3v18h17M8 16v-5M13 16V6M18 16v-8"/>',
    "dictionary": '<path d="M6 3h9l4 4v14H6zM15 3v5h4M10 12v5h4v-5z"/>',
    "snippets": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="m8 8 13 13M8 16 21 3"/>',
    "style": '<path d="M3 5h12M9 5v16M16 11h6M19 11v10"/>',
    "settings": '<path d="M9.17 5.16 L10.59 4.74 L10.09 2.18 L13.91 2.18 L13.41 4.74 L14.83 5.16 L14.83 5.16 L16.14 5.87 L17.59 3.71 L20.29 6.41 L18.13 7.86 L18.84 9.17 L18.84 9.17 L19.26 10.59 L21.82 10.09 L21.82 13.91 L19.26 13.41 L18.84 14.83 L18.84 14.83 L18.13 16.14 L20.29 17.59 L17.59 20.29 L16.14 18.13 L14.83 18.84 L14.83 18.84 L13.41 19.26 L13.91 21.82 L10.09 21.82 L10.59 19.26 L9.17 18.84 L9.17 18.84 L7.86 18.13 L6.41 20.29 L3.71 17.59 L5.87 16.14 L5.16 14.83 L5.16 14.83 L4.74 13.41 L2.18 13.91 L2.18 10.09 L4.74 10.59 L5.16 9.17 L5.16 9.17 L5.87 7.86 L3.71 6.41 L6.41 3.71 L7.86 5.87 L9.17 5.16 Z"/><circle cx="12" cy="12" r="3.1"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9 8a3 3 0 0 1 6 1c0 2-3 2-3 5M12 17h.01"/>',
    "search": '<circle cx="10" cy="10" r="6"/><path d="m15 15 6 6"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V3H3v13h2"/>',
    "more": '<circle cx="12" cy="5" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="12" cy="19" r="1"/>',
    "sidebar": '<rect x="3" y="4" width="18" height="16" rx="1"/><path d="M9 4v16"/>',
    "close": '<path d="m6 6 12 12M6 18 18 6"/>',
    "minimize": '<path d="M5 12h14"/>',
    "maximize": '<rect x="5" y="5" width="14" height="14"/>',
    "wave": '<path d="M3 7v10M7 3v18M11 9v6M15 5v14M19 2v20M23 7v10"/>',
    "calendar": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 2v6M17 2v6M3 11h18M7 15h1M12 15h1M17 15h1"/>',
    "refresh": '<path d="M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-2l2 2M4 17l2 2a7 7 0 0 0 12-2"/>',
}


def icon(name, size=20, color=None):
    return _icon(name, size, color or theme_color("#1b233c"))


@lru_cache(maxsize=256)
def _icon(name, size, color):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><g fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{PATHS[name]}</g></svg>'
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


atexit.register(_icon.cache_clear)  # pixmaps must not outlive QApplication


def app_icon():
    """Opaque blue tile keeps the white waveform visible on any desktop theme."""
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
           '<rect x="1" y="1" width="30" height="30" rx="7" fill="#365bd6"/>'
           '<g transform="translate(5 5) scale(.9167)" fill="none" stroke="white" '
           'stroke-width="2.4" stroke-linecap="round">' + PATHS["brand"] + '</g></svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    result = QIcon()
    for size in (16, 20, 24, 32, 48, 64, 128, 256):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        result.addPixmap(pixmap)
    return result


def icon_button(name, tooltip, parent=None):
    button = QPushButton(parent)
    button.setObjectName("iconButton")
    button.setProperty("neyra_icon", name)
    button.setIcon(icon(name))
    button.setIconSize(QSize(18, 18))
    button.setFixedSize(30, 30)
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setAutoDefault(False)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class LazyFeed(QScrollArea):
    """A scrolling list that builds its rows only when they are shown or read."""
    SEARCH_DELAY = 120  # ms without typing before the visible rows are rebuilt
    _due = Signal()

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pending = False
        # Queued: runs before the next paint, and several changes in one event build once.
        self._due.connect(self.flush, Qt.ConnectionType.QueuedConnection)
        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(self.SEARCH_DELAY)
        self._typing.timeout.connect(self.flush)

    def build(self):
        """Return the new content widget. Set by the owner or a subclass."""
        raise NotImplementedError

    def rebuild(self, typing=False):
        self.pending = True
        if self.isVisible():
            if typing:
                self._typing.start()
            else:
                self._due.emit()

    def flush(self):
        if not self.pending:
            return
        self.pending = False
        scroll = self.verticalScrollBar().value()
        content = self.build()
        old = self.takeWidget()
        self.setWidget(content)
        if old:
            old.deleteLater()
        self.updateGeometry()
        self.verticalScrollBar().setValue(scroll)

    def widget(self):
        self.flush()
        return super().widget()

    def showEvent(self, event):
        if self.pending:
            self._due.emit()
        super().showEvent(event)


class InputMeter(QWidget):
    """RMS input level in dBFS, with a short decay between audio callbacks."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(100, 24)
        self.setMaximumHeight(30)
        self.setAccessibleName("Microphone input level")
        self.level = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.decay)

    def set_level(self, rms):
        db = 20 * math.log10(max(float(rms), 0.00001)) if math.isfinite(rms) else -100
        self.level = max(0, min(1, (db + 60) / 60))
        self.setAccessibleDescription(f"{db:.0f} dBFS")
        self.timer.start()
        self.update()

    def decay(self):
        self.level = max(0, self.level - 0.025)
        if self.level == 0:
            self.timer.stop()
        self.update()

    def reset(self):
        self.timer.stop()
        self.level = 0
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = self.property("onDark")
        idle = QColor("#718bad" if dark else theme_color("#dde0e7"))
        active = QColor("#6ce0ff" if dark else "#0071df")
        count = max(12, min(96, self.width() // 7))
        step = self.width() / count
        lit = round(self.level * count)
        peak = QColor("#ffb85a")
        for i in range(count):
            height = 5 if i >= lit else min(22, self.height() - 4)
            bar = peak if i >= count * .85 else active
            painter.setBrush(bar if i < lit else idle)
            painter.drawRoundedRect(int((i + .5) * step) - 2, (self.height() - height) // 2, 4, height, 2, 2)


class DictationPanel(QFrame):
    toggle_requested = Signal()
    settings_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("captureCard")
        self.shortcut_hint = "Record here, or dictate into another app."
        self.session_state = "idle"
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        from .workspace_ui import wave
        self.banner = QLabel()
        self.banner.setScaledContents(True)
        self.banner.setMinimumSize(0, 0)
        # Height must not be Ignored: height-for-width then counts it as 0 and the tiles cover it.
        self.banner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.banner.setPixmap(wave())
        self.banner.setFixedHeight(225)
        top = QVBoxLayout(self.banner)
        top.setContentsMargins(4, 22, 16, 4)
        line = QHBoxLayout()
        self.greeting = QLabel()
        self.greeting.setObjectName("greeting")
        line.addWidget(self.greeting, 1)
        self.search = QPushButton("Search notes")
        self.search.setProperty("neyra_icon", "search")
        self.search.setIcon(icon("search", 18))
        line.addWidget(self.search, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addLayout(line)
        self.title = QLabel("Ready when you are.")
        self.title.setObjectName("captureTitle")
        top.addWidget(self.title)
        self.detail = QLabel(self.shortcut_hint)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setMaximumHeight(45)
        self.detail.hide()
        top.addWidget(self.detail)
        top.addStretch()
        self.meter = InputMeter()
        self.meter.hide()
        top.addWidget(self.meter)
        box.addWidget(self.banner)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(12)
        self.record_button = QToolButton()
        self.record_button.setText("Start dictation")
        self.record_button.setObjectName("recordButton")
        self.record_button.setIcon(icon("dictation", 28, "#ffffff"))
        self.record_button.clicked.connect(self.toggle_requested.emit)
        self.actions.addWidget(self.record_button, 1)
        box.addLayout(self.actions)
        info = QHBoxLayout()
        self.model_badge = QLabel("Whistle · Loading")
        self.model_badge.setObjectName("muted")
        info.addWidget(self.model_badge)
        self.model_detail = QLabel("Loading the local model...")
        self.model_detail.setObjectName("muted")
        self.model_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.model_detail.setWordWrap(True)
        info.addWidget(self.model_detail, 1)
        info.addStretch()
        self.microphone_button = QPushButton("Microphone settings")
        self.microphone_button.setObjectName("textButton")
        self.microphone_button.clicked.connect(self.settings_requested.emit)
        self.tiny_open = QPushButton("Open transcript")
        self.tiny_open.hide()
        info.addWidget(self.tiny_open)
        info.addWidget(self.microphone_button)
        box.addLayout(info)
        self.progress = QProgressBar()
        self.progress.setObjectName("modelProgress")
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Model progress")
        box.addWidget(self.progress)

    def set_session(self, state, message=None):
        self.session_state = state
        self.detail.setVisible(state != "idle" or bool(message))
        self.meter.setVisible(state == "recording")
        self.title.setText({"idle": "Ready when you are", "recording": "Listening to you",
                            "processing": "Putting your words together", "error": "Something needs attention",
                            "meeting": "Notetaker is active"}[state])
        self.record_button.setText("Stop and transcribe" if state == "recording" else "Start dictation")
        self.record_button.setEnabled(state not in ("processing", "meeting"))
        self.record_button.setProperty("recording", state == "recording")
        self.record_button.style().unpolish(self.record_button)
        self.record_button.style().polish(self.record_button)
        detail = message or {"idle": self.shortcut_hint,
                                       "recording": "Speak naturally. Stop recording when you finish.",
                                       "processing": "Your recording is being transcribed locally.",
                                       "meeting": "Finish your meeting before starting a dictation.",
                                       "error": "Check your microphone and model settings, then try again."}[state]
        self.detail.setText(detail[:400])
        self.detail.setToolTip(detail)
        if state != "recording":
            self.meter.reset()

    def set_model_status(self, model, state, detail, percent=-1):
        names = {"idle": "Not loaded", "loading": "Loading", "downloading": "Downloading",
                 "ready": "Ready", "transcribing": "Transcribing", "error": "Needs attention"}
        self.tiny_open.setVisible(model.startswith("tiny_"))
        label = "TinyASR" if model.startswith("tiny_") else model.title()
        self.model_badge.setText(f"{label} · {names.get(state, state.title())}")
        self.model_detail.setVisible(state != "ready")
        self.model_badge.setToolTip(detail)
        self.model_badge.setProperty("state", state)
        self.model_badge.style().unpolish(self.model_badge)
        self.model_badge.style().polish(self.model_badge)
        self.model_detail.setText(detail[:240])
        self.model_detail.setToolTip(detail)
        self.progress.setVisible(state in ("loading", "downloading", "transcribing"))
        self.progress.setRange(0, 0 if percent < 0 else 100)
        self.progress.setValue(max(0, percent))


class DashboardComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setView(QListView(self))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(10)
        self.currentTextChanged.connect(self.setToolTip)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme_color("#565a6a")), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width() - 19, self.height() // 2
        painter.drawLine(x - 4, y - 2, x, y + 2)
        painter.drawLine(x, y + 2, x + 4, y - 2)


class NotetakerPanel(QWidget):
    followups_requested = Signal(object)
    start_requested = Signal()
    stop_requested = Signal()
    delete_requested = Signal(object)
    intro_dismissed = Signal()
    settings_requested = Signal()
    record_updated = Signal()
    refreshed = Signal()
    empty_start = Signal()
    options_changed = Signal()
    retry_requested = Signal()
    discard_requested = Signal()

    def __init__(self, records, show_intro=True):
        super().__init__()
        self.records = records
        self.state = "idle"
        self._show_intro = show_intro
        self.started_at = 0
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.update_elapsed)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel("Meeting notes")
        title.setObjectName("heading")
        header.addWidget(title)
        header.addStretch()
        settings = icon_button("settings", "Transcription settings")
        settings.clicked.connect(self.settings_requested.emit)
        header.addWidget(settings)
        self.start_button = QPushButton("Start Notetaker")
        self.start_button.setObjectName("meetingStart")
        self.start_button.setProperty("neyra_icon", "notetaker")
        self.start_button.setIcon(icon("notetaker", 17))
        self.start_button.clicked.connect(self.toggle_recording)
        header.addWidget(self.start_button)
        root.addLayout(header)

        self.overview = overview = QFrame()
        overview.setObjectName("meetingOverview")
        overview_box = QVBoxLayout(overview)
        overview_box.setContentsMargins(20, 16, 20, 24)
        overview_box.setSpacing(8)
        today = QLabel("TODAY")
        today.setStyleSheet("font-size: 12px; letter-spacing: 1px;")
        overview_box.addWidget(today)
        self.intro = QFrame()
        self.intro.setObjectName("meetingIntro")
        intro_box = QHBoxLayout(self.intro)
        intro_box.setContentsMargins(16, 15, 16, 15)
        mark = QLabel()
        mark.setPixmap(icon("dictation", 28, "#418bf2").pixmap(28, 28))
        intro_box.addWidget(mark)
        intro_text = QVBoxLayout()
        intro_text.addWidget(QLabel("Meet your new meeting notes"))
        hint = QLabel("Record your mic and computer audio, then keep the transcript.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        intro_text.addWidget(hint)
        intro_box.addLayout(intro_text, 1)
        skip = QPushButton("Skip")
        skip.setObjectName("textButton")
        skip.clicked.connect(self.dismiss_intro)
        intro_box.addWidget(skip)
        learn = QPushButton("How it works")
        learn.setObjectName("primary")
        learn.clicked.connect(self.show_capture_info)
        intro_box.addWidget(learn)
        self.intro.setVisible(show_intro)
        overview_box.addWidget(self.intro)
        self.capture_icon = QLabel()
        self.capture_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.capture_icon.setPixmap(icon("calendar", 25, "#418bf2").pixmap(25, 25))
        overview_box.addSpacing(2)
        overview_box.addWidget(self.capture_icon)
        self.capture_title = QLabel("Ready for your next meeting")
        self.capture_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.capture_title.setObjectName("sectionTitle")
        overview_box.addWidget(self.capture_title)
        self.status = QLabel("Start Notetaker to capture microphone and computer audio.")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        overview_box.addWidget(self.status)
        recovery = QHBoxLayout()
        self.retry_button = QPushButton("Retry processing")
        self.discard_button = QPushButton("Discard recording")
        self.retry_button.clicked.connect(self.retry_requested.emit)
        self.discard_button.clicked.connect(self.discard_requested.emit)
        recovery.addWidget(self.retry_button)
        recovery.addWidget(self.discard_button)
        recovery.addStretch()
        overview_box.addLayout(recovery)
        self.set_recovery(False)
        options = QHBoxLayout()
        self.speaker_toggle = QCheckBox("Speaker labels")
        self.cleanup_toggle = QCheckBox("Clean audio")
        self.organize_toggle = QCheckBox("Organize notes")
        self.speaker_toggle.setToolTip("Use Who to identify speakers. Overlapping voices can be uncertain.")
        self.cleanup_toggle.setToolTip("Use Clear before transcription. Speech cleanup also reduces music and other sounds.")
        self.organize_toggle.setToolTip("Suggest an editable title and use Gist for topic tags.")
        self.organize_toggle.setChecked(True)
        for toggle in (self.speaker_toggle, self.cleanup_toggle, self.organize_toggle):
            toggle.toggled.connect(lambda _checked: self.options_changed.emit())
            options.addWidget(toggle)
        options.addStretch()
        overview_box.addLayout(options)
        language_row = QHBoxLayout()
        language_row.addWidget(QLabel("Meeting language"))
        self.language_choice = DashboardComboBox()
        self.language_choice.setAccessibleName("Meeting language")
        for code, name in (("en", "English"), ("es", "Spanish"), ("fr", "French"), ("it", "Italian"), ("pt", "Portuguese"), ("de", "German"), ("ja", "Japanese"), ("ko", "Korean"), ("zh", "Chinese")):
            self.language_choice.addItem(name, code)
        self.language_choice.currentIndexChanged.connect(lambda _index: self.options_changed.emit())
        language_row.addWidget(self.language_choice)
        language_row.addStretch()
        overview_box.addLayout(language_row)
        timing_note = QLabel("Word timestamps use Voz or Cohere, then Align. Choose the spoken language for refinement.")
        timing_note.setObjectName("muted")
        timing_note.setWordWrap(True)
        overview_box.addWidget(timing_note)
        model_credit = QLabel('<a href="https://desertant.com">Meeting models powered by Desert Ant Labs</a>')
        model_credit.setOpenExternalLinks(True)
        model_credit.setObjectName("muted")
        overview_box.addWidget(model_credit)
        root.addWidget(overview)

        self.history_box = QWidget()
        history = QVBoxLayout(self.history_box)
        history.setContentsMargins(0, 0, 0, 0)
        history.setSpacing(12)
        tabs = QHBoxLayout()
        tab = QLabel("Past notes")
        tab.setObjectName("pastNotes")
        tabs.addWidget(tab)
        self.count = QLabel()
        self.count.setObjectName("muted")
        tabs.addWidget(self.count)
        tabs.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search meeting notes")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(280)
        self.search.hide()
        self.search.textChanged.connect(lambda: self.feed.rebuild(typing=True))
        tabs.addWidget(self.search)
        search_button = icon_button("search", "Search meeting notes")
        search_button.clicked.connect(self.toggle_search)
        tabs.addWidget(search_button)
        history.addLayout(tabs)
        self.feed = LazyFeed()
        self.feed.build = self.build_cards
        history.addWidget(self.feed, 1)
        root.addWidget(self.history_box, 1)
        self.refresh()

    def show_section(self, section):
        """"options" is recording only, "history" is saved meetings only, "all" is both."""
        self.overview.setVisible(section != "history")
        self.history_box.setVisible(section != "options")

    def dismiss_intro(self):
        self._show_intro = False
        self.intro.hide()
        self.intro_dismissed.emit()

    def resizeEvent(self, event):
        # The optional introduction must not squeeze the recording controls.
        if hasattr(self, "intro"):
            self.intro.setVisible(self._show_intro and self.height() >= 600)
        super().resizeEvent(event)

    def toggle_search(self):
        self.search.setVisible(not self.search.isVisible())
        if self.search.isVisible():
            self.search.setFocus()
        else:
            self.search.clear()

    def show_capture_info(self):
        QMessageBox.information(self, "Meeting capture", "Neyra records your default microphone and speaker output.\n\nMeetings use Voz, or Cohere when you selected it, for transcription and Align for word timestamps. Enable Speaker labels for Who, Clean audio for Clear, or Organize notes for suggested titles and Gist topic tags. These options apply to new recordings.\n\nOpen a saved meeting for its transcript, individual word times, an extractive summary and detected next steps. Model files download on first use; processing stays local.")

    def processing_options(self):
        return {"speakers": self.speaker_toggle.isChecked(), "cleanup": self.cleanup_toggle.isChecked(), "organize": self.organize_toggle.isChecked(), "language": self.language_choice.currentData()}

    def set_recovery(self, available):
        self.retry_button.setVisible(available)
        self.discard_button.setVisible(available)
        self.start_button.setEnabled(not available and self.state != "transcribing")

    def toggle_recording(self):
        if self.state == "recording":
            self.stop_requested.emit()
        elif self.state == "idle":
            self.start_requested.emit()

    def set_state(self, state, message=None):
        self.state = state
        for toggle in (self.speaker_toggle, self.cleanup_toggle, self.organize_toggle):
            toggle.setEnabled(state == "idle")
        self.language_choice.setEnabled(state == "idle")
        self.start_button.setEnabled(state != "transcribing")
        self.start_button.setText({"idle": "Start Notetaker", "recording": "Stop and transcribe", "transcribing": "Transcribing..."}[state])
        if state == "recording":
            self.started_at = time.monotonic()
            self.timer.start()
            self.update_elapsed()
        else:
            self.timer.stop()
            self.capture_title.setText("Preparing your notes" if state == "transcribing" else "Ready for your next meeting")
        if message:
            self.status.setText(message)

    def update_elapsed(self):
        seconds = int(time.monotonic() - self.started_at)
        self.capture_title.setText(f"Recording meeting  {seconds // 60:02d}:{seconds % 60:02d}")

    def refresh(self):
        self.count.setText(f"{len(self.records)} saved" if self.records else "")
        self.feed.rebuild()
        self.refreshed.emit()

    def build_cards(self):
        query = self.search.text().casefold().strip()
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        matches = [record for record in reversed(self.records) if not query or query in " ".join((record["text"], record.get("title", ""), " ".join(topic["name"] for topic in record.get("topics", [])))).casefold()]
        for record in matches:
            card = QFrame()
            card.setObjectName("meetingCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(18, 16, 16, 16)
            mark = QLabel()
            mark.setPixmap(icon("dictionary", 22, "#418bf2").pixmap(22, 22))
            row.addWidget(mark)
            text = QVBoxLayout()
            stamp = datetime.fromisoformat(record["time"])
            title = QLabel(record.get("title") or stamp.strftime("Meeting · %B %d, %I:%M %p").replace(" 0", " "))
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setWordWrap(True)
            text.addWidget(title)
            if record.get("title"):
                date = QLabel(stamp.strftime("%B %d, %I:%M %p"))
                date.setObjectName("muted")
                text.addWidget(date)
            if record.get("topics"):
                tags = QLabel(" · ".join(topic["name"] for topic in record["topics"]))
                tags.setObjectName("muted")
                tags.setTextFormat(Qt.TextFormat.PlainText)
                tags.setWordWrap(True)
                text.addWidget(tags)
            summary, _ = meeting_brief(record["text"][:1000])  # the card shows 155 characters
            preview = QLabel(summary[:155] + ("..." if len(summary) > 155 else ""))
            preview.setObjectName("muted")
            preview.setTextFormat(Qt.TextFormat.PlainText)
            preview.setWordWrap(True)
            text.addWidget(preview)
            row.addLayout(text, 1)
            open_button = QPushButton("Open notes")
            open_button.setAutoDefault(False)
            open_button.clicked.connect(lambda checked=False, value=record: self.open_meeting(value))
            row.addWidget(open_button)
            more = icon_button("more", "Meeting options")
            menu = QMenu(more)
            menu.addAction("Copy transcript", lambda value=record: QApplication.clipboard().setText(meeting_transcript(value)))
            menu.addAction("Copy plain text", lambda value=record["text"]: QApplication.clipboard().setText(value))
            menu.addAction("Delete meeting", lambda value=record: self.delete_requested.emit(value))
            more.setMenu(menu)
            row.addWidget(more)
            box.addWidget(card)
        if not matches:
            empty = QFrame()
            empty.setObjectName("meetingEmpty")
            row = QHBoxLayout(empty)
            row.setContentsMargins(18, 18, 18, 18)
            mark = QLabel()
            mark.setPixmap(icon("dictionary", 22, "#418bf2").pixmap(22, 22))
            row.addWidget(mark)
            text = QLabel("No matching meetings" if query else "Your meetings will appear here")
            text.setObjectName("muted")
            row.addWidget(text, 1)
            if not query:
                start = QPushButton("Record a meeting")
                start.setAutoDefault(False)
                start.clicked.connect(self.empty_start)
                row.addWidget(start)
            box.addWidget(empty)
        box.addStretch()
        return content

    def open_meeting(self, record):
        dialog = QDialog(self)
        dialog.setWindowTitle("Meeting notes")
        dialog.resize(760, 560)
        from .themes import stylesheet
        dialog.setStyleSheet(stylesheet())
        box = QVBoxLayout(dialog)
        box.setContentsMargins(24, 24, 24, 24)
        title = QLineEdit(record.get("title") or "Meeting notes")
        title.setMaxLength(160)
        title.setAccessibleName("Meeting title")
        box.addWidget(title)
        topics = QLabel(" · ".join(topic["name"] for topic in record.get("topics", [])))
        topics.setTextFormat(Qt.TextFormat.PlainText)
        topics.setWordWrap(True)
        topics.setObjectName("muted")
        topics.setVisible(bool(record.get("topics")))
        box.addWidget(topics)
        if record.get("warnings"):
            warning = QLabel("\n".join(record["warnings"]))
            warning.setTextFormat(Qt.TextFormat.PlainText)
            warning.setWordWrap(True)
            box.addWidget(warning)
        tabs = QTabWidget()
        summary, actions = meeting_brief(record["text"])
        for name, value in (("Summary", summary), ("Next steps", "\n\n".join(actions) or "No follow-up phrases detected."), ("Transcript", meeting_transcript(record))):
            editor = QTextEdit()
            editor.setReadOnly(True)
            editor.setPlainText(value)
            tabs.addTab(editor, name)
        if record.get("words"):
            table = QTableWidget(len(record["words"]), 4)
            table.setHorizontalHeaderLabels(["Word", "Start", "End", "Speaker"])
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            for row, word in enumerate(record["words"]):
                for col, value in enumerate((word["text"], timestamp(word["start"]), timestamp(word["end"]), speaker_label(word) if record.get("speaker_labels") else "")):
                    cell = QTableWidgetItem(value)
                    if col in (1, 2):
                        cell.setToolTip("Refined by Align" if word.get("refined") else "Original Voz boundary kept")
                    table.setItem(row, col, cell)
            tabs.addTab(table, "Word timestamps")
        box.addWidget(tabs, 1)
        buttons = QHBoxLayout()
        save = QPushButton("Save title")
        def save_title():
            record["title"] = title.text().strip() or "Meeting notes"
            self.record_updated.emit()
            self.refresh()
        save.clicked.connect(save_title)
        buttons.addWidget(save)
        followups = QPushButton("Plan follow-ups with Luna")
        def open_followups():
            dialog.accept()
            self.followups_requested.emit(record)
        followups.clicked.connect(open_followups)
        buttons.addWidget(followups)
        buttons.addStretch()
        copy = QPushButton("Copy transcript")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(meeting_transcript(record)))
        buttons.addWidget(copy)
        box.addLayout(buttons)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()


class NoteRow(QFrame):
    """A note card whose copy button shows its icon on hover or keyboard focus."""
    def __init__(self):
        super().__init__()
        self.setObjectName("transcriptRow")
        self.copy = icon_button("copy", "Copy note")
        # Without this property a theme change would not repaint the hidden icon back in.
        self.copy.setProperty("neyra_icon", None)
        self.copy.setIcon(QIcon())
        self.copy.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # a click must keep the text selection
        self.copy.installEventFilter(self)

    def show_copy(self, visible):
        self.copy.setIcon(icon("copy", 18) if visible else QIcon())

    def enterEvent(self, event):
        self.show_copy(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.show_copy(self.copy.hasFocus())
        super().leaveEvent(event)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.FocusIn:
            self.show_copy(True)
        elif event.type() == QEvent.Type.FocusOut:
            self.show_copy(self.underMouse())
        return False


class TranscriptFeed(LazyFeed):
    PAGE = 50  # rows built at once; search still covers every note
    open_meeting = Signal(object)
    delete_requested = Signal(object)
    edit_requested = Signal(object)
    pin_requested = Signal(object)
    tags_requested = Signal(object)
    correction_requested = Signal(str)  # text selected on the card, may be empty
    word_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.records = []
        self.query = ""
        self.show_first_date = True
        self.meetings = []
        self.limit = self.PAGE

    def show_more(self):
        self.limit += self.PAGE
        self.refresh()

    def refresh(self, records=None, query=None):
        if records is not None:
            self.records = records
        if query is not None:
            self.query = query.casefold().strip()
            self.limit = self.PAGE
        self.rebuild(typing=query is not None and records is None)

    def build(self):
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        found = 0
        symbols = {}
        heading = None
        today = date.today()
        entries = [(record, False) for record in self.records] + [(record, True) for record in self.meetings]
        for record, meeting in sorted(reversed(entries), key=lambda entry: (bool(entry[0].get("pinned")), entry[0]["time"]), reverse=True):
            tags = record.get("tags", [])
            if self.query and self.query not in " ".join([record.get("title", ""), record["text"], *tags]).casefold():
                continue
            found += 1
            if found > self.limit:
                continue
            stamp = datetime.fromisoformat(record["time"])
            day = stamp.date()
            group = ("Pinned" if record.get("pinned") else "Today" if day == today
                     else "Yesterday" if day == today - timedelta(days=1) else stamp.strftime("%d %B %Y"))
            if group != heading:
                heading = group
                header = QLabel(group)
                header.setObjectName("sectionTitle")
                layout.addWidget(header)
            row = NoteRow()
            cells = QHBoxLayout(row)
            cells.setContentsMargins(14, 8, 10, 8)
            cells.setSpacing(10)
            mark = QLabel()
            symbol = "calendar" if meeting else "notes"
            mark.setProperty("symbol", symbol)
            if symbol not in symbols:
                symbols[symbol] = icon(symbol, 22).pixmap(22, 22)
            mark.setPixmap(symbols[symbol])
            cells.addWidget(mark)
            lines = QVBoxLayout()
            lines.setSpacing(2)
            text = QLabel((record.get("title") or record["text"]) if meeting else record["text"])
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            text.setObjectName("rowTitle")
            lines.addWidget(text)
            when = stamp.strftime("%d %b  ·  %H:%M" if record.get("pinned") else "%H:%M")
            meta = QLabel("  ·  ".join([when, *(f"#{tag}" for tag in tags)]))
            meta.setTextFormat(Qt.TextFormat.PlainText)
            meta.setWordWrap(True)
            meta.setObjectName("muted")
            lines.addWidget(meta)
            cells.addLayout(lines, 1)
            copy = lambda _=False, value=record["text"]: QApplication.clipboard().setText(value)
            row.copy.clicked.connect(copy)
            cells.addWidget(row.copy)
            more = icon_button("more", "Note options")
            more.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            menu = QMenu(more)
            if meeting:
                menu.addAction("Open meeting", lambda _=False, r=record: self.open_meeting.emit(r))
            else:
                menu.addAction("Edit transcript...", lambda _=False, r=record: self.edit_requested.emit(r))
            menu.addAction("Copy text", copy)
            menu.addAction("Unpin" if record.get("pinned") else "Pin", lambda _=False, r=record: self.pin_requested.emit(r))
            menu.addAction("Edit tags...", lambda _=False, r=record: self.tags_requested.emit(r))
            menu.addAction("Add correction...", lambda _=False, label=text: self.correction_requested.emit(label.selectedText()))
            menu.addAction("Add to dictionary...", lambda _=False, label=text: self.word_requested.emit(label.selectedText()))
            if not meeting:
                menu.addAction("Delete transcript", lambda _=False, value=record: self.delete_requested.emit(value))
            more.setMenu(menu)
            cells.addWidget(more)
            layout.addWidget(row)
        if found > self.limit:
            button = QPushButton(f"Show more ({found - self.limit} older)")
            button.setAutoDefault(False)
            button.clicked.connect(self.show_more)
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
        if not found:
            empty = QWidget()
            box = QVBoxLayout(empty)
            box.setContentsMargins(30, 70, 30, 60)
            box.setSpacing(15)
            mic = QLabel()
            mic.setPixmap(icon("dictation", 46, "#365bd6").pixmap(46, 46))
            box.addWidget(mic, 0, Qt.AlignmentFlag.AlignHCenter)
            title = QLabel("No matching transcriptions" if self.query else "Your voice, put into words")
            title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            title.setStyleSheet("font-size: 21px; font-weight: 600;")
            box.addWidget(title)
            hint = QLabel("Try a different search." if self.query else "Start a recording from Home, or use Dictate to speak into another app.")
            hint.setObjectName("muted")
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint.setWordWrap(True)
            box.addWidget(hint)
            layout.addWidget(empty)
        layout.addStretch()
        return content
