"""The personal workspace overview. Recording and navigation stay with the owner."""
from datetime import datetime
import textwrap
from PySide6.QtCore import Qt, Signal, QSize
from .ui import icon
from PySide6.QtWidgets import QScrollArea, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton, QToolButton, QSizePolicy


class HomePanel(QScrollArea):
    navigate = Signal(int)
    remind = Signal()
    meeting = Signal()
    ask_notes = Signal()
    companion = Signal()

    def __init__(self, capture):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self.setWidget(content)
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 4, 0)
        box.setSpacing(10)
        self.capture = capture
        box.addWidget(capture)
        for title, symbol, page in (("New meeting", "calendar", 1), ("Reminder", "reminders", 7),
                                    ("Ask my notes", "assistant", 8)):
            button = QToolButton()
            button.setText(title)
            button.setProperty("neyra_icon", symbol)
            button.setIcon(icon(symbol, 28))
            if page == 8:
                button.clicked.connect(self.ask_notes.emit)
            else:
                button.clicked.connect(lambda _=False, i=page: self.navigate.emit(i))
            capture.actions.addWidget(button, 1)
        for i in range(capture.actions.count()):
            tile = capture.actions.itemAt(i).widget()
            tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            tile.setIconSize(QSize(28, 28))
            tile.setFixedHeight(106)
            tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            tile.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.note_labels, self.reminder_labels = [], []
        self.timestamps = {}
        self.rows = {}
        for title, destination, labels in (("Recent notes", 0, self.note_labels),
                                           ("Coming up", 7, self.reminder_labels)):
            header = QHBoxLayout()
            heading = QLabel(title)
            heading.setObjectName("sectionTitle")
            header.addWidget(heading, 1)
            button = QPushButton("See all")
            button.setObjectName("textButton")
            button.setAccessibleName(f"See all {title.lower()}")
            button.clicked.connect(lambda _=False, page=destination: self.navigate.emit(page))
            header.addWidget(button)
            box.addLayout(header)
            card = QFrame()
            card.setObjectName("homeCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            for i in range(3):
                row = QWidget()
                line = QHBoxLayout(row)
                line.setContentsMargins(20, 15, 16, 15)
                line.setSpacing(16)
                mark = QLabel()
                mark.setProperty("symbol", "notes" if destination == 0 else "reminders")
                line.addWidget(mark)
                text = QVBoxLayout()
                text.setSpacing(3)
                label = QLabel()
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
                label.setObjectName("homeEntry")
                text.addWidget(label)
                stamp = QLabel()
                stamp.setObjectName("muted")
                text.addWidget(stamp)
                line.addLayout(text, 1)
                self.timestamps[label] = stamp
                self.rows[label] = row
                layout.addWidget(row)
                labels.append(label)
            box.addWidget(card)
        local = QLabel("Your voice stays on this PC. You choose what to share with ChatGPT.")
        local.setObjectName("muted")
        local.setWordWrap(True)
        box.addWidget(local)
        box.addStretch()

    def refresh(self, records, meetings, reminders):
        hour = datetime.now().hour
        self.capture.greeting.setText("Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening")
        recent = sorted(records + meetings, key=lambda r: r["time"], reverse=True)[:3]
        upcoming = sorted((r for r in reminders if r["status"] == "pending"),
                          key=lambda r: r["due_at"])[:3]
        for labels, entries, empty, reminder in (
            (self.note_labels, recent, "A thought worth keeping? Capture your first note.", False),
            (self.reminder_labels, upcoming, 'Try saying "remind me in an hour to stretch".', True),
        ):
            for index, label in enumerate(labels):
                stamp = self.timestamps[label]
                stamp.setVisible(index < len(entries))
                self.rows[label].setVisible(index < len(entries) or index == 0)
                if index >= len(entries):
                    label.setText(empty if index == 0 else "")
                    label.setToolTip("")
                    continue
                entry = entries[index]
                when = (datetime.fromtimestamp(entry["due_at"]) if reminder
                        else datetime.fromisoformat(entry["time"]))
                title = entry.get("title") or entry["text"]
                stamp.setText(when.strftime("%d %b · %H:%M"))
                label.setText(textwrap.shorten(title, 100, placeholder="…"))
                label.setToolTip(title[:1000])
