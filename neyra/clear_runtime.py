"""Python/ONNX Clear WAV enhancement, matching the portable Swift defaults.

DSP and mastering adapted from Desert Ant Labs desert-ant-core revision
9ac125cc4b10696a7ae1d18723fb585b8c025ee1 (Clear, AudioDSP, AudioIO).
Copyright © 2026 Desert Ant Labs B.V.
SPDX-License-Identifier: LicenseRef-DAL-Source-Available-1.0
Terms: https://license.desertant.com/1.0
Attribution: Clear by Desert Ant Labs, https://desertant.com

The model derives from DeepFilterNet3. Its preserved MIT notice follows:

MIT License
Copyright (c) 2022 Hendrik Schröter

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

This implements the portable SDK's linear resampling and whole-file DSP.
Apple's AVAudioConverter/streaming path can produce different resampling
results. Memory scales with duration. Calls belong in the inference worker.
"""

from collections import deque
from pathlib import Path
import math
import os
import struct
import tempfile
import wave

import numpy as np


SDK_REVISION = "9ac125cc4b10696a7ae1d18723fb585b8c025ee1"
MODEL_REPO = "desert-ant-labs/clear"
MODEL_TAG = "v0.3.0"
# The SDK's tag resolved to this immutable Hub commit.
MODEL_REVISION = "a1850043fc4ae6c7e644b572ab916f9a678b9d14"
MODEL_FILE = "clear-studio.onnx"
SAMPLE_RATE = 48_000
FFT_SIZE = 960
HOP_SIZE = 480
CHUNK_FRAMES = 200
ERB_WIDTHS = (2,) * 13 + (5, 5, 7, 7, 8, 10, 12, 13, 15, 18,
                             20, 24, 28, 31, 37, 42, 50, 56, 67)


def _read_wav(path):
    """Read integer/float RIFF WAV, including WAVE_FORMAT_EXTENSIBLE."""
    with open(path, "rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if not 0 < size <= 1_073_741_824:
            raise ValueError("WAV must be nonempty and no larger than 1 GiB.")
        header = stream.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError("Clear requires a RIFF WAV file.")
        fmt = None
        data_range = None
        while stream.tell() + 8 <= size:
            tag, length = struct.unpack("<4sI", stream.read(8))
            body = stream.tell()
            if body + length > size:
                raise ValueError("Truncated WAV chunk.")
            if tag == b"fmt ":
                if length < 16:
                    raise ValueError("Truncated WAV format.")
                raw = stream.read(min(length, 40))
                encoding, channels, rate, _, alignment, bits = struct.unpack_from("<HHIIHH", raw)
                if encoding == 0xFFFE:
                    if len(raw) < 40 or raw[26:40] != bytes.fromhex("000000001000800000aa00389b71"):
                        raise ValueError("Unsupported extensible WAV format.")
                    encoding = struct.unpack_from("<H", raw, 24)[0]
                fmt = encoding, channels, rate, alignment, bits
            elif tag == b"data":
                data_range = body, length
            stream.seek(body + length + (length & 1))
        if fmt is None or data_range is None:
            raise ValueError("WAV is missing its format or audio chunk.")
        encoding, channels, rate, alignment, bits = fmt
        if channels < 1 or rate < 1 or bits not in (8, 16, 24, 32, 64):
            raise ValueError("Unsupported WAV sample format.")
        if alignment != channels * (bits // 8) or not data_range[1] or data_range[1] % alignment:
            raise ValueError("WAV audio must contain complete, nonempty frames.")
        stream.seek(data_range[0])
        raw = stream.read(data_range[1])
    if encoding == 3 and bits in (32, 64):
        samples = np.frombuffer(raw, dtype=f"<f{bits // 8}").astype(np.float32)
    elif encoding == 1 and bits == 8:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128) / 128
    elif encoding == 1 and bits == 24:
        octets = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        integers = octets[:, 0] | (octets[:, 1] << 8) | (octets[:, 2] << 16)
        integers = (integers ^ 0x800000) - 0x800000
        samples = integers.astype(np.float32) / 8388608
    elif encoding == 1 and bits in (16, 32):
        samples = np.frombuffer(raw, dtype=f"<i{bits // 8}").astype(np.float32) / (2 ** (bits - 1))
    else:
        raise ValueError("Clear supports PCM 8/16/24/32-bit and float 32/64-bit WAV.")
    if not np.isfinite(samples).all():
        raise ValueError("WAV contains nonfinite samples.")
    # The portable decoder resamples each channel before the Clear downmix.
    channels = samples.reshape(-1, channels)
    if rate != SAMPLE_RATE and len(channels) > 1:
        count = int(math.floor(len(channels) * SAMPLE_RATE / rate + 0.5))
        positions = np.arange(count, dtype=np.float64) * (rate / SAMPLE_RATE)
        left = np.minimum(positions.astype(np.int64), len(channels) - 1)
        right = np.minimum(left + 1, len(channels) - 1)
        fraction = (positions - left).astype(np.float32)[:, None]
        channels = channels[left] * (1 - fraction) + channels[right] * fraction
    return np.sum(channels * np.float32(1 / channels.shape[1]), axis=1, dtype=np.float32)


def _features(spectrum):
    power = spectrum.real ** 2 + spectrum.imag ** 2
    offsets = np.cumsum((0,) + ERB_WIDTHS)
    erb = np.stack([power[:, offsets[i]:offsets[i + 1]].mean(axis=1)
                    for i in range(32)], axis=1)
    erb = (np.float32(10) * np.log10(erb + np.float32(1e-10))).astype(np.float32)
    state = np.float32(-60) + np.arange(32, dtype=np.float32) * np.float32(-30 / 31)
    unit = np.float32(0.001) + np.arange(96, dtype=np.float32) * np.float32(-0.0009 / 95)
    alpha = np.float32(0.99)
    one_minus = np.float32(1) - alpha
    normalized = np.empty((len(spectrum), 96, 2), dtype=np.float32)
    for frame in range(len(spectrum)):
        state = erb[frame] * one_minus + state * alpha
        erb[frame] = (erb[frame] - state) / np.float32(40)
        low = spectrum[frame, :96]
        magnitude = np.sqrt(low.real ** 2 + low.imag ** 2)
        unit = magnitude * one_minus + unit * alpha
        inverse = np.float32(1) / np.sqrt(unit)
        normalized[frame, :, 0] = low.real * inverse
        normalized[frame, :, 1] = low.imag * inverse
    return erb, normalized


def _denoise(samples, session, progress):
    half = FFT_SIZE // 2
    positions = np.arange(FFT_SIZE, dtype=np.float64)
    window = np.sin(0.5 * np.pi * np.sin(0.5 * np.pi * (positions + 0.5) / half) ** 2).astype(np.float32)
    tail_length = max(FFT_SIZE, ((len(samples) + HOP_SIZE - 1) // HOP_SIZE) * HOP_SIZE + FFT_SIZE)
    padded = np.zeros(half + tail_length, dtype=np.float32)
    padded[half:half + len(samples)] = samples
    frames = (len(padded) - FFT_SIZE) // HOP_SIZE + 1
    spectrum = np.empty((frames, half + 1), dtype=np.complex64)
    # Small FFT batches avoid allocating all windowed time-domain frames.
    for start in range(0, frames, CHUNK_FRAMES):
        end = min(start + CHUNK_FRAMES, frames)
        segment = padded[start * HOP_SIZE:(end - 1) * HOP_SIZE + FFT_SIZE]
        windows = np.lib.stride_tricks.sliding_window_view(segment, FFT_SIZE)[::HOP_SIZE]
        spectrum[start:end] = np.fft.rfft(windows * window, axis=1) * np.float32(1 / FFT_SIZE)
    del padded
    erb, normalized = _features(spectrum)
    if progress:
        progress("Cleaning audio with Clear.")
    enhanced = np.empty_like(spectrum)
    for start in range(0, frames, CHUNK_FRAMES):
        valid = min(CHUNK_FRAMES, frames - start)
        feature_frames = max(0, min(CHUNK_FRAMES, frames - start - 2))
        spec = np.zeros((1, 1, CHUNK_FRAMES, 481, 2), dtype=np.float32)
        feat_erb = np.zeros((1, 1, CHUNK_FRAMES, 32), dtype=np.float32)
        feat_spec = np.zeros((1, 1, CHUNK_FRAMES, 96, 2), dtype=np.float32)
        spec[0, 0, :valid, :, 0] = spectrum[start:start + valid].real
        spec[0, 0, :valid, :, 1] = spectrum[start:start + valid].imag
        feat_erb[0, 0, :feature_frames] = erb[start + 2:start + 2 + feature_frames]
        feat_spec[0, 0, :feature_frames] = normalized[start + 2:start + 2 + feature_frames]
        result = session.run(["spec_enhanced"], {"spec": spec, "feat_erb": feat_erb, "feat_spec": feat_spec})[0]
        if result.shape != spec.shape or not np.isfinite(result).all():
            raise RuntimeError("Clear returned an invalid enhanced spectrum.")
        result = result[0, 0, :valid]
        enhanced[start:start + valid] = result[..., 0] + 1j * result[..., 1]
    output = np.zeros((frames - 1) * HOP_SIZE + FFT_SIZE, dtype=np.float32)
    for start in range(0, frames, CHUNK_FRAMES):
        end = min(start + CHUNK_FRAMES, frames)
        reconstructed = (np.fft.irfft(enhanced[start:end], n=FFT_SIZE, axis=1) * FFT_SIZE).astype(np.float32)
        reconstructed *= window
        for index, frame in enumerate(reconstructed, start):
            offset = index * HOP_SIZE
            output[offset:offset + FFT_SIZE] += frame
    return output[half:half + len(samples)].copy()


def _biquad(samples, b, a):
    # Float32 direct form matches AudioDSP's portable implementation.
    b0, b1, b2 = map(np.float32, b)
    a0, a1 = map(np.float32, a)
    x1 = x2 = y1 = y2 = np.float32(0)
    result = np.empty_like(samples)
    for index, x in enumerate(samples):
        y = b0 * x + b1 * x1 + b2 * x2 - a0 * y1 - a1 * y2
        result[index] = y
        x2, x1, y2, y1 = x1, x, y1, y
    return result


def _master(samples):
    weighted = _biquad(samples, (1.53512485958697, -2.69169618940638, 1.19839281085285),
                       (-1.69065929318241, 0.73248077421585))
    weighted = _biquad(weighted, (1, -2, 1), (-1.99004745483398, 0.99007225036621))
    block, step = 19200, 4800
    energy = np.array([np.mean(weighted[i:i + block].astype(np.float64) ** 2)
                       for i in range(0, len(weighted) - block + 1, step)])
    if not len(energy):
        return samples
    loudness = -0.691 + 10 * np.log10(energy + 1e-12)
    absolute = energy[loudness > -70]
    if not len(absolute):
        return samples
    first_pass = -0.691 + 10 * math.log10(float(absolute.mean()) + 1e-12)
    relative = energy[loudness > first_pass - 10]
    measured = (-0.691 + 10 * math.log10(float(relative.mean()) + 1e-12)
                if len(relative) else first_pass)
    samples *= np.float32(10 ** (min(-19 - measured, 9) / 20))
    ceiling = np.float32(10 ** (-1.5 / 20))
    release = np.float32(math.exp(-1 / (SAMPLE_RATE * 0.050)))
    magnitude = np.abs(samples)
    pending = deque()
    envelope = np.float32(1)

    def push(index):
        while pending and magnitude[pending[-1]] <= magnitude[index]:
            pending.pop()
        pending.append(index)

    for index in range(min(240, len(samples))):
        push(index)
    for index in range(len(samples)):
        if index + 240 < len(samples):
            push(index + 240)
        while pending and pending[0] < index:
            pending.popleft()
        ahead = magnitude[pending[0]] if pending else np.float32(0)
        if ahead > ceiling:
            envelope = min(envelope, ceiling / ahead)
        samples[index] *= envelope
        envelope = np.float32(1) - (np.float32(1) - envelope) * release
    return samples


def enhance(path, output_path, progress=None):
    """Write a separate 48 kHz mono PCM16 WAV and return its path.

    ``progress``, when provided, receives human-readable status strings.
    Existing outputs are refused, including an output created during inference.
    First use downloads the pinned studio ONNX model through Hugging Face Hub.
    No Swift helper, subprocess, or remote inference is used.
    """
    source, destination = Path(path), Path(output_path)
    if source.resolve() == destination.resolve():
        raise ValueError("Clear input and output paths must be different.")
    if os.path.lexists(destination):
        raise FileExistsError("output_path already exists; refusing to overwrite it.")
    samples = _read_wav(source)
    if progress:
        progress("Loading Clear. First use downloads model weights.")
    from huggingface_hub import hf_hub_download
    import onnxruntime as ort

    model_path = hf_hub_download(MODEL_REPO, MODEL_FILE, revision=MODEL_REVISION)
    session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
    from .model_usage import model_loaded
    model_loaded("clear", MODEL_TAG)
    expected = {"spec": [1, 1, CHUNK_FRAMES, 481, 2],
                "feat_erb": [1, 1, CHUNK_FRAMES, 32],
                "feat_spec": [1, 1, CHUNK_FRAMES, 96, 2]}
    inputs = session.get_inputs()
    if {item.name for item in inputs} != set(expected) or any(
            item.type != "tensor(float)" or len(item.shape) != len(expected[item.name])
            or any(isinstance(actual, int) and actual != wanted
                   for actual, wanted in zip(item.shape, expected[item.name]))
            for item in inputs):
        raise RuntimeError("Clear model inputs do not match the pinned DSP contract.")
    cleaned = _master(_denoise(samples, session, progress))
    if not np.isfinite(cleaned).all():
        raise RuntimeError("Clear produced nonfinite audio.")
    # Swift WAV.encode uses round-to-nearest, ties away from zero, scaled by 32767.
    scaled = np.clip(cleaned, -1, 1) * np.float32(32767)
    pcm = np.copysign(np.floor(np.abs(scaled) + np.float32(0.5)), scaled).astype("<i2")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".neyra-clear-", suffix=".wav",
                                         dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            with wave.open(stream, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(SAMPLE_RATE)
                wav.writeframes(pcm.tobytes())
            stream.flush()
            os.fsync(stream.fileno())
        # A sibling hard link publishes a complete file atomically without replacing
        # an existing destination on either Windows or Unix.
        os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return str(output_path)
