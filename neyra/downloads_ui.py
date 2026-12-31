"""The Voice settings download manager. File operations run outside Qt's GUI thread."""

from pathlib import Path
import threading
from PySide6.QtCore import QStandardPaths, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QDialogButtonBox,
    QWidget,
)
from .model_downloads import inventory, remove_pack
from .speech import VOICE_FILES_LOCK


def size_text(size):
    return f"{size / 1_000_000:.1f} MB" if size >= 100000 else f"{size / 1000:.1f} KB"


class DownloadsDialog(QDialog):
    refreshed = Signal(object, str, object)

    def __init__(self, owner):
        super().__init__(owner.history)
        self.owner = owner
        self.root = Path(
            QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.CacheLocation
            )
        )
        self.setWindowTitle("Downloaded models")
        self.setMinimumWidth(530)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        self.summary = QLabel()
        self.summary.setStyleSheet("font-size: 18px; font-weight: 600")
        layout.addWidget(self.summary)
        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)
        note = QLabel(
            "Only Neyra’s local speech downloads are listed. Bundled models and shared Hugging Face caches are kept. Using a deleted model downloads it again."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        self.refresh = self.buttons.addButton(
            "Refresh", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.refresh.clicked.connect(lambda: self.scan())
        layout.addWidget(self.buttons)
        self.refreshed.connect(self.render)
        self.busy = False

    def reject(self):
        if not self.busy:
            super().reject()

    def scan(self, target=None):
        if self.busy:
            return
        self.busy = True
        self.setEnabled(False)
        self.status.setText("Deleting…" if target else "Checking downloads…")
        engine = self.owner.engine
        speech = self.owner.assistant_features.speech
        root = self.root

        def work():
            message = ""
            deleted = None
            try:
                if target:
                    pack, snapshot = target

                    def delete():
                        remove_pack(root, pack, snapshot)

                    if pack.voice:
                        if not VOICE_FILES_LOCK.acquire(blocking=False):
                            raise RuntimeError("Wait for the voice to finish loading.")
                        try:
                            if speech:
                                speech.release_download(pack.voice)
                            delete()
                        finally:
                            VOICE_FILES_LOCK.release()
                    else:
                        engine.remove_download(pack.modes, delete)
                    deleted = pack
                    message = f"Deleted {pack.label}."
            except (OSError, RuntimeError) as exc:
                message = str(exc)
            errors = []
            items = inventory(root, errors.append)
            if errors:
                message = f"{message} Some downloads could not be checked. {errors[0]}".strip()
            self.refreshed.emit(items, message, deleted)

        threading.Thread(target=work, name="model-downloads", daemon=True).start()

    def render(self, items, message, deleted):
        self.busy = False
        self.setEnabled(True)
        if deleted:
            for mode in deleted.modes:
                self.owner.history.set_model_status(
                    mode, "idle", "Model removed. Select it to download again."
                )
        while self.rows.count():
            self.rows.takeAt(0).widget().deleteLater()
        total = 0
        for pack, files in items:
            row = DownloadRow(self, pack, files)
            self.rows.addWidget(row)
            total += sum(info[0] for info in files.values())
        self.summary.setText(
            f"Downloaded models · {size_text(total)}"
            if items
            else "No available downloads"
            if message and not deleted
            else "No downloaded models"
        )
        self.status.setText(message)
        self.adjustSize()

    def confirm(self, pack, files):
        choice = self.owner.history.engine_choice
        selected = choice.currentData() in pack.modes
        detail = "Neyra will switch to Whistle first. " if selected else ""
        if pack.voice:
            detail += "The voice will download again when used."
        elif any(key.startswith("tiny_") for key in pack.modes):
            detail += "Both automatic language modes use this download."
        else:
            detail += "Using this model again restores its files."
        size = size_text(sum(info[0] for info in files.values()))
        if (
            QMessageBox.question(
                self,
                "Delete downloaded model?",
                f"Delete {pack.label} ({size})?\n\n{detail}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self.owner.closing or self.owner.history.capture_busy:
            self.status.setText("Finish the current recording or transcription first.")
            return
        if selected != (choice.currentData() in pack.modes):
            self.status.setText("Speech model changed. Please try again.")
            return
        if selected:
            choice.setCurrentIndex(choice.findData("whistle"))
        self.scan((pack, files))


class DownloadRow(QWidget):
    def __init__(self, dialog, pack, files):
        super().__init__(dialog)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        label = pack.label
        if len(files) < len(pack.files):
            label += " (incomplete)"
        layout.addWidget(QLabel(label), 1)
        layout.addWidget(QLabel(size_text(sum(info[0] for info in files.values()))))
        button = QPushButton("Delete…")
        button.setAccessibleName("Delete " + pack.label)
        button.clicked.connect(lambda: dialog.confirm(pack, files))
        layout.addWidget(button)
