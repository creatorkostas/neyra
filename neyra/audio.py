"""Microphone input; callbacks copy samples and report health without GUI work."""
import threading
import time

import sounddevice as sd
import numpy as np

from .audio_runtime import ensure_initialized, inventory_lock, stream_scope, StreamingResampler

RATE = 16000
BLOCK = 4000  # Capture short utterances too; inference batches these separately.


def input_devices():
    """Return names with host APIs so duplicate Windows device names are distinct."""
    with inventory_lock:
        ensure_initialized()
        apis = sd.query_hostapis()
        return [(index, f"{device['name']} ({apis[device['hostapi']]['name']})")
                for index, device in enumerate(sd.query_devices()) if device['max_input_channels'] > 0]


class Microphone:
    def __init__(self, chunks, level, device=None):
        self.chunks = chunks
        self.level = level
        self.stream = None
        self._ended = False
        self.device = device
        self._scope = None
        self._lock = threading.RLock()
        self._failure = None
        self._last_callback = None
        self._resampler = None

    def start(self):
        if self._ended or self.stream is not None:
            raise RuntimeError("Microphone cannot be started again")

        def callback(indata, frames, time_info, status):
            with self._lock:
                if self._ended or self._failure:
                    return
                try:
                    self._last_callback = time.monotonic()
                    audio = np.array(indata[:, 0], dtype=np.float32, copy=True)
                    self.level(float(np.sqrt(np.mean(audio * audio))) if len(audio) else 0)
                    if self._resampler is not None:
                        audio = self._resampler.process(audio)
                    if self.chunks is not None and len(audio):
                        self.chunks.put(audio)
                except Exception as exc:
                    self._failure = f"Microphone callback failed: {exc}"

        def finished():
            with self._lock:
                if not self._ended:
                    self._failure = "Microphone capture ended unexpectedly"

        def open_stream(rate):
            scope = stream_scope(sd.InputStream, device=self.device, samplerate=rate,
                                 channels=1, dtype="float32", blocksize=round(BLOCK * rate / RATE),
                                 callback=callback, finished_callback=finished)
            stream = scope.__enter__()
            self._scope, self.stream = scope, stream
            self._last_callback = time.monotonic()
            try:
                stream.start()
            except BaseException:
                self.stream, self._scope = None, None
                try:
                    scope.__exit__(None, None, None)
                except Exception:
                    pass
                raise

        try:
            try:
                open_stream(RATE)
            except sd.PortAudioError as exc:
                if not any(arg == -9997 for arg in exc.args) and "invalid sample rate" not in str(exc).lower():
                    raise
                with inventory_lock:
                    native_rate = float(sd.query_devices(self.device, "input")["default_samplerate"])
                    if native_rate == RATE:
                        raise
                    self._resampler = StreamingResampler(native_rate, RATE)
                    self._failure = None
                    open_stream(native_rate)
        except BaseException:
            try:
                self.stop()
            except Exception:
                pass
            raise

    def check_health(self, now=None):
        """Return a reason for capture failure, or None while healthy/stopped."""
        with self._lock:
            if self._ended or self.stream is None:
                return None
            if self._failure:
                return self._failure
            try:
                if not self.stream.active:
                    return "Microphone is disconnected or inactive"
            except Exception as exc:
                return f"Microphone is unavailable: {exc}"
            if (time.monotonic() if now is None else now) - self._last_callback >= 3:
                return "Microphone stopped delivering audio"
            return None

    def stop(self):
        # Mark ended before native shutdown, which may wait for a callback.
        with self._lock:
            if self._ended:
                return
            self._ended = True
            stream, self.stream = self.stream, None
            scope, self._scope = self._scope, None
        failure = None
        try:
            if stream is not None:
                try:
                    stream.stop()
                except Exception as exc:
                    failure = exc
        finally:
            try:
                if scope is not None:
                    scope.__exit__(None, None, None)
                elif stream is not None:
                    stream.close()
            except Exception as exc:
                if failure is None:
                    failure = exc
            finally:
                if self.chunks is not None:
                    self.chunks.put(None)
        if failure is not None:
            raise failure
