"""Python/LiteRT port of Desert Ant Core 4.0.0 Who.

Adapted from Sources/Who at revision
9ac125cc4b10696a7ae1d18723fb585b8c025ee1:
https://github.com/Desert-Ant-Labs/desert-ant-core
Copyright (c) 2026 Desert Ant Labs B.V.
SPDX-License-Identifier: LicenseRef-DAL-Source-Available-1.0
License: https://license.desertant.com/1.0
Attribution: Who by Desert Ant Labs, https://desertant.com

The pinned model LICENSE.md is retained beside its weights in the Hub cache.
Model copyright: 2026 Studio Company B.V., trading as Desert Ant Labs.
LiteRT is copyright Google LLC, Apache-2.0:
https://www.apache.org/licenses/LICENSE-2.0

Runs the portable WAV mixdown/resampler, recording-wide Kaldi mean removal,
fixed-window queries, and voice pooling/average-linkage join. NumPy FFT/BLAS
and LiteRT may differ numerically from Swift/Accelerate; numerical and real
model parity require verification. Apple's decoder uses different resampling.
Call only from the inference worker. No audio is sent to a service.
"""

from functools import lru_cache
import json
import math
from pathlib import Path
import struct
import threading

import numpy as np


SDK_REVISION = "9ac125cc4b10696a7ae1d18723fb585b8c025ee1"
MODEL_ID = "who"
MODEL_REPO = "desert-ant-labs/who"
MODEL_TAG = "v0.3.1"
MODEL_REVISION = "debaf57feb8da21d1283e13aa6a7b1fda1178b7c"
GRAPHS = ("encoder_6000", "queries_6000", "encoder_30000", "queries_30000", "voice_3256")
MODEL_FILES = tuple(f"litert-int8/{name}.tflite" for name in GRAPHS) + (
    "litert-int8/who_meta.json", "litert-int8/who_mel_banks.f32",
    "litert-int8/who_voice_banks.f32", "litert-int8/who_embed.f16", "LICENSE.md",
)
_LOCK = threading.Lock()


def _dot(a, b):
    # Swift's reduce accumulates each product in float32, in input order.
    return np.cumsum(a * b, dtype=np.float32)[-1]


class _Frontend:
    def __init__(self, geometry, data):
        self.g = geometry
        if len(data) < 8:
            raise ValueError("Who model: truncated mel bank table.")
        mels, bins = struct.unpack_from("<II", data)
        if (mels != geometry["n_mels"] or bins != geometry["n_fft"] // 2 + 1
                or len(data) != 8 + 4 * mels * bins):
            raise ValueError("Who model: invalid mel bank table.")
        self.banks = np.frombuffer(data, "<f4", offset=8).reshape(mels, bins).T
        n = geometry["frame_samples"]
        self.window = (np.float32(.54) - np.float32(.46) *
                       np.cos(2 * math.pi * np.arange(n) / (n - 1)).astype(np.float32))

    def frames(self, audio):
        return max(0, 1 + (len(audio) - self.g["frame_samples"]) // self.g["shift_samples"])

    def raw(self, audio, first, count):
        g = self.g
        if not count:
            return np.empty((0, g["n_mels"]), np.float32)
        start = first * g["shift_samples"]
        samples = audio[start:start + (count - 1) * g["shift_samples"] + g["frame_samples"]]
        frames = np.lib.stride_tricks.sliding_window_view(samples, g["frame_samples"])[::g["shift_samples"]]
        frames = frames * np.float32(g["scale"])
        frames -= frames.mean(axis=1, dtype=np.float64).astype(np.float32)[:, None]
        frames[:, 1:] -= np.float32(g["preemphasis"]) * frames[:, :-1].copy()
        frames[:, 0] -= np.float32(g["preemphasis"]) * frames[:, 0]
        spectrum = np.fft.rfft(frames * self.window, n=g["n_fft"], axis=1)
        re, im = spectrum.real.astype(np.float32), spectrum.imag.astype(np.float32)
        power = re * re + im * im
        mel = (power.astype(np.float64) @ self.banks.astype(np.float64)).astype(np.float32)
        return np.log(np.maximum(mel, np.float32(g["log_floor"])))

    def means(self, audio):
        count = self.frames(audio)
        sums = np.zeros(self.g["n_mels"], np.float64)
        for first in range(0, count, 6000):
            mel = self.raw(audio, first, min(6000, count - first))
            sums += mel.sum(axis=0, dtype=np.float64).astype(np.float32).astype(np.float64)
        return (sums / max(count, 1)).astype(np.float32), count

    def features(self, audio, first, count, means):
        return self.raw(audio, first, count) - means


class _Embedding:
    def __init__(self, data):
        if len(data) < 8:
            raise ValueError("Who model: truncated embedding sidecar.")
        out, inner = struct.unpack_from("<II", data)
        if not out or not inner or inner % 2 or len(data) != 8 + 2 * (out * inner + out):
            raise ValueError("Who model: invalid embedding sidecar.")
        values = np.frombuffer(data, "<f2", offset=8).astype(np.float32)
        self.weight = values[:out * inner].reshape(out, inner)
        self.bias = values[out * inner:]
        self.columns = inner // 2

    def embed(self, pool):
        sums, squares, count = pool
        if count < 2:
            return None
        mean = sums / count
        variance = np.maximum((squares - count * mean * mean) / (count - 1), 0)
        stats = np.concatenate((mean, np.sqrt(variance))).astype(np.float32)
        result = self.bias + np.cumsum(self.weight * stats, axis=1, dtype=np.float32)[:, -1]
        norm = np.sqrt(_dot(result, result)) + np.float32(1e-8)
        return result / norm


def _cluster(voices, cosine):
    n = len(voices)
    distance = np.zeros((n, n), np.float32)
    for i in range(n):
        for j in range(i + 1, n):
            distance[i, j] = distance[j, i] = np.float32(1) - _dot(voices[i], voices[j])
    sizes, members = [1] * n, list(range(n))
    alive = [True] * n
    threshold = np.float32(1) - np.float32(cosine)
    while True:
        best, pair = np.float32(np.inf), None
        for a in range(n):
            if alive[a]:
                for b in range(a + 1, n):
                    if alive[b] and distance[a, b] < best:
                        best, pair = distance[a, b], (a, b)
        if pair is None or best >= threshold:
            break
        a, b = pair
        for c in range(n):
            if alive[c] and c not in pair:
                merged = (np.float32(sizes[a]) * distance[a, c] + np.float32(sizes[b]) * distance[b, c]) / np.float32(sizes[a] + sizes[b])
                distance[a, c] = distance[c, a] = merged
        sizes[a] += sizes[b]
        alive[b] = False
        members = [a if member == b else member for member in members]
    numbered = {}
    return [numbered.setdefault(member, len(numbered)) for member in members]


def _voice_windows(frames, width, margin, per_column):
    columns = frames // per_column
    if frames <= width:
        yield 0, 0, columns, 0
        return
    kept = start = 0
    while kept < columns:
        last = start + width >= frames
        if last:
            start = frames - width
        end = columns if last else (start + width - margin) // per_column
        yield start, kept - start // per_column, end - start // per_column, kept
        kept = end
        start += width - 2 * margin


class _Model:
    def __init__(self, paths):
        from ai_edge_litert.interpreter import Interpreter

        self.meta = json.loads(paths["who_meta.json"].read_text(encoding="utf-8"))
        meta = self.meta
        if meta["schema"] != 2 or meta["model"]["id"] != MODEL_ID or meta["model"]["architecture"] != "eend_m2f":
            raise ValueError("Who model: unsupported metadata.")
        self.windows = sorted(meta["windows"], key=lambda item: item["frames"])
        if not self.windows:
            raise ValueError("Who model: no traced window.")
        for window in self.windows:
            if (window["frames"] != window["low"] * meta["frames"]["downsample"]
                    or sum(window["chunks"]) != window["frames"]
                    or len(window["chunks"]) + 1 != len(window["queries"]["inputs"])):
                raise ValueError("Who model: invalid window geometry.")
        self.frontend = _Frontend(meta["frontend"], paths["who_mel_banks.f32"].read_bytes())
        self.voice_frontend = self.embedding = None
        if voice := meta.get("voice"):
            if (not meta.get("join") or voice["mel_frames"] % voice["mel_frames_per_column"]
                    or voice["margin_mel_frames"] % voice["mel_frames_per_column"]):
                raise ValueError("Who model: invalid voice geometry.")
            self.voice_frontend = _Frontend(voice["frontend"], paths["who_voice_banks.f32"].read_bytes())
            self.embedding = _Embedding(paths["who_embed.f16"].read_bytes())
            if self.embedding.columns != voice["columns_dim"] or len(self.embedding.bias) != voice["embedding"]["dim"]:
                raise ValueError("Who model: embedding geometry mismatch.")
        self.sessions = {}
        for name in GRAPHS:
            interpreter = Interpreter(model_path=str(paths[name + ".tflite"]), num_threads=4)
            interpreter.allocate_tensors()
            signatures = interpreter.get_signature_list()
            if len(signatures) != 1:
                raise ValueError("Who model: expected one LiteRT signature.")
            runner = interpreter.get_signature_runner(next(iter(signatures)))
            self.sessions[name] = interpreter, runner

    def run(self, graph, inputs, expected):
        name = Path(graph["compiled"]).stem
        outputs = self.sessions[name][1](**inputs)
        result = []
        for key, count in zip(graph["outputs"], expected):
            array = outputs[key]
            if array.dtype != np.float32 or array.size != count:
                raise ValueError(f"Who graph {name}: invalid output {key}.")
            result.append(array.reshape(-1))
        return result

    def logits(self, audio, first, count, means):
        meta = self.meta
        dim, queries = meta["model"]["dim"], meta["model"]["queries"]
        window = next(item for item in self.windows if item["frames"] >= count)
        mel = self.frontend.features(audio, first, count, means)
        mel = np.pad(mel, ((0, window["frames"] - count), (0, 0)), mode="edge")[None]
        encoded = self.run(window["encoder"], {window["encoder"]["inputs"][0]: mel},
                           [window["low"] * dim, window["frames"] * dim])
        inputs = {window["queries"]["inputs"][0]: encoded[0].reshape(1, window["low"], dim)}
        at = 0
        for key, frames in zip(window["queries"]["inputs"][1:], window["chunks"]):
            inputs[key] = encoded[1][at * dim:(at + frames) * dim].reshape(1, frames, dim)
            at += frames
        out = self.run(window["queries"], inputs,
                       [queries, queries * dim] + [queries * frames for frames in window["chunks"]])
        masks = np.concatenate([array.reshape(queries, frames) for array, frames in zip(out[2:], window["chunks"])], axis=1)[:, :count]
        with np.errstate(over="ignore"):
            presence = np.float32(1) / (np.float32(1) + np.exp(-out[0]))
            masks = np.float32(1) / (np.float32(1) + np.exp(-masks))
        return presence, masks

    def stretches(self, presence, masks):
        decision = self.meta["decision"]
        if decision["rule"] not in ("mask", "product"):
            raise ValueError("Who model: unknown decision rule.")
        stretches = []
        for query in np.flatnonzero(presence > np.float32(decision["presence_threshold"])):
            activity = masks[query].copy()
            if decision["rule"] == "product":
                activity *= presence[query]
            pool = decision["pool"]
            if pool > 1:
                for first in range(0, len(activity), pool):
                    group = activity[first:first + pool]
                    group[:] = np.cumsum(group, dtype=np.float32)[-1] / np.float32(len(group))
            on = activity > np.float32(decision["mask_threshold"])
            edges = np.flatnonzero(np.diff(np.concatenate(([False], on, [False]))))
            stretches.extend((int(query), int(first), int(end)) for first, end in zip(edges[::2], edges[1::2]))
        return stretches

    def join(self, lanes, audio, mel_frames):
        voice, join = self.meta["voice"], self.meta["join"]
        frontend, embedding = self.voice_frontend, self.embedding
        means, frames = frontend.means(audio)
        per_column = voice["mel_frames_per_column"]
        used = min(frames, mel_frames) // per_column * per_column
        columns = used // per_column
        minimum = math.floor(join["min_solo_s"] / self.meta["frames"]["step_s"] + .5)
        masks, pools = [], []
        for lane in lanes:
            mask = None
            if np.count_nonzero(lane["solo"]) >= minimum:
                mask = np.zeros(columns, bool)
                offset, solo = lane["offset"], lane["solo"]
                for c in range(max(offset // per_column, 0), min((offset + len(solo) + per_column - 1) // per_column, columns)):
                    first, end = max(c * per_column - offset, 0), min((c + 1) * per_column - offset, len(solo))
                    mask[c] = 2 * np.count_nonzero(solo[first:end]) >= per_column
            masks.append(mask)
            pools.append([np.zeros(embedding.columns, np.float64), np.zeros(embedding.columns, np.float64), 0])
        width = voice["mel_frames"]
        for start, low, high, place in _voice_windows(used, width, voice["margin_mel_frames"], per_column):
            available = min(width, used - start)
            mel = np.zeros((1, width, frontend.g["n_mels"]), np.float32)
            mel[0, :available] = frontend.features(audio, start, available, means)
            graph = {"compiled": voice["compiled"], "outputs": voice["outputs"]}
            out = self.run(graph, {voice["inputs"][0]: mel}, [width // per_column * embedding.columns])[0].reshape(-1, embedding.columns)
            for row in range(low, high):
                column = place + row - low
                value = out[row].astype(np.float64)
                for mask, pool in zip(masks, pools):
                    if mask is not None and mask[column]:
                        pool[0] += value
                        pool[1] += value * value
                        pool[2] += 1
        voiced, voices = [], []
        for index, (mask, pool) in enumerate(zip(masks, pools)):
            unit = embedding.embed(pool) if mask is not None else None
            if unit is not None:
                voiced.append(index)
                voices.append(unit)
        clustered = _cluster(voices, join["cosine"])
        labels = [-1] * len(lanes)
        for index, label in zip(voiced, clustered):
            labels[index] = label
        if join.get("voiceless") == "fold" and voiced:
            for index, lane in enumerate(lanes):
                if labels[index] >= 0:
                    continue
                best, best_gap, best_overlap = voiced[0], math.inf, -math.inf
                for candidate in voiced:
                    gap, overlap = math.inf, 0.
                    for a in lane["turns"]:
                        for b in lanes[candidate]["turns"]:
                            shared = min(a[1], b[1]) - max(a[0], b[0])
                            gap, overlap = min(gap, max(0., -shared)), overlap + max(0., shared)
                    if gap < best_gap or (gap == best_gap and overlap > best_overlap):
                        best, best_gap, best_overlap = candidate, gap, overlap
                labels[index] = labels[best]
            numbered = {}
            labels = [numbered.setdefault(label, len(numbered)) for label in labels]
        else:
            next_label = max(clustered, default=-1) + 1
            for index, label in enumerate(labels):
                if label < 0:
                    labels[index] = next_label
                    next_label += 1
        turns = [(start, end, label) for lane, label in zip(lanes, labels) for start, end, _ in lane["turns"]]
        merged = []
        for start, end, label in sorted(turns, key=lambda item: (item[2], item[0])):
            if merged and merged[-1][2] == label and start <= merged[-1][1] + 1e-6:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end), label)
            else:
                merged.append((start, end, label))
        return merged


@lru_cache(maxsize=1)
def _load():
    from huggingface_hub import hf_hub_download
    from . import model_usage

    paths = {Path(name).name: Path(hf_hub_download(MODEL_REPO, name, revision=MODEL_REVISION))
             for name in MODEL_FILES}
    model = _Model(paths)
    model_usage.model_loaded(MODEL_ID, MODEL_TAG)
    return model


def diarize(path, progress=None):
    """Return overlapping turns and speaker count, numbered by first appearance."""
    from .align_runtime import _read_wav

    with _LOCK:
        if progress:
            progress("Loading Who speaker model")
        model = _load()
        audio = _read_wav(path, model.meta["audio"]["sample_rate"])
        means, frames = model.frontend.means(audio)
        if frames <= 0:
            raise ValueError("Invalid Who audio: shorter than one frame.")
        maximum = model.windows[-1]["frames"]
        lanes, turns = [], []
        step = model.meta["frames"]["step_s"]
        centre = model.meta["frames"]["first_centre_s"]
        for piece, first in enumerate(range(0, frames, maximum)):
            if progress:
                progress(f"Labeling speakers: piece {piece + 1}/{math.ceil(frames / maximum)}")
            count = min(maximum, frames - first)
            presence, masks = model.logits(audio, first, count, means)
            stretches = model.stretches(presence, masks)
            decided = sorted({query for query, _, _ in stretches})
            on = masks[decided] > np.float32(model.meta["decision"]["mask_threshold"])
            for row, query in enumerate(decided):
                label = piece * model.meta["model"]["queries"] + query
                lane_turns = [(max(centre + step * a - step / 2, 0) + first * step,
                               centre + step * (b - 1) + step / 2 + first * step, label)
                              for q, a, b in stretches if q == query]
                turns.extend(lane_turns)
                lanes.append({"turns": lane_turns, "offset": first,
                              "solo": on[row] & (on.sum(axis=0) == 1)})
        if frames > maximum and model.voice_frontend is not None:
            if progress:
                progress("Joining speakers across pieces")
            turns = model.join(lanes, audio, frames)
        labels, result = {}, []
        for start, end, label in sorted(turns, key=lambda item: (item[0], item[2])):
            speaker = labels.setdefault(label, len(labels))
            result.append({"start": start, "end": end, "speaker": speaker})
        return result, len(labels)
