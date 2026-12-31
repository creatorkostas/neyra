"""Lightweight workspace overviews. Actions delegate to existing panels."""
from datetime import datetime, timedelta
import json
import textwrap
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPixmap, QRadialGradient
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)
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
    connection = QHBoxLayout()
    connection.addStretch()
    w.connection_status = QLabel()
    w.connection_status.setObjectName("muted")
    connection.addWidget(w.connection_status)
    w.connect_button = connect = QPushButton()
    connect.setObjectName("textButton")
    connection.addWidget(connect)
    connection.addStretch()
    box.addLayout(connection)
    def connected_changed(connected):
        panel.connected = connected
        w.connection_status.setText("ChatGPT connected" if connected else "ChatGPT not connected")
        connect.setText("Manage account" if connected else "Connect ChatGPT")
    def manage():
        w.open_assistant(6)
        if not panel.connected:
            panel.login.click()
    connect.clicked.connect(manage)
    panel.connection_changed.connect(connected_changed)
    connected_changed(False)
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
    box.setContentsMargins(20, 18, 20, 18)
    box.setSpacing(8)
    for text, role in (("New meeting note", "questionTitle"),
                       ("Record mic and computer audio. Get a transcript, summary and tasks.", "muted")):
        label = QLabel(text)
        label.setObjectName(role)
        box.addWidget(label, 0, Qt.AlignmentFlag.AlignCenter)
    start = QPushButton("Start recording")
    start.setIcon(icon("dictation", 22, "white"))
    start.setObjectName("startMeeting")
    def show(section):
        panel.show_section(section)
        view.open(panel.start_button if section == "options" else None)
    def record():
        show("all")
        panel.start_button.click()
    start.clicked.connect(record)
    panel.empty_start.connect(record)
    box.addWidget(start, 0, Qt.AlignmentFlag.AlignCenter)
    view.box.addWidget(hero)
    heading = QLabel("Recent meetings")
    heading.setObjectName("sectionTitle")
    view.box.addWidget(heading)
    recent = group(view.box)
    row(group(view.box), "Recording options", "settings", lambda: show("options"))
    def update():
        while recent.count():
            old = recent.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for saved in panel.records[::-1][:3]:
            stamp = datetime.fromisoformat(saved["time"]).strftime("%d %b · %H:%M")
            row(recent, textwrap.shorten(saved.get("title") or saved["text"] or "Meeting", 44, placeholder="…"),
                "calendar", lambda r=saved: panel.open_meeting(r), stamp)
        if panel.records:
            row(recent, "All meetings", "notes", lambda: show("history"), f"{len(panel.records)} saved")
        else:
            row(recent, "No meetings yet. Record your first one", "dictation", record)
    panel.refreshed.connect(update)
    update()
    view.show_section = show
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
    w.settings_search = search = QLineEdit()
    search.setPlaceholderText("Search settings")
    search.setClearButtonEnabled(True)
    box.addWidget(search)
    card = lambda field: lambda: w.open_voice(field)
    goto = lambda index: lambda: w.show_page(index)
    # (title, symbol, action, extra search words, control whose current choice is shown)
    groups = (
        ("General", (
            ("Theme", "style", card(w.theme_button), "appearance dark light", None),
            ("Startup & tray", "settings", card(w.autostart_toggle), "login autostart close window desktop", None),
            ("Shortcuts", "sidebar", goto(10), "hotkey keys keyboard toggle hold", None),
            ("Updates", "refresh", card(w.check_updates_button), "version", None),
            ("Android companion", "phone", w.companion_requested.emit, "pair", None),
            ("Help", "help", w.show_help, "setup guide", None))),
        ("Voice", (
            ("Microphone", "dictation", card(w.mic_choice), "input test mute audio", w.mic_choice),
            ("Speech model", "wave", card(w.engine_choice), "engine whistle voz cohere tinyasr greek language runtime download delete storage piper", w.engine_choice),
            ("Assistant voice", "assistant", card(w.piper_voice_choice), "piper speak read aloud speed conversation memory", w.piper_voice_choice),
            ("Hands-free assistant", "assistant", card(w.hands_free_toggle), "wake phrase listen", None),
            ("Formatting", "style", goto(5), "transcription style cleanup prompt", None),
            ("Dictionary", "dictionary", goto(3), "words corrections vocabulary", None),
            ("Snippets", "snippets", goto(4), "expand trigger", None))),
        ("AI", (
            ("Assistant provider", "settings", card(w.provider_panel), "model server llm needle", None),
            ("ChatGPT account", "assistant", card(w.account_five_hour_usage), "usage limits sign in login", None))),
        ("Data", (
            ("Data & backup", "notes", goto(11), "export restore import", None),
            ("Local history", "clock", card(w.save_history_toggle), "save clear delete privacy", None))),
    )
    sections = []
    for name, entries in groups:
        heading = QLabel(name)
        heading.setObjectName("sectionTitle")
        box.addWidget(heading)
        rows = group(box)
        rows.parentWidget().setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        heading.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        found = []
        for title, symbol, action, words, field in entries:
            value = row(rows, title, symbol, action)
            found.append((value.parentWidget(), f"{name} {title} {words}".casefold(), action))
            if field is not None:
                def update(text, label=value):
                    label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 260))
                    label.setToolTip(text)
                field.currentTextChanged.connect(update)
                update(field.currentText())
        sections.append((heading, rows.parentWidget(), found))
    nothing = QLabel("No settings match your search.")
    nothing.setObjectName("muted")
    nothing.hide()
    box.addWidget(nothing)
    matches = []
    def apply(text):
        query = text.casefold().split()
        matches.clear()
        for heading, frame, found in sections:
            visible = False
            for button, words, action in found:
                match = all(part in words for part in query)
                button.setVisible(match)
                if match:
                    visible = True
                    matches.append(action)
            heading.setVisible(visible)
            frame.setVisible(visible)
        nothing.setVisible(not matches)
    search.textChanged.connect(apply)
    search.returnPressed.connect(lambda: matches[0]() if search.text().strip() and matches else None)
    apply("")
    box.addStretch()
    return panel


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
    from PySide6.QtWidgets import QCheckBox, QListWidget, QPlainTextEdit
    from .text_tools import CHATGPT_STYLE, DEFAULT_CLEANUP_PROMPT, STYLES, load_app_styles
    from .ui import DashboardComboBox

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
    w.voice_commands_toggle = voice = Switch()
    voice.setAccessibleName("Voice editing commands")
    voice.setFixedSize(52, 32)
    voice.setChecked(w.settings.value("voice_commands", True, type=bool))
    voice.toggled.connect(lambda enabled: w.settings.setValue("voice_commands", enabled))
    for title, symbol, control in (("Transcription style", "style", w.style_choice),
                                   ("Auto formatting", "assistant", toggle),
                                   ("Voice editing commands", "assistant", voice)):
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
    note = QLabel('Say "new line", "new paragraph" or "scratch that" as a separate phrase, with a pause before and after. Dictation only.')
    note.setObjectName("muted")
    note.setWordWrap(True)
    box.addWidget(note)
    title = QLabel("Style per app")
    title.setObjectName("rowTitle")
    box.addWidget(title)
    note = QLabel(f'Apps not listed use the style above. Enter the process name, such as slack.exe. Choosing "{CHATGPT_STYLE}" for an app sends its dictations to ChatGPT.')
    note.setObjectName("muted")
    note.setWordWrap(True)
    box.addWidget(note)
    line = QHBoxLayout()
    w.app_name = name = QLineEdit()
    name.setPlaceholderText("slack.exe")
    name.setAccessibleName("App process name")
    name.setMaxLength(100)
    w.app_style = style = DashboardComboBox()
    style.addItems(STYLES)
    style.setCurrentText("Clean up speech")
    style.setAccessibleName("Style for this app")
    w.app_add = add = QPushButton("Set app style")
    line.addWidget(name, 1)
    line.addWidget(style)
    line.addWidget(add)
    box.addLayout(line)
    w.app_list = apps = QListWidget()
    apps.setAccessibleName("App styles")
    apps.setFixedHeight(110)
    box.addWidget(apps)
    w.app_remove = remove = QPushButton("Remove selected app")
    box.addWidget(remove, 0, Qt.AlignmentFlag.AlignLeft)

    def show_apps(styles):
        apps.clear()
        for app, chosen in sorted(styles.items()):
            apps.addItem(f"{app} — {chosen}")
            apps.item(apps.count() - 1).setData(Qt.ItemDataRole.UserRole, app)

    def save_apps(styles):
        w.settings.setValue("app_styles", json.dumps(styles))
        show_apps(styles)

    def add_app():
        app = name.text().strip().lower()
        if app:
            save_apps({**load_app_styles(w.settings), app: style.currentText()})
            name.clear()

    def remove_app():
        item = apps.currentItem()
        if item:
            styles = load_app_styles(w.settings)
            styles.pop(item.data(Qt.ItemDataRole.UserRole), None)
            save_apps(styles)

    add.clicked.connect(add_app)
    name.returnPressed.connect(add_app)
    remove.clicked.connect(remove_app)
    show_apps(load_app_styles(w.settings))
    title = QLabel("ChatGPT cleanup prompt")
    title.setObjectName("rowTitle")
    box.addWidget(title)
    note = QLabel(f'With the "{CHATGPT_STYLE}" style, each dictation and this prompt are sent to your signed-in ChatGPT account (GPT-6 Luna, low effort). Connect it on the Assistant page. If the request fails, local cleanup is used.')
    note.setObjectName("muted")
    note.setWordWrap(True)
    box.addWidget(note)
    w.cleanup_prompt = prompt = QPlainTextEdit(w.settings.value("cleanup_prompt", "") or DEFAULT_CLEANUP_PROMPT)
    prompt.setAccessibleName("ChatGPT cleanup prompt")
    prompt.setMinimumHeight(110)
    prompt.textChanged.connect(lambda: w.settings.setValue("cleanup_prompt", prompt.toPlainText()[:8000]))
    box.addWidget(prompt)
    restore = QPushButton("Restore default prompt")
    restore.clicked.connect(lambda: prompt.setPlainText(DEFAULT_CLEANUP_PROMPT))
    box.addWidget(restore, 0, Qt.AlignmentFlag.AlignLeft)
    box.addStretch()
    return panel
