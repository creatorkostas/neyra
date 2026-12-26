"""First-run setup. Borrows the live microphone and speech model cards from Settings."""
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .shortcuts import shortcut_label


def is_first_run():
    """True only when nothing has ever been saved, so existing users are never interrupted."""
    return not QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope, "Neyra", "Neyra").allKeys()


def _label(text, name="muted"):
    label = QLabel(text)
    label.setObjectName(name)
    label.setWordWrap(True)
    return label


class SetupDialog(QDialog):
    def __init__(self, dashboard):
        super().__init__(dashboard)
        self.dashboard = dashboard
        dashboard.settings.setValue("setup_shown", True)
        self.setWindowTitle("Set up Neyra")
        self.setStyleSheet(dashboard.styleSheet())
        self.resize(600, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)
        layout.addWidget(_label("Set up Neyra", "heading"))
        layout.addWidget(_label("Pick a microphone and speech model, then try your shortcut. "
                                "You can change these later in Settings."))
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(12)
        home = dashboard.voice_view.widget().layout()
        self.borrowed = []
        for card in (dashboard.microphone_card, dashboard.speech_model_card):
            self.borrowed.append((home.indexOf(card), card))
        for _, card in self.borrowed:
            body.addWidget(card)
            card.show()
        trial = QFrame()
        trial.setObjectName("settingsCard")
        box = QVBoxLayout(trial)
        box.setContentsMargins(22, 18, 22, 18)
        box.addWidget(_label("Try the shortcut", "sectionTitle"))
        toggles = dashboard.settings.value("dictation_mode", "hold") == "toggle"
        keys = shortcut_label(dashboard.shortcuts, "dictation")
        box.addWidget(_label(f"{'Press' if toggles else 'Hold'} {keys}, say a few words, then "
                             f"{'press it again' if toggles else 'release'}. No response? "
                             "Use Start dictation on Home instead."))
        self.heard = _label("What Neyra hears appears here.", "settingStatus")
        box.addWidget(self.heard)
        body.addWidget(trial)
        body.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        footer = QHBoxLayout()
        skip = QPushButton("Skip setup")
        skip.setAutoDefault(False)
        skip.clicked.connect(self.reject)
        footer.addWidget(skip)
        footer.addStretch()
        done = QPushButton("Done")
        done.setObjectName("primary")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        footer.addWidget(done)
        layout.addLayout(footer)
        dashboard.transcript_ready.connect(self.show_heard)
        self.finished.connect(self.restore)

    def show_heard(self, text):
        self.heard.setText(f"Heard: {text[:300]}" if text else "No speech detected. Check the microphone and try again.")

    def restore(self, *_):
        self.dashboard.transcript_ready.disconnect(self.show_heard)
        home = self.dashboard.voice_view.widget().layout()
        for index, card in self.borrowed:
            home.insertWidget(index, card)
        self.dashboard.show_settings_group(self.dashboard.settings_group)
        self.dashboard.setup_closed.emit()
        self.deleteLater()
