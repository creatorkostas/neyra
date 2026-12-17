"""Lightweight workspace overviews. Actions delegate to existing panels."""
from datetime import datetime, timedelta
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPixmap, QRadialGradient
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QScrollArea, QStackedWidget, QVBoxLayout, QWidget)
from .themes import color
from .ui import icon, icon_button


def wave():
    image = QPixmap(1500, 360)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for offset, tint in ((0, "#83bcff"), (55, "#719dff"), (103, "#637bff")):
        path = QPainterPath()
        path.moveTo(0, 132 + offset)
        path.cubicTo(420, 133 + offset, 513, 400, 865, 170 + offset)
        path.cubicTo(1150, -20 + offset, 1290, 100 + offset, 1500, 80 + offset * 2)
        path.lineTo(1500, 360)
        path.lineTo(0, 360)
        path.closeSubpath()
        gradient = QRadialGradient(1080, 222 + offset, 860)
        gradient.setColorAt(0, QColor("#55" + tint[1:]))
        gradient.setColorAt(.65, QColor("#243e8eff"))
        gradient.setColorAt(1, QColor("#003e8eff"))
        p.fillPath(path, gradient)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    fade = QLinearGradient(0, 200, 0, 360)
    fade.setColorAt(0, QColor("white"))
    fade.setColorAt(1, QColor("transparent"))
    p.fillRect(image.rect(), fade)
    p.end()
    return image


def orb():
    image = QPixmap(300, 260)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(150, 130)
    for angle, tint in ((-22, "#6960ff"), (66, "#398bff"), (53, "#56caff")):
        p.rotate(angle)
        gradient = QRadialGradient(-26, -20, 148)
        gradient.setColorAt(0, QColor("#88" + tint[1:]))
        gradient.setColorAt(.8, QColor("#19" + tint[1:]))
        gradient.setColorAt(1, QColor("#50" + tint[1:]))
        p.setBrush(gradient)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(-132, -94, 264, 188))
    p.end()
    return image.scaledToWidth(150, Qt.TransformationMode.SmoothTransformation)


def page():
    panel = QScrollArea()
    panel.setWidgetResizable(True)
    content = QWidget()
    panel.setWidget(content)
    layout = QVBoxLayout(content)
    layout.setContentsMargins(2, 4, 6, 8)
    layout.setSpacing(14)
    return panel, layout


def group(box):
    card = QFrame()
    card.setObjectName("homeCard")
    rows = QVBoxLayout(card)
    rows.setContentsMargins(5, 3, 5, 3)
    rows.setSpacing(0)
    box.addWidget(card)
    return rows


def row(rows, title, symbol, action, value=""):
    button = QPushButton()
    button.setObjectName("settingRow")
    button.setProperty("divider", rows.count() > 0)
    button.setAccessibleName(title)
    button.setAutoDefault(False)
    button.clicked.connect(lambda: action())
    layout = QHBoxLayout(button)
    layout.setContentsMargins(18, 8, 18, 8)
    layout.setSpacing(18)
    mark = QLabel()
    mark.setProperty("symbol", symbol)
    mark.setPixmap(icon(symbol, 22).pixmap(22, 22))
    layout.addWidget(mark)
    label = QLabel(title)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName("rowTitle")
    layout.addWidget(label, 1)
    detail = QLabel(value)
    detail.setTextFormat(Qt.TextFormat.PlainText)
    detail.setObjectName("muted")
    layout.addWidget(detail)
    arrow = QLabel("›")
    arrow.setObjectName("sectionTitle")
    layout.addWidget(arrow)
    for child in button.findChildren(QLabel):
        child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    rows.addWidget(button)
    return detail


class Overview(QStackedWidget):
    def __init__(self, detail, scroll_detail=True):
        super().__init__()
        front, self.box = page()
        self.addWidget(front)
        self.back = QWidget()
        layout = QVBoxLayout(self.back)
        layout.setContentsMargins(0, 0, 0, 0)
        button = QPushButton("‹  Back")
        button.setObjectName("textButton")
        button.clicked.connect(lambda: self.setCurrentIndex(0))
        self.back_button = button
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        if scroll_detail and not isinstance(detail, QScrollArea):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(detail)
            detail = scroll
        layout.addWidget(detail, 1)
        self.addWidget(self.back)

    def open(self, focus=None):
        self.setCurrentIndex(1)
        if focus is not None:
            focus.setFocus()


def assistant(w):
    panel = w.assistant_panel
    view = Overview(panel, scroll_detail=False)
    box = view.box
    tools = QPushButton("Account and tools")
    tools.setObjectName("textButton")
    tools.clicked.connect(lambda: w.open_assistant(6))
    w.page_header.addWidget(tools)
    w.assistant_tools = tools
    box.addStretch()
    art = QLabel()
    art.setPixmap(orb())
    box.addWidget(art, 0, Qt.AlignmentFlag.AlignCenter)
    title = QLabel("How can I help you today?")
    title.setObjectName("questionTitle")
    box.addWidget(title, 0, Qt.AlignmentFlag.AlignCenter)
    box.addSpacing(6)
    field = QFrame()
    field.setObjectName("askBar")
    line = QHBoxLayout(field)
    line.setContentsMargins(14, 8, 10, 8)
    voice = icon_button("dictation", "Speak command")
    line.addWidget(voice)
    ask = QLineEdit()
    ask.setPlaceholderText("Ask Neyra anything…")
    ask.setAccessibleName("Assistant command")
    ask.setMaxLength(panel.command.maxLength())
    ask.setObjectName("ask")
    line.addWidget(ask, 1)
    send = icon_button("send", "Send command")
    send.setObjectName("round")
    send.setFixedSize(40, 40)
    line.addWidget(send)
    box.addWidget(field)
    def submit():
        if not panel.run_command.isEnabled():
            view.open()
        elif ask.text().strip():
            panel.command.setText(ask.text())
            ask.clear()
            view.open()
            panel.tabs.setCurrentIndex(0)
            panel.run_command.click()
    ask.returnPressed.connect(submit)
    send.setEnabled(False)
    ask.textChanged.connect(lambda text: send.setEnabled(bool(text.strip())))
    send.clicked.connect(submit)
    def speak():
        view.open()
        panel.tabs.setCurrentIndex(0)
        panel.speak.click()
    voice.clicked.connect(speak)
    chips = QHBoxLayout()
    for name, symbol, action in (("Ask my notes", "notes", w.open_note_question),
                                 ("Create a reminder", "reminders", w.new_reminder),
                                 ("Daily briefing", "calendar", lambda: w.open_assistant(4))):
        button = QPushButton(name)
        button.setProperty("neyra_icon", symbol)
        button.setObjectName("chip")
        button.clicked.connect(action)
        chips.addWidget(button)
    box.addLayout(chips)
    box.addStretch()
    return view


def meeting(w):
    panel = w.notetaker
    view = Overview(panel)
    hero = QFrame()
    hero.setObjectName("meetingHero")
    box = QVBoxLayout(hero)
    box.setContentsMargins(20, 38, 20, 38)
    box.setSpacing(15)
    mark = QLabel()
    mark.setObjectName("soundMark")
    mark.setPixmap(icon("brand", 36, "#427cff").pixmap(36, 36))
    box.addWidget(mark, 0, Qt.AlignmentFlag.AlignCenter)
    for text, role in (("New meeting note", "questionTitle"),
                       ("Record your microphone and computer audio.", "muted")):
        label = QLabel(text)
        label.setObjectName(role)
        box.addWidget(label, 0, Qt.AlignmentFlag.AlignCenter)
    start = QPushButton("Start recording")
    start.setIcon(icon("dictation", 22, "white"))
    start.setObjectName("startMeeting")
    def record():
        view.open()
        panel.start_button.click()
    start.clicked.connect(record)
    box.addWidget(start, 0, Qt.AlignmentFlag.AlignCenter)
    box.addSpacing(8)
    for title in ("Transcription", "Meeting summary", "Action items"):
        item = QWidget()
        item.setFixedWidth(190)
        line = QHBoxLayout(item)
        line.setContentsMargins(0, 0, 0, 0)
        check = QLabel()
        check.setPixmap(icon("check", 22, "#3876ff").pixmap(22, 22))
        line.addWidget(check)
        line.addWidget(QLabel(title), 1)
        box.addWidget(item, 0, Qt.AlignmentFlag.AlignCenter)
    view.box.addWidget(hero)
    rows = group(view.box)
    row(rows, "Past meetings and recording options", "calendar", view.open)
    view.box.addStretch()
    return view


class Activity(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(164)
        self.days = []

    def refresh(self, records):
        today = datetime.now().date()
        self.days = [(today - timedelta(days=i), 0) for i in reversed(range(7))]
        counts = dict(self.days)
        for record in records:
            try:
                day = datetime.fromisoformat(record["time"]).astimezone().date()
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
            if day in counts:
                counts[day] += 1
        self.days = list(counts.items())
        self.setAccessibleName("Saved notes by day. " + ", ".join(f"{d:%a} {n}" for d, n in self.days))
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        step = self.width() / 7
        peak = max([n for _, n in self.days] + [1])
        for i, (day, count) in enumerate(self.days):
            x = i * step
            h = (self.height() - 64) * count / peak
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#5989ff" if count == peak else color("#bfd4ff")))
            if count:
                p.drawRoundedRect(QRectF(x + step*.2, self.height()-36-h, step*.6, h), 8, 8)
            p.setPen(QColor(color("#454c60")))
            for y, text in ((self.height()-30, day.strftime("%a")), (self.height()-62-h, str(count))):
                p.drawText(QRectF(x, y, step, 24), Qt.AlignmentFlag.AlignCenter, text)
        p.end()


def analytics(w):
    view = Overview(w.analytics_panel)
    cards = QHBoxLayout()
    w.metrics = []
    for name, symbol in (("Saved notes", "notes"), ("Timed dictation", "clock"), ("Words dictated", "insights")):
        card = QFrame()
        card.setObjectName("homeCard")
        box = QVBoxLayout(card)
        box.setContentsMargins(24, 22, 20, 22)
        mark = QLabel()
        mark.setPixmap(icon(symbol, 28, "#477dff").pixmap(28, 28))
        box.addWidget(mark)
        value = QLabel()
        value.setObjectName("questionTitle")
        w.metrics.append(value)
        box.addWidget(value)
        box.addWidget(QLabel(name))
        cards.addWidget(card, 1)
    view.box.addLayout(cards)
    chart = group(view.box)
    label = QLabel("Saved notes   ·   Last 7 days")
    label.setObjectName("chartTitle")
    chart.addWidget(label)
    w.activity = Activity()
    chart.addWidget(w.activity)
    row(group(view.box), "Detailed statistics and ChatGPT usage", "insights", view.open)
    view.box.addStretch()
    return view


def settings(w):
    panel, box = page()
    rows = group(box)
    for index, title, symbol in ((6, "Voice", "dictation"), (10, "Shortcuts", "sidebar"),
                                 (3, "Dictionary", "dictionary"), (4, "Snippets", "snippets"),
                                 (5, "Formatting", "style"), (11, "Data & backup", "notes")):
        row(rows, title, symbol, lambda i=index: w.show_page(i))
    other = group(box)
    row(other, "Appearance, providers, desktop and updates", "settings", lambda: w.open_voice())
    row(other, "Android companion", "phone", w.companion_requested.emit)
    row(other, "Help", "help", w.show_help)
    box.addStretch()
    return panel


def voice(w, detail):
    view = Overview(detail)
    rows = group(view.box)
    for title, symbol, field in (("Microphone", "dictation", w.mic_choice),
                                 ("Speech model", "wave", w.engine_choice),
                                 ("Assistant voice", "assistant", w.piper_voice_choice)):
        value = row(rows, title, symbol, lambda f=field: w.open_voice(f))
        def update(text, label=value):
            label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 260))
            label.setToolTip(text)
        field.currentTextChanged.connect(update)
        update(field.currentText())
    row(rows, "Transcription style", "style", lambda: w.show_page(5))
    row(rows, "All voice and desktop settings", "settings", w.open_voice)
    view.box.addStretch()
    return view


def dictionary(w, detail):
    view = Overview(detail)
    rows = group(view.box)
    words = row(rows, "Custom words", "dictionary", lambda: view.open(w.dictionary_input))
    fixes = row(rows, "Corrections", "style", lambda: view.open(w.correction_heard))
    def update():
        words.setText(f"{w.dictionary_items.count()} items")
        fixes.setText(f"{w.corrections_table.rowCount()} items")
    view.currentChanged.connect(update)
    update()
    view.box.addStretch()
    return view


def shortcuts(w):
    view = Overview(w.shortcut_panel)
    rows = group(view.box)
    symbols = ("dictation", "wave", "reminders", "assistant", "copy")
    for i, field in enumerate(w.shortcut_panel.fields.values()):
        value = row(rows, field.accessibleName().removesuffix(" shortcut"), symbols[i % len(symbols)],
                    lambda f=field: view.open(f), field.text())
        value.setObjectName("keycap")
        field.textChanged.connect(value.setText)
    view.box.addStretch()
    return view


def data(w):
    view = Overview(w.data_panel)
    rows = group(view.box)
    for title, symbol, button in (("Backup", "notes", w.data_panel.backup),
                                  ("Export data", "copy", w.data_panel.export),
                                  ("Restore backup", "refresh", w.data_panel.restore)):
        row(rows, title, symbol, lambda b=button: view.open(b))
    view.box.addStretch()
    return view


def snippets(w, detail):
    view = Overview(detail)
    add = icon_button("plus", "Add snippet")
    add.setObjectName("round")
    add.setFixedSize(44, 44)
    def new():
        w.snippet_trigger.clear()
        w.snippet_text.clear()
        view.open(w.snippet_trigger)
    add.clicked.connect(new)
    w.add_snippet_button = add
    w.page_header.addWidget(add)
    rows = group(view.box)
    def select(index):
        view.open(w.snippets_table)
        w.snippets_table.selectRow(index)
        w.snippet_trigger.setText(w.snippets_table.item(index, 0).text())
        w.snippet_text.setText(w.snippets_table.item(index, 1).text())
    def update():
        while rows.count():
            old = rows.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for i, (trigger, replacement) in enumerate(w.snippets().items()):
            preview = replacement.replace("\n", " ")
            row(rows, trigger[:34], "snippets", lambda n=i: select(n),
                preview[:38] + ("…" if len(preview) > 38 else ""))
        if not rows.count():
            row(rows, "Add your first snippet", "snippets", lambda: view.open(w.snippet_trigger))
    view.refresh_rows = update
    update()
    view.box.addStretch()
    return view


def formatting(w):
    from PySide6.QtWidgets import QCheckBox

    class Switch(QCheckBox):
        def paintEvent(self, event):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(color("#176ddd")) if self.hasFocus() else Qt.PenStyle.NoPen)
            p.setBrush(QColor("#326fff" if self.isChecked() else "#808a9c"))
            p.drawRoundedRect(2, 2, 48, 28, 14, 14)
            p.setBrush(QColor("white"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(25 if self.isChecked() else 5, 5, 22, 22)
            p.end()

        def hitButton(self, pos):
            return self.rect().contains(pos)

    panel, box = page()
    rows = group(box)
    toggle = Switch()
    toggle.setAccessibleName("Auto formatting")
    toggle.setFixedSize(52, 32)
    for title, symbol, control in (("Transcription style", "style", w.style_choice),
                                   ("Auto formatting", "assistant", toggle)):
        line = QHBoxLayout()
        line.setContentsMargins(18, 14, 18, 14)
        mark = QLabel()
        mark.setProperty("symbol", symbol)
        line.addWidget(mark)
        line.addSpacing(10)
        label = QLabel(title)
        label.setObjectName("rowTitle")
        line.addWidget(label, 1)
        line.addWidget(control)
        rows.addLayout(line)
    def sync(style):
        toggle.setChecked(style != "Natural")
    sync(w.style_choice.currentText())
    w.style_choice.currentTextChanged.connect(sync)
    toggle.clicked.connect(lambda enabled: w.style_choice.setCurrentText("Clean up speech" if enabled else "Natural"))
    hint = QLabel("Turning off automatic formatting selects Natural. Turn it on for local speech cleanup.")
    hint.setObjectName("muted")
    hint.setWordWrap(True)
    box.addWidget(hint)
    box.addStretch()
    return panel
