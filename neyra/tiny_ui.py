"""Opt-in, in-memory TinyASR transcription and word playback."""

from bisect import bisect_right
from html import escape
import re
import threading
import time
import wave

import numpy as np
from PySide6.QtCore import QBuffer, QIODevice, QTimer, QUrl, Signal, Qt
from PySide6.QtGui import QTextCursor, QTextCharFormat
from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat, QAudioSink
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QTextBrowser,
    QVBoxLayout,
    QTextEdit,
)

from .themes import current_theme
from .tinyasr import LANGUAGES, TranscriptQueue


def audio_format():
    fmt = QAudioFormat()
    fmt.setSampleRate(16000)
    fmt.setChannelCount(1)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return fmt


def preview_html(previous, text):
    """Only mark words shared by successive hypotheses as stable."""
    words = text.split()
    stable = 0
    for old, new in zip(previous.split(), words):
        if old != new:
            break
        stable += 1
    stable = min(stable, max(0, len(words) - 1))
    prefix = escape(" ".join(words[:stable]))
    tail = escape(" ".join(words[stable:]))
    return (
        prefix + (" " if prefix else "") + f'<span style="color:#8892a6">{tail}</span>'
    )


class TranscriptWindow(QDialog):
    saved = Signal(str)

    def __init__(self, owner):
        super().__init__(owner.history)
        self.owner = owner
        self.setWindowTitle("TinyASR · Live transcript")
        self.resize(860, 540)
        dark = current_theme() == "dark"
        bg, surface, ink, muted, line = (
            ("#151514", "#1e1e1c", "#ececea", "#a3a39d", "#393936")
            if dark
            else ("#f6f6f4", "#ffffff", "#1c1c1a", "#6b6b66", "#e4e3df")
        )
        self.ink = ink
        self.setStyleSheet(f"""
            QDialog {{ background:{bg}; }}
            QLabel {{ background:transparent; color:{muted}; font-size:13px; }}
            QLabel#heading {{ font-size:20px; font-weight:600; color:{ink}; }}
            QPushButton, QComboBox {{ background:{surface}; color:{ink}; border:1px solid {line};
              border-radius:8px; padding:7px 12px; font-size:15px; }}
            QPushButton:hover, QComboBox:hover {{ border-color:#2f6fde; }}
            QPushButton#primaryButton {{ background:#2f6fde; color:white; border:none; }}
            QPushButton#primaryButton:pressed {{ background:#2355aa; }}
            QPushButton#primaryButton[live="true"] {{ background:#c23b2b; }}
            QPushButton:disabled,QComboBox:disabled {{color:{muted};}}
            QTextBrowser {{ background:{surface}; color:{ink}; border:1px solid {line};
              border-radius:10px; padding:14px 16px; font-size:17px; }}
        """)
        self.setAcceptDrops(True)
        self.sessions = []
        self.chunks = None
        self.decoder = None
        self.sink = None
        self.source = None
        self.previous = ""
        self.frozen = ""
        self.timer = QTimer(self, interval=60)
        self.timer.timeout.connect(self.tick)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        heading = QLabel("TinyASR on device")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        layout.addWidget(
            QLabel(
                "Speech recognition runs locally on Vulkan. Audio stays on this device."
            )
        )
        top = QHBoxLayout()
        layout.addLayout(top)
        self.record = QPushButton("●  Record")
        self.record.setObjectName("primaryButton")
        self.record.clicked.connect(self.toggle)
        self.languages = QComboBox()
        for code, name in LANGUAGES.items():
            self.languages.addItem(name, code)
        self.languages.setAccessibleName("Speech language")
        self.languages.activated.connect(self.select)
        self.file = QPushButton("Transcribe a file…")
        self.file.clicked.connect(self.choose)
        self.clear = QPushButton("Clear")
        self.clear.clicked.connect(self.reset)
        for widget in (self.record, self.languages, self.file, self.clear):
            top.addWidget(widget)
        self.status = QLabel("Ready · Audio stays on this device")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.saved.connect(self.status.setText)
        owner.engine.model_status.connect(self.model_status)
        self.out = QTextBrowser()
        self.out.setOpenLinks(False)
        self.out.anchorClicked.connect(self.seek_word)
        self.out.setPlaceholderText("Record, or drop an audio or video file here.")
        self.out.setAcceptDrops(False)
        layout.addWidget(self.out, 1)
        bottom = QHBoxLayout()
        self.play = QPushButton("Play")
        self.play.clicked.connect(self.toggle_play)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("Playback position")
        self.slider.sliderReleased.connect(
            lambda: self.play_at(self.source, self.slider.value())
        )
        self.save = QPushButton("Save WAV…")
        self.save.clicked.connect(self.export)
        for widget in (self.play, self.slider, self.save):
            bottom.addWidget(widget)
        layout.addLayout(bottom)
        self.controls(False)

    def model_status(self, model, state, detail, percent):
        if (
            self.chunks is not None
            and model == self.languages.currentData()
            and state in ("loading", "downloading")
        ):
            self.status.setText(detail)

    def select(self, index):
        choice = self.owner.history.engine_choice
        choice.setCurrentIndex(choice.findData(self.languages.itemData(index)))

    def controls(self, busy):
        for widget in (self.languages, self.file, self.clear):
            widget.setEnabled(not busy)
        for widget in (self.play, self.slider, self.save):
            widget.setVisible(not busy and bool(self.sessions))
        self.record.setProperty("live", busy)
        self.record.style().unpolish(self.record)
        self.record.style().polish(self.record)
        self.record.setText(
            "Cancel" if busy and self.path else "■  Stop" if busy else "●  Record"
        )
        self.record.setEnabled(True)

    def toggle(self):
        if self.chunks is not None and self.path:
            self.failure = "Transcription cancelled."
            self.release_decoder()
            self.chunks.cancelled = True
            self.chunks.put(None)
            self.record.setEnabled(False)
        elif self.chunks is not None:
            self.owner.stop()
        else:
            self.begin()

    def begin(self, path=None):
        if (
            self.chunks is not None
            or self.owner.recording
            or self.owner.processing
            or self.owner.notetaker_active
        ):
            self.status.setText("Finish the current recording first.")
            return
        self.stop_playback()
        self.select(self.languages.currentIndex())
        self.owner.start("tiny", file_path=path)

    def prepare(self, path):
        self.chunks = TranscriptQueue()
        self.chunks.file_mode = bool(path)
        self.total = 0
        self.previous = ""
        self.started = time.monotonic()
        self.failure = ""
        self.path = path
        if path:
            self.decoder = QAudioDecoder(self)
            self.decoder.setAudioFormat(audio_format())
            self.decoder.bufferReady.connect(self.read_audio)
            self.decoder.finished.connect(self.decoded)
            self.decoder.error.connect(self.decode_error)
        self.controls(True)
        self.status.setText("Opening file…" if path else "Listening…")
        self.out.verticalScrollBar().setValue(self.out.verticalScrollBar().maximum())
        return self.chunks

    def start_file(self):
        self.decoder.setSource(QUrl.fromLocalFile(self.path))
        if self.decoder:
            self.decoder.start()

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "Transcribe audio or video")
        if path:
            self.begin(path)

    def dragEnterEvent(self, event):
        if self.chunks is None and any(
            url.isLocalFile() for url in event.mimeData().urls()
        ):
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if url.isLocalFile():
                event.acceptProposedAction()
                self.begin(url.toLocalFile())
                break

    def read_audio(self):
        if not self.decoder:
            return
        self.total = max(self.total, self.decoder.duration())
        block = self.decoder.read()
        if not block.isValid():
            return
        if block.format() != audio_format():
            self.decode_error()
            return
        data = np.frombuffer(block.data(), dtype="<i2", count=block.frameCount())
        self.chunks.put(data.astype(np.float32) / 32768)

    def decode_error(self, *_):
        if self.decoder:
            self.failure = (
                self.decoder.errorString() or "Cannot decode this audio format."
            )
            self.decoded()

    def decoded(self):
        if self.decoder:
            self.release_decoder()
            self.chunks.put(None)

    def release_decoder(self):
        decoder, self.decoder = self.decoder, None
        if decoder:
            decoder.stop()
            decoder.deleteLater()

    def render(self, draft=""):
        bar = self.out.verticalScrollBar()
        position = bar.value()
        follow = bar.maximum() - position < 40
        self.out.setHtml("<style>p {line-height:155%;}</style>" + self.frozen + draft)
        bar.setValue(bar.maximum() if follow else position)

    def preview(self, text):
        if self.chunks is None:
            return
        self.render("<p>" + preview_html(self.previous, text) + "</p>")
        self.previous = text
        label = self.chunks.language or self.languages.currentText()
        verb = "Transcribing" if self.path else "Listening"
        elapsed = len(self.chunks.pcm) / 32000
        progress = (
            f" · {min(100, elapsed * 100000 / self.total):.0f}%"
            if self.total > 0
            else ""
        )
        self.status.setText(f"{verb} · {label} · {elapsed:.1f} s{progress}")

    def finish(self, text, error=""):
        self.release_decoder()
        chunks, self.chunks = self.chunks, None
        if chunks is None:
            return
        error = error or self.failure
        if not error and chunks.pcm:
            self.source = len(self.sessions)
            self.sessions.append((chunks, text))
            self.slider.setRange(0, len(chunks.pcm) // 2)
            self.slider.setValue(0)
            words = []
            for i, word in enumerate(text.split()):
                words.append(
                    f'<a style="color:{self.ink};text-decoration:none" href="word:{self.source}/{i}">{escape(word)}</a>'
                )
            self.frozen += "<p>" + " ".join(words) + "</p>"
        self.previous = ""
        self.render()
        self.controls(False)
        elapsed = max(0.001, time.monotonic() - self.started)
        speed = (
            f" · {len(chunks.pcm) / 32000 / elapsed:.1f}× real time"
            if self.path
            else ""
        )
        self.status.setText(
            error
            or (
                f"Done{speed} · Click a word to play from it."
                if text
                else "No speech detected."
            )
        )

    def stop_playback(self):
        self.timer.stop()
        if self.sink:
            self.sink.stop()
            self.sink.deleteLater()
            self.sink = None
            self.buffer.close()
            self.buffer.deleteLater()
        self.out.setExtraSelections([])
        self.play.setText("Play")

    def seek_word(self, url):
        if self.chunks is not None or url.scheme() != "word":
            return
        source, index = map(int, url.path().split("/"))
        starts = self.sessions[source][0].starts
        self.play_at(source, starts[index] if index < len(starts) else 0)

    def toggle_play(self):
        if self.sink:
            self.stop_playback()
        else:
            self.play_at(
                self.source,
                self.slider.value()
                if self.slider.value() < self.slider.maximum()
                else 0,
            )

    def play_at(self, source, sample):
        if self.chunks is not None or source is None:
            return
        self.stop_playback()
        self.source = source
        chunks, text = self.sessions[source]
        self.slider.setRange(0, len(chunks.pcm) // 2)
        self.buffer = QBuffer(self)
        self.buffer.setData(bytes(chunks.pcm))
        self.buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self.buffer.seek(sample * 2)
        self.start_sample = sample
        self.sink = QAudioSink(audio_format(), self)
        self.sink.start(self.buffer)
        self.play.setText("Pause")
        self.timer.start()

    def tick(self):
        sample = self.start_sample + int(self.sink.processedUSecs() * 0.016)
        if not self.slider.isSliderDown():
            self.slider.setValue(sample)
        chunks, text = self.sessions[self.source]
        index = bisect_right(chunks.starts, sample) - 1
        if index >= 0:
            block = self.out.document().findBlockByNumber(self.source)
            match = next(
                (
                    m
                    for i, m in enumerate(re.finditer(r"\S+", block.text()))
                    if i == index
                ),
                None,
            )
            if match:
                sel = QTextEdit.ExtraSelection()
                sel.cursor = QTextCursor(block)
                sel.cursor.setPosition(block.position() + match.start())
                sel.cursor.setPosition(
                    block.position() + match.end(), QTextCursor.MoveMode.KeepAnchor
                )
                sel.format = QTextCharFormat()
                sel.format.setBackground(self.palette().highlight())
                sel.format.setForeground(self.palette().highlightedText())
                self.out.setExtraSelections([sel])
        if self.sink.state().name in ("IdleState", "StoppedState"):
            if self.sink.error().name != "NoError":
                self.status.setText("Audio playback unavailable.")
            self.slider.setValue(self.slider.maximum())
            self.stop_playback()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Save audio", "recording.wav", "WAV (*.wav)"
        )
        if not path:
            return
        pcm = self.sessions[self.source][0].pcm

        def write():
            try:
                with wave.open(path, "wb") as file:
                    file.setparams((1, 2, 16000, 0, "NONE", ""))
                    file.writeframes(pcm)
                self.saved.emit("Audio saved.")
            except OSError as exc:
                self.saved.emit(str(exc))

        threading.Thread(target=write, name="tiny-wav-export").start()

    def reset(self):
        self.stop_playback()
        self.sessions.clear()
        self.source = None
        self.frozen = ""
        self.render()
        self.controls(False)
        self.status.setText("Ready")

    def reject(self):
        if self.chunks is not None:
            if self.path:
                self.toggle()
            elif self.owner.recording:
                self.owner.stop()
            return
        self.reset()
        super().reject()
