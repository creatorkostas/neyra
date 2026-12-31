"""Telegram TinyLID v1, fast 20 ms frames on the TinyASR Vulkan backend."""

import gzip
import hashlib
import struct
import numpy as np

from .tiny_gpu import Graph, vk
from .tiny_tzf import packed_tensor

DIGEST = "40237963d6012b31ac8a62a3efe887f0a1a1a07ed6dd99bf0b3e48b739029876"


class Detector(Graph):
    workspace = 10 << 20

    def load_weights(self, path, digest, cancelled):
        self.w, self.shape = {}, {}
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError("TinyLID checksum mismatch")
            source.seek(0)
            with gzip.GzipFile(fileobj=source) as stream:
                return self.upload(5 << 20, self.blocks(stream), cancelled)

    def blocks(self, stream):
        if struct.unpack("<4s10I", stream.read(44)) != (
            b"TLID",
            1,
            80,
            384,
            6,
            4,
            79,
            1536,
            1536,
            1536,
            1536,
        ):
            raise ValueError("Unsupported TinyLID header")
        self.languages = [
            stream.read(stream.read(1)[0]).split(b"\0")[0].decode() for _ in range(79)
        ]
        offset = 0

        def tensor(name, rows, cols):
            nonlocal offset
            self.w[name] = offset
            self.shape[name] = (rows, cols)
            n = rows * cols
            if name == "mel.weight":
                offset += n
                return stream.read(n * 4)
            kind, r, c = struct.unpack("<BII", stream.read(9))
            if (r, c) != (rows, cols) or kind not in (0, 1):
                raise ValueError(f"Unexpected TinyLID tensor {name}: {r}x{c}")
            if kind == 0:
                offset += n
                return stream.read(n * 4)
            group = int.from_bytes(stream.read(4), "little")
            scales = stream.read(n // group * 2)
            codes = stream.read(n // 2)
            block = packed_tensor(4, group, True, codes, scales)
            self.w[name] = -offset - 2
            offset += len(block) // 4
            return block

        def linear(name, rows, cols, bias=True):
            yield tensor(name + ".weight", rows, cols)
            if bias:
                yield tensor(name + ".bias", rows, 1)

        yield tensor("mel.weight", 80, 201)
        yield from linear("conv1", 384, 240)
        yield from linear("conv2", 384, 1152)
        for i in range(4):
            p = f"{i}."
            yield from linear(p + "ln1", 384, 1)
            for k in ("q", "k", "v", "o"):
                yield from linear(p + k, 384, 384, k != "k")
            yield from linear(p + "ln2", 384, 1)
            yield from linear(p + "fc1", 1536, 384)
            yield from linear(p + "fc2", 384, 1536)
        yield from linear("out", 384, 1)
        yield from linear("pool", 1, 384)
        yield from linear("norm", 384, 1)
        yield from linear("head", 79, 384)
        if stream.read(1):
            raise ValueError("Unexpected TinyLID trailer")

    def normalize(self, x, t, name):
        return self.op(34, x, t, 384, self.w[name + ".weight"], self.w[name + ".bias"])

    def scores(self, audio):
        """Return language logits for up to three seconds of 16 kHz audio."""
        audio = audio[-48000:]
        t = (len(audio) + 319) // 320
        if not t:
            return {}
        samples = np.pad(audio, (0, t * 320 - len(audio)))
        frames = np.lib.stride_tricks.sliding_window_view(
            np.pad(samples, 200, mode="reflect"), 400
        )[::160][: 2 * t]
        power = abs(np.fft.rfft(frames * np.hanning(401)[:-1])) ** 2
        self.top = self.used = 0
        mel = self.linear(self.input(power), 2 * t, "mel")
        log = self.op(38, mel, 2 * t, 80)
        peak = self.op(39, log, 1, 1, 160 * t)
        x = self.op(40, log, 2 * t, 80, peak)
        x = self.linear(self.op(33, x, 2 * t, 240, 1), 2 * t, "conv1", act=5)
        phase = np.arange(t)[:, None] * np.geomspace(1, 0.0001, 192)
        pos = self.input(np.concatenate([np.sin(phase), np.cos(phase)], axis=1))
        x = self.linear(self.op(33, x, t, 1152, 2), t, "conv2", pos, 5)
        for i in range(4):
            mark = self.top
            p = f"{i}."
            y = self.normalize(x, t, p + "ln1")
            q, k, v = [self.linear(y, t, p + name) for name in ("q", "k", "v")]
            att = self.op(9, self.op(35, q, 6 * t, t, k), 6 * t, t)
            y = self.linear(self.op(36, v, t, 384, att), t, p + "o", x)
            z = self.linear(self.normalize(y, t, p + "ln2"), t, p + "fc1", act=5)
            self.retain(x, self.linear(z, t, p + "fc2", y), t, 384)
            self.top = mark
        valid = max(1, len(audio) // 320)
        x = self.normalize(x, valid, "out")
        pool = self.op(9, self.linear(x, valid, "pool"), 1, valid)
        pooled = self.op(37, x, 1, 384, pool, valid)
        logits = self.linear(self.normalize(pooled, 1, "norm"), 1, "head")
        self.op(30, logits, 1, 79)
        self.dev.barrier(self.cmd, vk.SHADER, vk.HOST_READ)
        self.flush()
        return dict(zip(self.languages, self.io[1:80].tolist()))
