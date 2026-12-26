"""Python/LiteRT port of Desert Ant Core Align's offline refinement cascade.

Adapted from Sources/Align and Sources/AudioDSP at upstream revision
9ac125cc4b10696a7ae1d18723fb585b8c025ee1:
https://github.com/Desert-Ant-Labs/desert-ant-core
Copyright © 2026 Desert Ant Labs B.V.
SPDX-License-Identifier: LicenseRef-DAL-Source-Available-1.0
License: https://license.desertant.com/1.0
Attribution: Align by Desert Ant Labs, https://desertant.com

The pinned model's LICENSE.md and THIRD_PARTY_NOTICES.md are retained in the
Hub cache alongside its weights. LiteRT is copyright Google LLC, Apache-2.0:
https://www.apache.org/licenses/LICENSE-2.0

Uses the portable WAV decoder, linear resampling, float32 DFT, lexical byte
context and validation-trained ALGN calibration policy. Apple's audio decoder
can resample differently. Whole-utterance features use memory proportional to
duration. Call only in the inference worker. Floating-point library differences
can affect the last bits; cross-runtime numerical parity needs verification.
"""

from functools import lru_cache
import json
import math
from pathlib import Path
import struct
import threading
import unicodedata

import numpy as np


SDK_REVISION = "9ac125cc4b10696a7ae1d18723fb585b8c025ee1"
MODEL_ID = "align"
MODEL_REPO = "desert-ant-labs/align"
MODEL_TAG = "v1.1.0"
MODEL_REVISION = "bd9b319057ac345841756e2f56a588101f5db58d"
MODEL_FILES = ("align-coarse.tflite", "align-fine.tflite", "refiner_config.json",
               "mel_filters.bin", "calibrator.bin", "LICENSE.md", "THIRD_PARTY_NOTICES.md")
_LOCK = threading.Lock()


def _read_wav(path, target_rate):
    """Portable AudioIO mixdown followed by rounded-length linear resampling."""
    path = Path(path)
    if not 0 < path.stat().st_size <= 1_073_741_824:
        raise ValueError("WAV must be nonempty and no larger than 1 GiB.")
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError("Align requires a RIFF WAV file.")
        fmt = raw = None
        while chunk := stream.read(8):
            if len(chunk) != 8:
                raise ValueError("Truncated WAV chunk.")
            tag, size = struct.unpack("<4sI", chunk)
            body = stream.tell()
            if body + size > path.stat().st_size:
                raise ValueError("Truncated WAV chunk.")
            if tag == b"fmt ":
                data = stream.read(min(size, 40))
                if len(data) < 16:
                    raise ValueError("Truncated WAV format.")
                encoding, channels, rate, _, alignment, bits = struct.unpack_from("<HHIIHH", data)
                if encoding == 0xFFFE:
                    if len(data) < 40:
                        raise ValueError("Truncated extensible WAV format.")
                    encoding = struct.unpack_from("<H", data, 24)[0]
                fmt = encoding, channels, rate, alignment, bits
            elif tag == b"data":
                raw = stream.read(size)
            stream.seek(body + size + (size & 1))
    if fmt is None or raw is None:
        raise ValueError("WAV is missing its format or audio chunk.")
    encoding, channels, rate, alignment, bits = fmt
    if (channels < 1 or rate < 1 or bits not in (8, 16, 24, 32, 64)
            or alignment != channels * (bits // 8) or len(raw) % alignment):
        raise ValueError("Unsupported WAV sample format.")
    if encoding == 3 and bits in (32, 64):
        samples = np.frombuffer(raw, dtype=f"<f{bits // 8}").astype(np.float32)
    elif encoding == 1 and bits == 8:
        samples = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128) / 128
    elif encoding == 1 and bits == 24:
        data = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        values = data[:, 0] | data[:, 1] << 8 | data[:, 2] << 16
        samples = ((values ^ 0x800000) - 0x800000).astype(np.float32) / 8388608
    elif encoding == 1 and bits in (16, 32):
        samples = np.frombuffer(raw, dtype=f"<i{bits // 8}").astype(np.float32) / np.float32(2 ** (bits - 1))
    else:
        raise ValueError("Align supports PCM 8/16/24/32-bit and float 32/64-bit WAV.")
    if not len(samples):
        raise ValueError("Invalid Align input: the audio is empty.")
    # The source adds channels before multiplying by their reciprocal.
    samples = np.cumsum(samples.reshape(-1, channels), axis=1, dtype=np.float32)[:, -1]
    samples *= np.float32(1) / np.float32(channels)
    if rate != target_rate and len(samples) > 1:
        count = math.floor(len(samples) * (target_rate / rate) + 0.5)
        if count > 2**31 - 1:
            raise ValueError("Invalid Align input: the audio is too long to resample.")
        resampled = np.empty(count, dtype=np.float32)
        # Blocks keep the float64 positions of a long recording out of memory.
        for start in range(0, count, 1 << 20):
            positions = np.arange(start, min(start + (1 << 20), count), dtype=np.float64) * (rate / target_rate)
            left = positions.astype(np.int64)
            right = np.minimum(left + 1, len(samples) - 1)
            fraction = (positions - left).astype(np.float32)
            left = np.minimum(left, len(samples) - 1)
            resampled[start:start + len(positions)] = samples[left] * (np.float32(1) - fraction) + samples[right] * fraction
        samples = resampled
    if not len(samples):
        raise ValueError("Invalid Align input: the audio is empty.")
    return samples


def _normalize(values):
    values = np.asarray(values, dtype=np.float32).copy()
    flat = values.reshape(-1)
    mean = np.cumsum(flat, dtype=np.float32)[-1] / np.float32(flat.size)
    flat -= mean
    square_sum = np.cumsum(flat * flat, dtype=np.float32)[-1]
    deviation = np.sqrt(square_sum / np.float32(flat.size))
    flat *= np.float32(1) / deviation if deviation > 1e-8 else np.float32(1e8)
    return values


def _log_mel(samples, config, filters):
    n, hop = config["n_fft"], config["hop_length"]
    bins = n // 2 + 1
    pad = n // 2
    # This is the SDK's single reflection followed by edge clamping, including
    # its short-signal behavior, rather than NumPy's repeated reflect padding.
    padded = np.concatenate((samples[np.minimum(np.arange(pad, 0, -1), len(samples) - 1)],
                             samples, samples[np.maximum(len(samples) - 2 - np.arange(pad), 0)]))
    count = 1 + (len(padded) - n) // hop
    length = config["win_length"]
    angles = np.float32(2) * np.float32(np.pi) * np.arange(length, dtype=np.float32) / np.float32(length)
    left = (n - length) // 2
    window = np.float32(0.5) - np.float32(0.5) * np.cos(angles)
    # Keep the source's float32 DFT basis. An FFT changes its rounding behavior.
    angles = (np.float32(2) * np.float32(np.pi) * np.arange(bins, dtype=np.float32)[None, :]
              * np.arange(n, dtype=np.float32)[:, None] / np.float32(n))
    # Samples outside the window are zero and add nothing.
    cosine = np.cos(angles)[left:left + length]
    sine = -np.sin(angles)[left:left + length]
    by_bin = filters.T.copy()
    output = np.empty((config["n_mels"], count), dtype=np.float32)
    for start in range(0, count, 128):
        end = min(start + 128, count)
        segment = padded[start * hop:(end - 1) * hop + n]
        frames = np.lib.stride_tricks.sliding_window_view(segment, n)[::hop, left:left + length] * window
        # Portable Matmul.gemm accumulates in sample order at float32 precision.
        # So does einsum when the summed axis is not the last one; BLAS does not.
        real = np.einsum("bt,tk->bk", frames, cosine)
        imaginary = np.einsum("bt,tk->bk", frames, sine)
        power = real * real + imaginary * imaginary
        mel = np.einsum("bk,km->bm", power, by_bin)
        output[:, start:end] = np.log(mel + np.float32(config["log_eps"])).T
    return _normalize(output)


def _crop(logmel, center, width):
    frames = logmel.shape[1]
    indices = center - width // 2 + np.arange(width)
    indices = np.where(indices < 0, -indices, indices)
    indices = np.where(indices >= frames, 2 * (frames - 1) - indices, indices)
    return _normalize(logmel[:, np.clip(indices, 0, frames - 1)])


def _lexical(preceding, following):
    before = unicodedata.normalize("NFC", preceding.strip()).encode("utf-8")[-16:]
    after = unicodedata.normalize("NFC", following.strip()).encode("utf-8")[:16]
    return [256] * (16 - len(before)) + list(before) + list(after) + [256] * (16 - len(after))


class _Calibrator:
    def __init__(self, data):
        offset = 0

        def read(fmt):
            nonlocal offset
            size = struct.calcsize(fmt)
            if offset + size > len(data):
                raise ValueError("Align calibrator: unexpected end.")
            values = struct.unpack_from(fmt, data, offset)
            offset += size
            return values

        magic, version, features, count, baseline = read("<4sIIIf")
        if magic != b"ALGN" or features != 27:
            raise ValueError("Align calibrator: invalid format.")
        if version != 1:
            raise ValueError("Align calibrator: unsupported version.")
        self.baseline = np.float32(baseline)
        self.trees = []
        for _ in range(count):
            length, = read("<I")
            tree = [read("<ffBBHHH") for _ in range(length)]
            if not tree or any(not node[3] & 1 and
                               (node[2] >= 27 or node[4] >= length or node[5] >= length)
                               for node in tree):
                raise ValueError("Align calibrator: invalid tree.")
            self.trees.append(tree)
        if offset != len(data):
            raise ValueError("Align calibrator: invalid format.")

    def correction(self, features):
        features = np.asarray(features, dtype=np.float32)
        if len(features) != 27:
            return 0.0
        result = self.baseline
        for tree in self.trees:
            index = 0
            for _ in range(len(tree)):
                value, threshold, feature, flags, left, right, _ = tree[index]
                if flags & 1:
                    result += np.float32(value)
                    break
                feature_value = features[feature]
                go_left = bool(flags & 2) if np.isnan(feature_value) else feature_value <= threshold
                index = left if go_left else right
            else:
                raise ValueError("Align calibrator: cyclic tree.")
        return float(result)


@lru_cache(maxsize=1)
def _load():
    from ai_edge_litert.interpreter import Interpreter
    from huggingface_hub import hf_hub_download
    from . import model_usage

    paths = {name: Path(hf_hub_download(MODEL_REPO, name, revision=MODEL_REVISION))
             for name in MODEL_FILES}
    config = json.loads(paths["refiner_config.json"].read_text(encoding="utf-8"))
    filters = np.frombuffer(paths["mel_filters.bin"].read_bytes(), dtype="<f4")
    if (config["n_mels"] != 40 or filters.size != config["n_mels"] * (config["n_fft"] // 2 + 1)):
        raise ValueError("Align model: invalid mel filters or configuration.")
    calibrator = _Calibrator(paths["calibrator.bin"].read_bytes())
    stages = []
    for name in MODEL_FILES[:2]:
        interpreter = Interpreter(model_path=str(paths[name]), num_threads=4)
        interpreter.allocate_tensors()
        # The exported signature preserves semantic input names even when the
        # raw TFLite tensor names have serving_default/StatefulPartitionedCall prefixes.
        signatures = interpreter.get_signature_list()
        if not signatures:
            raise ValueError("Align model: missing TFLite signature.")
        stages.append(interpreter.get_signature_runner(next(iter(signatures))))
    model_usage.model_loaded(MODEL_ID, MODEL_TAG)
    return config, filters.reshape(config["n_mels"], -1), calibrator, stages


def _prediction(logits):
    width = len(logits)
    weights = np.exp(logits - np.max(logits)).astype(np.float64)
    total = weighted = 0.0
    for frame, value in enumerate(weights.tolist()):
        total += value
        weighted += value * frame
    probabilities = (weights / total).tolist()
    position = weighted / total
    variance = entropy = edge = 0.0
    # Swift's comparisons leave both maxima at zero for nonfinite predictions.
    first = second = 0.0
    for frame, probability in enumerate(probabilities):
        distance = frame - position
        variance += probability * distance * distance
        if probability > 0:
            entropy -= probability * math.log(probability)
        if frame < 5 or frame >= width - 5:
            edge += probability
        if probability > first:
            second, first = first, probability
        elif probability > second:
            second = probability
    return (position, entropy / math.log(width), math.sqrt(variance) / width,
            first, first - second, edge)


def _stage(runner, logmel, centers, lexical, kinds, language_id, width):
    predictions = []
    for start in range(0, len(centers), 16):
        indices = np.minimum(np.arange(start, start + 16), len(centers) - 1)
        mel = np.stack([_crop(logmel, centers[i], width) for i in indices])[:, None]
        result = runner(mel=mel, text_bytes=lexical[indices],
                        language_id=np.full(16, language_id, dtype=np.int32),
                        boundary_kind=kinds[indices])
        logits = result.get("logits")
        if logits is None or logits.dtype != np.float32 or logits.shape != (16, width):
            raise RuntimeError(f"Align expected logits as [16, {width}] float32.")
        predictions.extend(_prediction(row) for row in logits[:min(16, len(centers) - start)])
    return predictions


def _rounded(value):
    """Swift's default rounding is nearest, ties away from zero."""
    return math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5)


def refine(path, words, language, progress=None):
    """Return the same words with corrected times, retaining unsafe proposals."""
    for index, word in enumerate(words):
        for key in ("start", "end"):
            value = word[key]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not -1 <= value <= 10_000_000):
                raise ValueError(f"Invalid Align input: word {index} {key} must be a finite time from -1 to 10000000 seconds.")
    # Decode even for an unsupported language, as the upstream API validates
    # nonempty audio before its language passthrough.
    audio = _read_wav(path, 16000)
    if not words:
        return []
    if progress:
        progress("Loading Align. First use downloads model weights.")
    # Serialize the shared interpreters and initialization; failed loads retry.
    with _LOCK:
        config, filters, calibrator, stages = _load()
        language_id = config["languages"].get(language[:2].lower())
        if language_id is None:
            return [dict(word) for word in words]
        if config["sample_rate"] != 16000:
            raise ValueError("Align model: expected the pinned 16000 Hz configuration.")
        if progress:
            progress("Refining word timestamps with Align.")
        logmel = _log_mel(audio, config, filters)
        frames, lexical = [], []
        for index, word in enumerate(words):
            previous = words[index - 1]["text"] if index else ""
            following = words[index + 1]["text"] if index + 1 < len(words) else ""
            frames.extend(_rounded(word[key] * config["sample_rate"] / config["hop_length"])
                          for key in ("start", "end"))
            lexical.extend((_lexical(previous, word["text"]), _lexical(word["text"], following)))
        lexical = np.asarray(lexical, dtype=np.int32)
        kinds = np.tile(np.array([0, 1], dtype=np.int32), len(words))
        coarse_center, fine_center = config["coarse_frames"] // 2, config["fine_frames"] // 2
        coarse = _stage(stages[0], logmel, frames, lexical, kinds, language_id, config["coarse_frames"])
        centers = [frame + _rounded(pred[0] - coarse_center) if math.isfinite(pred[0]) else frame
                   for frame, pred in zip(frames, coarse)]
        fine = _stage(stages[1], logmel, centers, lexical, kinds, language_id, config["fine_frames"])
        corrections, safe = [], []
        for index, (c, f) in enumerate(zip(coarse, fine)):
            c_offset, f_offset = c[0] - coarse_center, f[0] - fine_center
            c_seconds, f_seconds = c_offset * config["hop_seconds"], f_offset * config["hop_seconds"]
            total = c_seconds + f_seconds
            features = ([c_seconds, *c[1:], f_seconds, *f[1:], total,
                         abs(c_seconds), abs(f_seconds), abs(total), c_seconds * f_seconds]
                        + [float(language == language_id) for language in range(9)] + [int(kinds[index])])
            corrections.append(calibrator.correction(features))
            safe.append(math.isfinite(c_offset) and math.isfinite(f_offset)
                        and abs(c_offset) < coarse_center - 2
                        and frames[index] - (coarse_center - 2) <= logmel.shape[1] - 1)
        output = []
        for index, word in enumerate(words):
            item = dict(word)
            start, end = word["start"] + corrections[2 * index], word["end"] + corrections[2 * index + 1]
            if safe[2 * index] and safe[2 * index + 1] and math.isfinite(start) and math.isfinite(end) and start < end:
                item.update(start=start, end=end, refined=True)
            output.append(item)
        return output
