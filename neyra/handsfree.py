"""Opt-in local wake listening and sample-timed assistant turn endpoints."""
from collections import deque
from dataclasses import dataclass, field
import math
import queue
import re
import threading

import numpy as np
from PySide6.QtCore import QObject, Signal

from .audio import Microphone, RATE
from .bundled import configure_bundled_runtime
from .whistle_runtime import WHISTLE_LOCK

FRAME = 320  # WebRTC VAD accepts 20 ms of mono PCM at 16 kHz.
DEFAULT_WAKE_PHRASE = "Hey computer"
QUEUE_BLOCKS = 64
_WORD = re.compile(r"\w+(?:['’]\w+)*", re.UNICODE)


def validate_wake_phrase(text):
    """Return a spaced phrase containing 1–4 English words and 3–64 characters."""
    if not isinstance(text, str):
        raise ValueError("Wake phrase must contain 1–4 English words.")
    phrase = " ".join(text.split())
    if not 3 <= len(phrase) <= 64 or not re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+){0,3}", phrase):
        raise ValueError("Wake phrase must contain 1–4 English words and 3–64 characters.")
    return phrase


def _prefix(text, phrase):
    words = list(_WORD.finditer(text))
    expected = phrase.casefold().split()
    if [word.group().casefold() for word in words[:len(expected)]] == expected:
        return words[len(expected) - 1].end()
    return None


def strip_wake_phrase(text, phrase):
    """Remove only an exact normalized token prefix, retaining the command text."""
    phrase = validate_wake_phrase(phrase)
    end = _prefix(text, phrase)
    return (text[end:].lstrip(" ,.!?;:-\t\r\n") if end is not None else text).strip()


def _wake_cut(result, phrase, count):
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        return None
    if _prefix(result["text"], phrase) is None:
        return None
    expected = phrase.casefold().split()
    words = result.get("words")
    if not isinstance(words, list) or len(words) < len(expected):
        return None
    previous_start = previous_end = 0.0
    for expected_word, word in zip(expected, words):
        if not isinstance(word, dict):
            return None
        token = word.get("word", word.get("text"))
        if not isinstance(token, str) or [match.group().casefold() for match in _WORD.finditer(token)] != [expected_word]:
            return None
        start, end = word.get("start"), word.get("end")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in (start, end)):
            return None
        if not 0 <= start < end <= count / RATE or start < previous_start or end < previous_end:
            return None
        previous_start, previous_end = start, end
    return min(count, math.ceil(previous_end * RATE))


@dataclass
class _Run:
    id: int
    phrase: str
    silence_samples: int
    incoming: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=QUEUE_BLOCKS))
    cancel: threading.Event = field(default_factory=threading.Event)
    eos: threading.Event = field(default_factory=threading.Event)
    accepted: threading.Event = field(default_factory=threading.Event)
    mic: object = None
    output: object = None
    transferred: bool = False
    output_ended: bool = False
    mode: str = "listening"
    error: str | None = None


class HandsFreeListener(QObject):
    activated = Signal(int)
    finished = Signal(int, str)
    failed = Signal(int, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        self._run = None
        self._thread = None
        self._generation = 0
        self._closed = False

    @property
    def run_id(self):
        return self._generation

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def listening(self):
        run = self._run
        return run is not None and not run.cancel.is_set() and run.mode == "listening"

    def start(self, device=None, phrase=DEFAULT_WAKE_PHRASE, silence_seconds=1.5):
        phrase = validate_wake_phrase(phrase)
        if (isinstance(silence_seconds, bool) or not isinstance(silence_seconds, (int, float))
                or not math.isfinite(silence_seconds) or not 0.2 <= silence_seconds <= 10):
            raise ValueError("Hands-free silence must be between 0.2 and 10 seconds.")
        with self._lock:
            if self._closed:
                raise RuntimeError("Hands-free listening is closed.")
            if self.running:
                raise RuntimeError("The previous hands-free worker is still stopping.")
            self._generation += 1
            run = _Run(self._generation, phrase, math.ceil(silence_seconds * RATE))
            self._run = run
        try:
            run.mic = Microphone(self, lambda value: None, device=device)
            run.mic.start()
            self._thread = threading.Thread(target=self._worker, args=(run,), name="hands-free-listener", daemon=True)
            self._thread.start()
        except BaseException:
            run.cancel.set()
            self._close_passive(run)
            self._drop_audio(run)
            raise
        return run.id

    def put(self, samples):
        """Microphone queue sink. Never wait for inference or a GUI handoff."""
        run = self._run
        if run is None or run.eos.is_set():
            return
        if samples is None:
            run.eos.set()
            return
        if run.cancel.is_set():
            return
        if len(samples) > RATE * 2:
            run.error = "Hands-free audio block exceeded the capture limit. Please restart listening."
            run.cancel.set()
            return
        try:
            run.incoming.put_nowait(samples)
        except queue.Full:
            run.error = "Hands-free audio queue overflowed. The incomplete command was discarded."
            run.cancel.set()

    def handoff(self, run_id, chunksQueue):
        """Transfer the existing active microphone; its sink remains this listener."""
        with self._lock:
            run = self._run
            if (run is None or run.id != run_id or self._generation != run_id
                    or run.cancel.is_set() or run.mode != "detected" or run.transferred):
                raise RuntimeError("This hands-free activation has expired.")
            run.output = chunksQueue
            run.transferred = True
            run.mode = "command"
            run.accepted.set()
            return run.mic

    def pause(self):
        with self._lock:
            run = self._run
            if run is None or run.cancel.is_set() and run.mode == "stopped":
                return
            self._generation += 1  # Invalidate already-queued Qt activations/results.
            run.cancel.set()
            if run.transferred:
                self._end_output(run)
        self._close_passive(run)
        self._drop_audio(run)

    def close(self):
        self._closed = True
        self.pause()

    def check_health(self):
        with self._lock:
            run = self._run
            mic = run.mic if run and not run.transferred and not run.cancel.is_set() else None
        return mic.check_health() if mic is not None else None

    def _close_passive(self, run):
        with self._lock:
            if run.transferred:
                return
            mic, run.mic = run.mic, None
        if mic is not None:
            try:
                mic.stop()
            except Exception:
                pass

    @staticmethod
    def _drop_audio(run):
        while True:
            try:
                run.incoming.get_nowait()
            except queue.Empty:
                return

    def _end_output(self, run):
        with self._lock:
            if run.output is not None and not run.output_ended:
                run.output_ended = True
                run.output.put(None)

    def _forward(self, run, samples):
        with self._lock:
            if not run.cancel.is_set() and not run.output_ended and len(samples):
                run.output.put(samples)

    @staticmethod
    def _frames(run):
        pending = np.empty(0, np.float32)
        while not run.cancel.is_set():
            try:
                samples = run.incoming.get(timeout=0.05)
            except queue.Empty:
                if run.eos.is_set():
                    if len(pending):
                        yield pending
                    return
                continue
            pending = np.concatenate((pending, samples))
            offset = 0
            while offset + FRAME <= len(pending) and not run.cancel.is_set():
                yield pending[offset:offset + FRAME]
                offset += FRAME
            pending = pending[offset:].copy()

    @staticmethod
    def _voiced(vad, samples):
        pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        return vad.is_speech(pcm.tobytes(), RATE)

    @staticmethod
    def _transcribe(run, audio):
        while not run.cancel.is_set():
            if not WHISTLE_LOCK.acquire(timeout=0.05):
                continue
            try:
                if run.cancel.is_set():
                    return None
                configure_bundled_runtime()
                if run.cancel.is_set():
                    return None
                import needle
                model = needle.Whistle()
                if run.cancel.is_set():
                    return None
                return model.transcribe(audio, language="en", keywords=[run.phrase], word_timestamps=True)
            finally:
                WHISTLE_LOCK.release()
        return None

    def _detect(self, run, frames, vad):
        preroll = deque(maxlen=15)
        segment = deque(maxlen=300)  # At most six seconds, never rolling text.
        voiced_count = silence = elapsed = 0
        inferred = checked = False
        for frame in frames:
            if len(frame) != FRAME:
                continue
            voiced = self._voiced(vad, frame)
            if not segment:
                if not voiced:
                    preroll.append(frame)
                    continue
                segment.extend(preroll)
                preroll.clear()
            segment.append(frame)
            voiced_count += int(voiced)
            silence = 0 if voiced else silence + 1
            elapsed += 1
            # The phrase must open the segment, so stop checking after its first three seconds.
            due = not checked and (not inferred and len(segment) >= 60 or inferred and elapsed >= 45 and voiced
                                   or silence == 20 or len(segment) >= 150)
            if due and voiced_count >= 6:
                snapshot = np.concatenate(segment)
                result = self._transcribe(run, snapshot)
                if run.cancel.is_set():
                    return None
                cut = _wake_cut(result, run.phrase, len(snapshot))
                if cut is not None:
                    return snapshot[cut:].copy()
                inferred, elapsed, checked = True, 0, len(segment) >= 150
            if silence >= 40:
                preroll.extend(list(segment)[-15:])
                segment.clear()
                voiced_count = silence = elapsed = 0
                inferred = checked = False
        return None

    def _command(self, run, frames, seed, vad):
        pending = np.empty(0, np.float32)
        total = speech = silence = 0
        endpoint = False
        for samples in self._command_blocks(seed, frames):
            if run.cancel.is_set():
                return
            if endpoint:
                continue  # Parent stops capture; only its EOS may end transcription.
            pending = np.concatenate((pending, samples))
            offset = 0
            while offset + FRAME <= len(pending):
                frame = pending[offset:offset + FRAME]
                offset += FRAME
                self._forward(run, frame)
                voiced = self._voiced(vad, frame)
                total += FRAME
                speech += FRAME if voiced else 0
                silence = 0 if voiced else silence + FRAME
                reason = ("limit" if total >= RATE * 60 else
                          "silence" if speech >= FRAME * 6 and silence >= run.silence_samples else
                          "empty" if speech < FRAME * 6 and total >= RATE * 8 else None)
                if reason:
                    endpoint = True
                    with self._lock:
                        if not run.cancel.is_set() and self._generation == run.id:
                            run.mode = "finished"
                            self.finished.emit(run.id, reason)
                    break
            pending = pending[offset:].copy() if not endpoint else np.empty(0, np.float32)
        if not endpoint:
            self._forward(run, pending)

    @staticmethod
    def _command_blocks(seed, frames):
        if len(seed):
            yield seed
        yield from frames

    def _worker(self, run):
        try:
            import webrtcvad  # its package metadata lookup would slow every app start
            vad = webrtcvad.Vad(2)
            frames = self._frames(run)
            seed = self._detect(run, frames, vad)
            if seed is not None and not run.cancel.is_set():
                with self._lock:
                    if not run.cancel.is_set() and self._generation == run.id:
                        run.mode = "detected"
                        self.activated.emit(run.id)
                while not run.cancel.is_set() and not run.accepted.wait(0.05):
                    if run.eos.is_set():
                        raise RuntimeError("The wake microphone ended before the command could start.")
                if not run.cancel.is_set():
                    self._command(run, frames, seed, webrtcvad.Vad(2))
            elif not run.cancel.is_set():
                raise RuntimeError("Hands-free microphone capture ended unexpectedly.")
        except Exception as exc:
            if not run.cancel.is_set():
                run.error = f"Hands-free listening failed: {exc}"
        finally:
            run.cancel.set()
            self._close_passive(run)
            self._drop_audio(run)
            with self._lock:
                report_error = run.error and self._generation == run.id
                if report_error:
                    self.failed.emit(run.id, run.error)
            if report_error and run.transferred:
                # Let the controller invalidate the recording before STT sees EOS.
                while self._generation == run.id and not run.eos.wait(0.05):
                    pass
            self._end_output(run)
            with self._lock:
                run.mode = "stopped"
