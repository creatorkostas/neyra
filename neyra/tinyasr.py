"""Telegram TinyASR live dictation."""

from pathlib import Path
import re
import queue
import threading

import numpy as np

AUTO = {"tiny_auto_el_en": ("el", "en"), "tiny_auto": ("en", "el", "es", "it", "pt")}
LANGUAGES = {
    "tiny_auto_el_en": "Auto (Greek / English)",
    "tiny_auto": "Auto (5 languages)",
    "tiny_en": "English",
    "tiny_el": "Ελληνικά (Greek)",
    "tiny_es": "Español",
    "tiny_it": "Italiano",
    "tiny_pt": "Português",
}
REVISION = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
PACKS = {
    "en-es-it-pt": "7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20",
    "el": "d3f8672c1908d2bcc34c92ee33b32ea89deea0c0e94559b923d5b4a7f3cc2361",
}


def cache_root():
    from PySide6.QtCore import QStandardPaths

    return (
        Path(
            QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.CacheLocation
            )
        )
        / "tinyasr"
        / REVISION
    )


def files(pack, status):
    from huggingface_hub import hf_hub_download

    root = cache_root()
    name = "models/tinylid.bin.gz" if pack == "lid" else f"models/{pack}.tzf.gz"
    if not (root / name).is_file():
        status("downloading", f"Downloading {Path(name).name}", -1)
        hf_hub_download(
            "TelegramMessenger/TinyASR", name, revision=REVISION, local_dir=root
        )
    return root / name


def context(tokens, lang, keywords):
    """Reward the next subword on a matching dictionary phrase, more after its prefix."""
    offset = lang * 1024
    pieces = {
        tokens[i]: i
        for i in range(32 + offset, 1056 + offset)
        if not tokens[i].startswith("<")
    }
    pieces["▁"] = 3
    edges = {}
    for phrase in list(keywords)[:128]:
        text = "▁" + "▁".join(phrase.strip().split())
        if not 1 < len(text) <= 80:
            continue
        path = []
        while text:
            part = next(
                (
                    text[:n]
                    for n in range(min(32, len(text)), 0, -1)
                    if text[:n] in pieces
                ),
                None,
            )
            if not part:
                break
            path.append(pieces[part])
            text = text[len(part) :]
        if text or len(path) > 24:
            continue
        for i, token in enumerate(path):
            if token != 3:
                edges.setdefault(tuple(path[:i]), set()).add(token - offset)
    lengths = sorted({len(prefix) for prefix in edges}, reverse=True)

    def boosts(ids):
        for size in lengths:
            if size > len(ids):
                continue
            match = edges.get(tuple(ids[-size:]) if size else ())
            if match:
                return [(token, 2.4 if size else 1.1) for token in match]
        return ()

    return boosts


def clean(text, final):
    text = re.sub(r"\s+([,.?!:…])", r"\1", text.replace("▁", " ")).strip()
    if final and text:
        text = text[0].upper() + text[1:]
        if text[-1].isalnum():
            text += "."
    return text


class TranscriptQueue(queue.Queue):
    """Only explicit transcript sessions retain audio, in memory, for playback."""

    def __init__(self):
        super().__init__()
        self.cancelled = False
        self.file_mode = False
        self.pcm = bytearray()
        self.starts = []
        self.offset = 0
        self.language = ""

    def get(self):
        block = super().get()
        if self.cancelled:
            return None
        if block is not None:
            self.pcm.extend((np.clip(block, -1, 1) * 32767).astype("<i2").tobytes())
        return block

    def commit(self, engine, samples, text, padding=0):
        if text:
            times = engine.word_frames
            for index in range(len(text.split())):
                frame = times[min(index, len(times) - 1)] if times else 0
                # A transducer emits a token after hearing its first sounds.
                start = max(0, frame * 640 - padding - 2560)
                self.starts.append(self.offset + min(start, samples - 1))
        self.offset += samples


class TinyEngine:
    provider = "Vulkan"

    def __init__(self, model, status, cancelled, device=None):
        from .tiny_gpu import Graph, ZapGraph

        code = model.split("_")[1]
        pack = "el" if code == "el" else "en-es-it-pt"
        self.lang = pack.split("-").index(code)
        self.lock = threading.Lock()
        self.cancelled = cancelled
        path = files(pack, status)
        status("loading", f"Uploading TinyASR INT4 {pack} to Vulkan", -1)
        self.graph = (ZapGraph if code == "el" else Graph)(path, PACKS[pack], cancelled)
        self.tokens = self.graph.tokens

    def close(self):
        with self.lock:
            self.graph.dev.close()

    def recognize(self, audio, lang, bias):
        from .stt import SILENCE

        self.word_frames = []
        if len(audio) < 1600 or np.mean(audio**2) < SILENCE:
            return ""
        with self.lock:
            if self.cancelled.is_set() or not self.graph.dev.handle:
                raise RuntimeError("TinyASR stopped")
            ids = self.graph.decode(features(audio), lang, bias)
            start = True
            frames = getattr(self.graph, "token_frames", None)
            for token, frame in zip(ids, frames if isinstance(frames, list) else ()):
                piece = self.tokens[token]
                if piece.startswith("<"):
                    continue
                if piece.startswith("▁"):
                    start = True
                if piece.strip("▁") and start:
                    self.word_frames.append(frame)
                    start = False
        return clean(
            "".join(self.tokens[i] for i in ids if not self.tokens[i].startswith("<")),
            False,
        )

    def stream(self, chunks, keywords, emit):
        from .stt import WINDOW_SAMPLES, window_end

        bias = context(self.tokens, self.lang, keywords)
        committed = []
        previous = None
        previous_text = ""

        def transcribe(audio):
            return self.recognize(audio, self.lang, bias)

        pending = np.empty(0, np.float32)
        file_mode = isinstance(chunks, TranscriptQueue) and chunks.file_mode
        preview_at = WINDOW_SAMPLES if file_mode else 5120
        while True:
            block = chunks.get()
            if block is None:
                break
            pending = np.concatenate(
                (pending, np.asarray(block, dtype=np.float32).reshape(-1))
            )
            if len(pending) < preview_at and len(pending) < WINDOW_SAMPLES:
                continue
            while (cut := window_end(pending)) is not None:
                # Revisit two adjacent preview windows together. This gives
                # the final pass context across cuts without retaining a session.
                if previous is None:
                    previous = pending[:cut].copy()
                    previous_text = transcribe(previous)
                else:
                    joined = np.concatenate((previous, pending[:cut]))
                    text = transcribe(joined)
                    if isinstance(chunks, TranscriptQueue):
                        chunks.commit(self, len(joined), text)
                    if text:
                        committed.append(text)
                    previous, previous_text = None, ""
                pending = pending[cut:].copy()
                emit(" ".join([*committed, previous_text]).strip())
            if not file_mode and len(pending) >= 5120:
                draft = transcribe(pending)
                if draft:
                    emit(" ".join(filter(None, [*committed, previous_text, draft])))
            preview_at = WINDOW_SAMPLES if file_mode else len(pending) + 5120
        if previous is not None:
            pending = np.concatenate((previous, pending))
        last = transcribe(pending)
        if isinstance(chunks, TranscriptQueue):
            chunks.commit(self, len(pending), last)
        return clean(" ".join([*committed, last]), True)


def features(audio):
    frames = (len(audio) + 80) // 160
    x = np.lib.stride_tricks.sliding_window_view(
        np.pad(audio, (120, 280), mode="symmetric"), 400
    )[::160][:frames].copy()
    x -= x.mean(axis=1, keepdims=True)
    x[:, 1:] -= 0.97 * x[:, :-1]
    x[:, 0] *= 0.03
    power = abs(np.fft.rfft(x * np.hanning(400) ** 0.85, 512)[:, :256]) ** 2
    lo, hi = np.log1p(np.array([20, 7600]) / 700)
    bins = (np.log1p(np.arange(256) * 16000 / 512 / 700) - lo) * 81 / (hi - lo)
    filters = np.maximum(0, 1 - abs(bins[:, None] - np.arange(1, 81)))
    return np.log(np.maximum(power @ filters, np.finfo(np.float32).eps)).astype("f")


class AutoEngine:
    """One detector and two resident speech packs, shared by all five locales."""

    provider = "Vulkan"

    def __init__(self, model, status, cancelled, device=None):
        from .tiny_lid import Detector, DIGEST

        self.codes = AUTO[model]
        self.lock = threading.Lock()
        self.cancelled = cancelled
        self.engines = {}
        self.detector = None
        try:
            path = files("lid", status)
            status("loading", "Loading TinyLID on Vulkan", -1)
            self.detector = Detector(path, DIGEST, cancelled)
            for code in ("en", "el"):
                self.engines[code] = TinyEngine("tiny_" + code, status, cancelled)
        except BaseException:
            self.close()
            raise

    def close(self):
        with self.lock:
            if self.detector:
                self.detector.dev.close()
            for engine in self.engines.values():
                engine.close()

    def detect(self, audio, current):
        from .stt import SILENCE

        tail = audio if len(audio) <= 38400 else audio[-19200:]
        if len(tail) < 3200 or np.mean(tail**2) < SILENCE:
            return current
        with self.lock:
            if self.cancelled.is_set() or not self.detector.dev.handle:
                raise RuntimeError("TinyLID stopped")
            scores = self.detector.scores(tail)
            best = max(self.codes, key=scores.get)
            if current and best != current:
                # A longer window resolves uncertain votes on short fragments.
                if scores[best] - scores[current] < 1.4:
                    scores = self.detector.scores(audio)
                    best = max(self.codes, key=scores.get)
                    if scores[best] - scores[current] < 0.8:
                        return current
        return best

    def bilingual_switch(self, audio, current):
        """Check overlapping speech windows without waiting for a silence event."""
        from .stt import SILENCE

        tail = audio[-11520:]
        if len(tail) < 3200 or np.mean(tail**2) < SILENCE:
            return current, 0
        with self.lock:
            if self.cancelled.is_set() or not self.detector.dev.handle:
                raise RuntimeError("TinyLID stopped")

            def margin(block):
                scores = self.detector.scores(block)
                return scores["el"] - scores["en"]

            score = margin(tail)
            if current is None:
                return ("el" if score > 0 else "en"), 0
            # Short Greek fragments often have weaker scores than English.
            # Require positive evidence for the other language before cutting.
            if len(audio) < 16000 or (
                score < 0.45 if current == "en" else score > -2.6
            ):
                return current, 0
            new = "el" if current == "en" else "en"
            choices = []
            # Compare both sides every 80 ms, including fully voiced boundaries.
            for back in range(5120, 16641, 1280):
                cut = len(audio) - back
                if cut < 6400:
                    continue
                before = audio[max(0, cut - 11520) : cut]
                after = audio[cut : cut + 11520]
                if np.mean(after**2) < SILENCE:
                    continue
                if np.mean(before**2) < SILENCE:
                    # After a long gap there is no previous speech to score.
                    return new, cut
                left = margin(before)
                right = margin(after)
                greek, english = (right, left) if new == "el" else (left, right)
                if greek < 0 or english > -1.6:
                    continue
                choices.append((greek - english - 0.25 * abs(back - 9600) / 1280, cut))
            if not choices:
                # The first short preview can be wrong. Revise it as a whole
                # only if the longer utterance also favors the new language.
                if len(audio) <= 26880:
                    full = margin(audio)
                    if (new == "el" and full > 1) or (new == "en" and full < -3):
                        return new, 0
                return current, 0
            return new, max(choices)[1]

    def switch_cut(self, audio, old, new):
        """Locate the transition using language evidence on both sides of a gap."""
        # Score several possible boundaries only when the language changes.
        # A pause by itself can occur inside either phrase.
        end = len(audio)
        choices = []
        with self.lock:
            if self.cancelled.is_set() or not self.detector.dev.handle:
                raise RuntimeError("TinyLID stopped")
            for back in range(9600, 28801, 3200):
                center = end - back
                frames = audio[center - 1600 : center + 1600].reshape(-1, 320)
                energy = np.mean(frames**2, axis=1)
                quiet = np.convolve(energy, np.ones(3) / 3, mode="valid")
                index = int(quiet.argmin())
                cut = center - 1600 + index * 320 + 480
                left = self.detector.scores(audio[max(0, cut - 14400) : cut])
                right = self.detector.scores(audio[cut : cut + 14400])
                margin = min(left[old] - left[new], right[new] - right[old])
                pause = min(1.0, float(np.log1p(quiet[index] / 1e-5)) / 6)
                choices.append((margin - pause - 0.2 * abs(back - 16000) / 3200, cut))
        return max(choices)[1]

    def stream(self, chunks, keywords, emit):
        from .stt import SILENCE, WINDOW_SAMPLES, window_end

        routes = {}
        for code in self.codes:
            engine = self.engines["el" if code == "el" else "en"]
            lang = 0 if code == "el" else ("en", "es", "it", "pt").index(code)
            routes[code] = (engine, lang, context(engine.tokens, lang, keywords))

        def recognize(audio, code, commit=False):
            if not code:
                if commit and isinstance(chunks, TranscriptQueue):
                    chunks.offset += len(audio)
                return ""
            engine, lang, bias = routes[code]
            padding = 0
            if isinstance(chunks, TranscriptQueue):
                chunks.language = LANGUAGES["tiny_" + code]
            text = engine.recognize(audio, lang, bias)
            # A clipped first phoneme can cause the decoder to emit
            # only blanks. Give short voiced fragments synthetic edge context.
            if not text and 3200 <= len(audio) < 32000:
                for padding in (1600, 3200):
                    text = engine.recognize(np.pad(audio, padding), lang, bias)
                    if text:
                        break
            if commit and isinstance(chunks, TranscriptQueue):
                chunks.commit(engine, len(audio), text, padding)
            return text

        committed = []
        current = None
        pending = np.empty(0, np.float32)
        # Check language twice per bilingual preview. On a switch, update
        # immediately so even a short insertion appears while recording.
        bilingual = self.codes == AUTO["tiny_auto_el_en"]
        hop = 3840 if bilingual else 9600
        next_check = hop * 2 if bilingual else hop
        last_preview = 0
        while True:
            block = chunks.get()
            final = block is None
            if not final:
                pending = np.concatenate(
                    (pending, np.asarray(block, dtype=np.float32).reshape(-1))
                )
            # Process every hop even when capture queued a large block during load.
            while len(pending) >= next_check or final:
                end = min(next_check, len(pending))
                segment = pending[:end]
                if bilingual:
                    code, cut = self.bilingual_switch(segment, current)
                else:
                    code = self.detect(segment, current)
                    cut = 0
                    if current and code != current and end > 38400:
                        cut = self.switch_cut(segment, current, code)
                switched = bool(cut)
                if not cut and end >= WINDOW_SAMPLES:
                    cut = window_end(segment) or 0
                if cut:
                    text = recognize(segment[:cut], current, True)
                    if text:
                        if (
                            switched
                            and bilingual
                            and np.mean(segment[cut - 800 : cut + 800] ** 2) >= SILENCE
                        ):
                            text = text.rstrip(".,")
                        committed.append(text)
                    pending = pending[cut:]
                    end -= cut
                current = code
                if (
                    not final
                    and not cut
                    and isinstance(chunks, TranscriptQueue)
                    and chunks.file_mode
                ):
                    next_check = end + hop
                    continue
                if bilingual and not final and not cut and end - last_preview < 7680:
                    next_check = end + hop
                    continue
                last_preview = end
                draft = recognize(pending[:end], current, final and end == len(pending))
                text = " ".join(filter(None, [*committed, draft]))
                if final and end == len(pending):
                    return clean(text.rstrip(",") if bilingual else text, True)
                if text:
                    emit(text)
                next_check = end + hop
