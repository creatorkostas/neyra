"""Reminder command entry, saved reminders and a notification fallback."""
from datetime import datetime
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
    QVBoxLayout, QWidget,
)
from .ui import LazyFeed, icon, icon_button
from .themes import stylesheet


def due_label(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%a, %d %b %Y at %H:%M")


class RemindersPanel(QWidget):
    records_changed = Signal(object)
    speak_requested = Signal()
    command_submitted = Signal(str)
    remove_requested = Signal(str)
    snooze_requested = Signal(str, str)
    done_requested = Signal(str)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self.filters = []
        self.completed = False
        bar = QHBoxLayout()
        for title in ("Upcoming", "Completed"):
            button = QPushButton(title)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.clicked.connect(lambda _=False, done=title == "Completed": self.filter(done))
            self.filters.append(button)
            bar.addWidget(button)
        bar.addStretch()
        add = icon_button("plus", "Add reminder")
        add.setObjectName("round")
        add.setFixedSize(42, 42)
        add.clicked.connect(self.show_form)
        bar.addWidget(add)
        layout.addLayout(bar)
        card = self.form = QFrame()
        card.hide()
        card.setObjectName("settingsCard")
        box = QVBoxLayout(card)
        box.setContentsMargins(22, 18, 22, 18)
        box.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel("A reminder, in your own words")
        title.setObjectName("sectionTitle")
        header.addWidget(title, 1)
        self.speak_button = QPushButton("Speak a reminder")
        self.speak_button.setObjectName("primary")
        self.speak_button.setIcon(icon("reminders", color="#ffffff"))
        self.speak_button.clicked.connect(self.speak_requested.emit)
        header.addWidget(self.speak_button)
        box.addLayout(header)
        self.shortcut_hint = QLabel('Say "remind me in an hour to take out the garbage", or type it below.')
        self.shortcut_hint.setWordWrap(True)
        box.addWidget(self.shortcut_hint)
        command_row = QHBoxLayout()
        self.command = QLineEdit()
        self.command.setPlaceholderText("Remind me in twenty-five minutes to check the oven")
        self.command.setAccessibleName("Reminder command")
        self.command.setClearButtonEnabled(True)
        self.command.setMaxLength(2500)
        self.add_button = QPushButton("Add reminder")
        self.add_button.clicked.connect(self.submit)
        self.command.returnPressed.connect(self.submit)
        command_row.addWidget(self.command, 1)
        command_row.addWidget(self.add_button)
        box.addLayout(command_row)
        self.status = QLabel("You can also type a command above. Each reminder stays on this computer.")
        self.status.setObjectName("settingStatus")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        note = QLabel("Keep Neyra running in the tray for on-time notifications. If it was closed, overdue reminders appear when you reopen it.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        box.addWidget(note)
        layout.addWidget(card)
        self.count = QLabel("No upcoming reminders", self)
        self.count.setObjectName("sectionTitle")
        self.count.hide()
        self.bare = QWidget()
        bare = QVBoxLayout(self.bare)
        bare.setContentsMargins(0, 0, 0, 0)
        bare.setSpacing(10)
        self.empty = QLabel()
        self.empty.setObjectName("muted")
        self.empty.setWordWrap(True)  # outside the scroll area its full line would widen the window
        bare.addWidget(self.empty)
        self.empty_add = QPushButton("Add a reminder")
        self.empty_add.setObjectName("primary")
        self.empty_add.setAutoDefault(False)
        self.empty_add.clicked.connect(self.add_first)
        bare.addWidget(self.empty_add, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.bare)
        self.feed = LazyFeed()
        self.feed.build = self.build_rows
        layout.addWidget(self.feed, 1)
        self.refresh([])

    def show_form(self):
        self.form.setVisible(self.form.isHidden())
        if self.form.isVisible():
            self.command.setFocus()

    def filter(self, completed):
        self.completed = completed
        for index, button in enumerate(self.filters):
            button.setChecked(index == completed)
        self.feed.rebuild()
        self.bare.setVisible(not any((record["status"] == "done") == completed for record in self.records))
        self.empty_add.setVisible(not completed)
        self.empty.setText("No completed reminders." if completed else
                           'No upcoming reminders. Try "remind me in an hour to take out the garbage".')

    def add_first(self):
        self.form.show()
        self.command.setFocus()

    def submit(self):
        self.command_submitted.emit(self.command.text())

    def set_capture_state(self, recording, busy):
        if recording:
            self.form.show()
        self.speak_button.setText("Stop and set reminder" if recording else "Speak a reminder")
        self.speak_button.setEnabled(recording or not busy)
        self.command.setEnabled(not busy)
        self.add_button.setEnabled(not busy)

    def refresh(self, records):
        self.records = records
        pending = sum(record["status"] == "pending" for record in records)
        self.count.setText(f"{pending} upcoming reminder{'s' if pending != 1 else ''}")
        self.filter(self.completed)
        self.records_changed.emit(records)

    def build_rows(self):
        records = self.records
        pending = sorted((r for r in records if r["status"] == "pending"), key=lambda r: r["due_at"])
        fired = sorted((r for r in records if r["status"] == "fired"), key=lambda r: r["due_at"], reverse=True)
        done = sorted((r for r in records if r["status"] == "done"), key=lambda r: r["due_at"], reverse=True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        for title, group in (("Upcoming", pending), ("Recent reminders", fired), ("Done", done)):
            if not group or (title == "Done") != self.completed:
                continue
            section = QLabel(title)
            section.setObjectName("muted")
            layout.addWidget(section)
            for record in group:
                row = QFrame()
                row.setObjectName("settingsCard")
                cells = QHBoxLayout(row)
                cells.setContentsMargins(18, 14, 14, 14)
                done = record["status"] == "done"
                check = QCheckBox()
                check.setAccessibleName("Complete " + record["text"])
                check.setChecked(done)
                check.setEnabled(not done)
                check.clicked.connect(lambda _=False, identity=record["id"]: self.done_requested.emit(identity))
                cells.addWidget(check)
                text = QVBoxLayout()
                task = QLabel(record["text"])
                task.setObjectName("rowTitle")
                task.setTextFormat(Qt.TextFormat.PlainText)
                task.setWordWrap(True)
                task.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                if record["status"] == "done":
                    font = task.font()
                    font.setStrikeOut(True)
                    task.setFont(font)
                text.addWidget(task)
                prefix = {"pending": "Scheduled for ", "fired": "Due ", "done": "Done · scheduled for "}
                when = QLabel(prefix[record["status"]] + due_label(record["due_at"]))
                when.setObjectName("muted")
                when.setWordWrap(True)
                text.addWidget(when)
                cells.addLayout(text, 1)
                if record["status"] != "done":
                    actions = icon_button("more", "Reminder actions")
                    actions.setAccessibleName(f"Actions for reminder: {record['text']}")
                    actions.setAutoDefault(False)
                    menu = QMenu(actions)
                    for label, preset in (("Snooze 10 minutes", "10min"), ("Tomorrow 9AM", "tomorrow")):
                        action = menu.addAction(label)
                        action.triggered.connect(lambda _checked=False, identity=record["id"], preset=preset:
                                                 self.snooze_requested.emit(identity, preset))
                    menu.addSeparator()
                    action = menu.addAction("Mark done")
                    action.triggered.connect(lambda _checked=False, identity=record["id"]: self.done_requested.emit(identity))
                    actions.setMenu(menu)
                    cells.addWidget(actions)
                remove = QPushButton("Cancel" if record["status"] == "pending" else "Dismiss")
                remove.setAccessibleName(f"{remove.text()} reminder: {record['text']}")
                remove.setAutoDefault(False)
                remove.clicked.connect(lambda _checked=False, identity=record["id"]: self.remove_requested.emit(identity))
                cells.addWidget(remove)
                layout.addWidget(row)
        layout.addStretch()
        return content


class ReminderAlert(QDialog):
    open_requested = Signal()
    """A nonblocking alert when the desktop has no notification backend."""
    def __init__(self, title, message):
        super().__init__()
        self.setWindowTitle(title)
        self.setWindowIcon(icon("reminders"))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setStyleSheet(stylesheet())
        self.setMinimumWidth(360)
        self.setMaximumWidth(560)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 24, 24, 24)
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        box.addWidget(heading)
        text = QLabel(message)
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(text)
        dismiss = QPushButton("Dismiss")
        dismiss.clicked.connect(self.accept)
        box.addWidget(dismiss)
        open_reminders = QPushButton("Open reminders")
        open_reminders.clicked.connect(self.open_requested.emit)
        open_reminders.clicked.connect(self.accept)
        box.addWidget(open_reminders)
