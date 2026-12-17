"""Shared PortAudio lifetime coordination and memory-only sample conversion."""
from contextlib import contextmanager
import threading

import numpy as np
import sounddevice as sd


inventory_lock = threading.RLock()
_live_streams = 0
_failed_closes = []
_backend_ready = True  # sounddevice initializes PortAudio when imported.


def ensure_initialized():
    """Retry initialization after a failed refresh, without another terminate."""
    global _backend_ready
    with inventory_lock:
        if not _backend_ready:
            sd._initialize()
            _backend_ready = True


def _is_closed(stream):
    try:
        return stream.closed is True
    except Exception:
        return False


def _check_failed_closes():
    global _live_streams
    for stream in _failed_closes[:]:
        if _is_closed(stream):
            _failed_closes.remove(stream)
            _live_streams -= 1
    if _failed_closes:
        raise RuntimeError("An audio stream could not be closed. Restart Neyra before using audio devices.")


@contextmanager
def stream_scope(factory, **kwargs):
    """Lease PortAudio through close; uncertain close failures block refresh."""
    global _live_streams
    with inventory_lock:
        _check_failed_closes()
        ensure_initialized()
        _live_streams += 1
        try:
            stream = factory(**kwargs)
        except BaseException:
            _live_streams -= 1
            raise
    try:
        yield stream
    finally:
        try:
            stream.close()
        except BaseException:
            with inventory_lock:
                if _is_closed(stream):
                    _live_streams -= 1
                else:
                    # Native close may have left a live handle. Retain its lease.
                    _failed_closes.append(stream)
            raise
        else:
            with inventory_lock:
                _live_streams -= 1


def refresh_devices():
    """Refresh only without live handles; retry a previously failed initialize."""
    global _backend_ready, _live_streams
    if not inventory_lock.acquire(blocking=False):
        return False
    try:
        _check_failed_closes()
        if _live_streams:
            return False
        if _backend_ready:
            sd._terminate()
            _backend_ready = False
        ensure_initialized()
        return True
    finally:
        inventory_lock.release()


class StreamingResampler:
    """Causal FIR filtering and interpolation with bounded cross-block state.

    Output cadence is floor(input_count * target_rate / source_rate). A one
    input-sample interpolation delay avoids depending on the next audio block.
    """

    def __init__(self, source_rate, target_rate):
        self.source_rate = float(source_rate)
        self.target_rate = float(target_rate)
        if (not np.isfinite(self.source_rate) or not np.isfinite(self.target_rate)
                or self.source_rate <= 0 or self.target_rate <= 0):
            raise ValueError("Sample rates must be finite and positive")
        self._ratio = self.target_rate / self.source_rate
        self._input_count = 0
        self._output_count = 0
        self._previous = np.zeros(2, dtype=np.float64)
        self._kernel = np.ones(1)
        if self._ratio < 1:
            # Leave a transition band below the destination Nyquist frequency.
            cutoff = 0.45 * self._ratio
            taps = int(np.ceil(64 / self._ratio)) | 1
            positions = np.arange(taps) - (taps - 1) / 2
            self._kernel = 2 * cutoff * np.sinc(2 * cutoff * positions) * np.hamming(taps)
            self._kernel /= self._kernel.sum()
        self._tail = np.zeros(len(self._kernel) - 1, dtype=np.float64)

    def process(self, samples):
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if not len(samples):
            return samples.copy()
        if self.source_rate == self.target_rate:
            return samples.copy()
        joined = np.concatenate((self._tail, samples))
        filtered = np.convolve(joined, self._kernel, mode="valid")
        if len(self._tail):
            self._tail = joined[-len(self._tail):].copy()
        total = self._input_count + len(samples)
        output_count = int(np.floor(total * self._ratio + 1e-9))
        positions = (np.arange(self._output_count, output_count) + 1) / self._ratio - 2
        values = np.concatenate((self._previous, filtered))
        indices = np.arange(self._input_count - 2, total)
        output = np.interp(positions, indices, values).astype(np.float32)
        self._previous = values[-2:].copy()
        self._input_count = total
        self._output_count = output_count
        return output


def resample_audio(samples, source_rate, target_rate):
    """Convert mono float samples with the same causal filter used by capture."""
    return StreamingResampler(source_rate, target_rate).process(samples)
