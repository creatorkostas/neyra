"""Native Vulkan TinyASR graphs. Storage offsets count 32-bit words."""

import ctypes
import hashlib
import gzip
import struct
from pathlib import Path

import numpy as np

from . import vulkan_compute as vk

SHADERS = Path(__file__).with_name("tiny_shaders")
if not SHADERS.is_dir():
    SHADERS = SHADERS.parent.parent / "assets" / "tiny_shaders"


class Graph:
    zap = False
    workspace = 52 << 20

    def __init__(self, path, digest, cancelled):
        self.dev = dev = vk.Device()
        try:
            if not dev.discrete or dev.max_range < self.workspace:
                raise RuntimeError(
                    "TinyASR requires a discrete Vulkan GPU with 52 MiB storage buffers."
                )
            self.stride = {}
            weights = self.load_weights(path, digest, cancelled)
            self.weight_bytes = weights.length
            self.arena = vk.Buffer(dev, self.workspace, vk.STORAGE, vk.DEVICE_LOCAL)
            self.host = vk.Buffer(
                dev, 2 << 20, vk.STORAGE, vk.HOST_VISIBLE | vk.HOST_COHERENT
            )
            self.io = np.frombuffer(self.host.view(), np.float32)
            self.program = vk.Program(dev, [weights, self.arena, self.host], 64)
            self.ops, self.mm, self.best = [
                self.program.pipeline((SHADERS / (s + ".spv")).read_bytes())
                for s in ("ops", "linear", "best")
            ]
            self.program.bind(self.cmd)
        except BaseException:
            dev.close()
            raise

    def upload(self, length, blocks, cancelled):
        dev = self.dev
        weights = vk.Buffer(dev, length, vk.STORAGE | vk.TRANSFER_DST, vk.DEVICE_LOCAL)
        staging = vk.Buffer(
            dev, 4 << 20, vk.TRANSFER_SRC, vk.HOST_VISIBLE | vk.HOST_COHERENT
        )
        self.cmd = dev.commands()
        offset = 0

        def batches():
            batch = bytearray()
            for block in blocks:
                if len(batch) + len(block) > staging.length:
                    yield batch
                    batch = bytearray()
                batch.extend(block)
            if batch:
                yield batch

        for chunk in batches():
            if cancelled.is_set():
                raise RuntimeError("TinyASR loading cancelled")
            used = len(chunk)
            if used > staging.length or offset + used > length or used % 4:
                raise ValueError("Invalid TinyASR weight block")
            staging.view()[:used] = chunk
            copy = vk.Copy(0, offset, used)
            dev.lib.vkCmdCopyBuffer(
                self.cmd,
                staging.handle,
                weights.handle,
                vk.u32(1),
                ctypes.byref(copy),
            )
            dev.barrier(self.cmd, vk.ANY_WRITE)
            self.flush()
            offset += used
        staging.free()
        return weights

    def load_weights(self, path, digest, cancelled):
        from .tiny_tzf import tensors

        self.w, self.shape = {}, {}
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError("TinyASR pack checksum mismatch")
            source.seek(0)
            with gzip.GzipFile(fileobj=source) as stream:
                return self.upload(
                    (39 if self.zap else 36) << 20, tensors(stream, self), cancelled
                )

    def flush(self):
        dev = self.dev
        dev.end(self.cmd)
        dev.submit(self.cmd)
        dev.wait()
        dev.begin(self.cmd)
        if hasattr(self, "program"):
            self.program.bind(self.cmd)

    def alloc(self, count):
        start = self.top
        self.top += count
        if self.top * 4 > self.arena.length:
            raise RuntimeError("TinyASR window exceeds GPU workspace")
        return start

    def dispatch(self, pipeline, groups, *args):
        self.program.dispatch(
            self.cmd, pipeline, struct.pack(f"{len(args)}i", *args), groups
        )
        self.dev.barrier(self.cmd)

    def op(self, code, src, t, d, *args):
        dst = self.alloc(t * d)
        count = t if code in (4, 9, 19, 24, 34) else t * d
        self.dispatch(
            self.ops, ((count + 127) // 128, 1, 1), code, dst, src, t, d, *args
        )
        return dst

    def retain(self, dst, src, t, d):
        # Copy a layer result into its persistent input slot before recycling
        # attention, projection and convolution scratch for the next layer.
        self.dispatch(self.ops, ((t * d + 127) // 128, 1, 1), 5, dst, src, t, d, d, -1)

    def input(self, data):
        t, d = data.shape
        self.io[self.used : self.used + data.size] = data.ravel()
        result = self.op(0, 0, t, d, self.used)
        self.used += data.size
        return result

    def linear(self, x, t, name, residual=-1, act=0):
        weight = name + ".weight"
        d, k = self.shape[weight][:2]
        if name.endswith(".rel_pos"):
            d, k = 16, 128
        dst = self.alloc(t * d)
        self.dispatch(
            self.mm,
            ((d + 15) // 16, (t + 15) // 16, 1),
            dst,
            x,
            t,
            d,
            k,
            self.w[weight],
            self.w.get(name + ".bias", -1),
            residual,
            act,
            self.stride.get(weight, k),
        )
        return dst

    def norm(self, x, t, d, name, lang=-1, language_offset=0):
        return self.op(
            4,
            x,
            t,
            d,
            self.w[name + ".bias"],
            self.w[name + ".log_scale"],
            lang,
            language_offset,
        )

    def embed(self, features, lang):
        t, width = features.shape
        x = self.input(features)
        w = self.w
        for layer, st, sf, pad in [
            (0, 1, 1, 1),
            (3 if self.zap else 4, 2, 2, 0),
            (5 if self.zap else 7, 1, 2, 0),
        ]:
            p = f"encoder_embed.conv.{layer}"
            d, k = self.shape[p + ".weight"][:2]
            t = (t - 3) // st + 1
            out = (width + 2 * pad - 3) // sf + 1
            x = self.op(
                32 if self.zap else 1,
                x,
                t * out,
                d,
                out,
                width,
                k,
                st,
                sf,
                pad,
                w[p + ".bias"],
                w[p + ".weight"],
            )
            width = out
        p = "encoder_embed.convnext."
        y = self.op(
            2,
            x,
            t * 19,
            128,
            w[p + "depthwise_conv.weight"],
            w[p + "depthwise_conv.bias"],
        )
        y = self.linear(y, t * 19, p + "pointwise_conv1", act=2 if self.zap else 1)
        x = self.linear(y, t * 19, p + "pointwise_conv2", x)
        x = self.op(3, x, t, 2432)
        x = self.linear(x, t, "encoder_embed.out")
        if self.zap:
            return self.op(16, x, (t + 3) // 4 * 4, 256, t, w["lang_embed.weight"]), t
        return self.norm(
            x, t, 192, "encoder_embed.out_norm", w["lang_embed.weight"], lang * 192
        ), t

    def layer(self, x, t, d, p, pe):
        w = self.w
        orig = x
        heads = 8 if d == 512 else 4
        q = self.linear(x, t, p + "self_attn_weights.in_proj")
        pos = self.linear(pe, 2 * t - 1, p + "self_attn_weights.linear_pos")
        scores = self.op(8, q, heads * t, t, heads, pos)
        att = self.op(9, scores, heads * t, t)
        for block in (
            "feed_forward1",
            "nonlin_attention",
            "self_attn1",
            "conv_module1",
            "feed_forward2",
            "self_attn2",
            "conv_module2",
            "feed_forward3",
        ):
            name = p + block + "."
            y = self.linear(x, t, name + "in_proj", act=int(block.startswith("feed")))
            if block.startswith("nonlin"):
                y = self.op(10, y, t, 3 * d // 4, att, 3)
            elif block.startswith("self"):
                y = self.op(10, y, t, heads * 12, att, 1)
            elif block.startswith("conv"):
                y = self.op(11, y, t, d)
                z = name + "depthwise_conv."
                y = self.op(
                    12,
                    y,
                    t,
                    d,
                    self.shape[z + "chunkwise_conv.weight"][-1],
                    *[
                        w[z + k]
                        for k in (
                            "causal_conv.weight",
                            "causal_conv.bias",
                            "chunkwise_conv.weight",
                            "chunkwise_conv.bias",
                            "chunkwise_conv_scale",
                        )
                    ],
                )
            x = self.linear(y, t, name + "out_proj", x)
            if block == "feed_forward2":
                x = self.op(7, x, t, d, orig, w[p + "bypass_mid.bypass_scale"], 1)
        x = self.norm(x, t, d, p + "norm")
        return self.op(7, x, t, d, orig, w[p + "bypass.bypass_scale"], 1)

    def encode(self, features, lang):
        self.top = self.used = 0
        # Only the embedding survives the front end. Reuse its convolution
        # scratch for the encoder rather than reserving both at once.
        embedded, frames = self.embed(features, lang)
        self.top = 0
        x = self.alloc(frames * 192)
        self.retain(x, embedded, frames, 192)
        prev = 192
        outputs = []
        for i, (d, ds, layers) in enumerate(
            [
                (192, 1, 2),
                (256, 2, 2),
                (384, 4, 3),
                (512, 8, 3),
                (384, 4, 3),
                (256, 2, 2),
            ]
        ):
            p = f"encoder.encoders.{i}."
            t = (frames + ds - 1) // ds
            base = self.op(5, x, frames, d, prev, -1)
            prev = d
            x = (
                base
                if ds == 1
                else self.op(6, base, t, d, ds, self.w[p + "downsample.bias"], frames)
            )
            v = np.arange(1 - t, t)
            angle = np.arctan(
                np.sign(v) * np.sqrt(48) * np.log1p(abs(v) / np.sqrt(48)) * np.pi / 24
            )
            phase = angle[:, None] * np.arange(1, 25)
            pe = np.stack((np.cos(phase), np.sin(phase)), axis=-1).reshape(len(v), 48)
            pe[:, -1] = 1
            pos = self.input(pe)
            for layer in range(layers):
                prefix = p + ("encoder." if i else "") + f"layers.{layer}."
                mark = self.top
                self.retain(x, self.layer(x, t, d, prefix, pos), t, d)
                self.top = mark
            if ds > 1:
                x = self.op(
                    7, x, frames, d, base, self.w[p + "out_combiner.bypass_scale"], ds
                )
            outputs.append(x)
        x = self.op(5, x, frames, 384, 256, outputs[4])
        x = self.op(5, x, frames, 512, 384, outputs[3])
        t = (frames + 1) // 2
        x = self.op(6, x, t, 512, 2, self.w["encoder.downsample_output.bias"], frames)
        return self.linear(x, t, "joiner.encoder_proj"), t

    def predict(self, ids):
        y = self.op(
            13,
            0,
            1,
            512,
            self.w["decoder.conv.weight"],
            self.w["decoder.embedding.weight"],
            *ids[-2:],
        )
        return self.linear(y, 1, "joiner.decoder_proj")

    def decode(self, features, lang, bias):
        if (
            features.ndim != 2
            or features.shape[1] != 80
            or not 7 <= len(features) <= 1024
        ):
            raise ValueError("Unsupported TinyASR window")
        if not 0 <= lang < (1 if self.zap else 4):
            raise ValueError("Unsupported TinyASR language")
        enc, t = self.encode(features, lang)
        self.token_frames = []
        ids = [0] * 6
        scratch = self.top
        pred = self.predict(ids)
        i = run = 0
        while i < t:
            y = self.op(14, pred, 1, 512, enc + i * 512)
            if self.zap:
                duration = self.linear(y, 1, "joiner.duration_linear")
                self.op(30, duration, 1, 5)
            # Keep the vocabulary scores on device. The host supplies only
            # dictionary bonuses and reads the winner and five duration logits.
            self.io[500000:501056] = 0
            for token, boost in bias(ids):
                self.io[500000 + token] = boost
            logits = self.op(
                15,
                y,
                1,
                1056,
                lang,
                self.w["joiner.output_linear.bias"],
                self.w["joiner.output_linear.weight"],
            )
            self.dispatch(self.best, (1, 1, 1), logits)
            self.dev.barrier(self.cmd, vk.SHADER, vk.HOST_READ)
            self.flush()
            token = int(self.io[0])
            if token:
                self.token_frames.append(i)
                ids.append(token if token < 32 else token + lang * 1024)
                self.top = scratch
                pred = self.predict(ids)
            step = int(not token)
            if self.zap:
                step += int(self.io[1 + step : 6].argmax())
            run = 0 if step else run + 1
            if run >= (5 if self.zap else 3):
                step, run = 1, 0
            i += step
        return ids[6:]


def angular_basis(t):
    freq = np.pi * (np.geomspace(0.001, 1.001, 64) - 0.001)
    left = np.diff(freq, prepend=-freq[1])
    right = np.diff(freq, append=2 * freq[-1] - freq[-2])
    dt = np.arange(1 - t, t)[:, None]
    phase = np.exp(1j * dt * freq)
    basis = phase * (
        (1 - np.exp(-1j * dt * right)) / right + (1 - np.exp(1j * dt * left)) / left
    )
    basis /= np.maximum(1, dt**2) * (left + right) * 0.5
    basis[t - 1] = 1
    return np.concatenate([basis.real, basis.imag], axis=1)


class ZapGraph(Graph):
    zap = True

    def rms(self, x, t, d, p):
        return self.op(19, x, t, d, self.w[p + ".scale"], self.w[p + ".eps"])

    def zap_layer(self, x, t, d, p, pos, conv):
        w = self.w

        def ff(src, name):
            y = self.linear(src, t, p + name + ".in_proj", act=3)
            return self.linear(y, t, p + name + ".out_proj", src)

        orig = x
        x = ff(x, "feed_forward1")
        q = p + "self_attn."
        y = self.rms(orig, t, d, q + "in_norm")
        y = self.linear(y, t, q + "qkp_in_proj")
        rel = self.linear(pos, 2 * t - 1, q + "rel_pos")
        att = self.op(20, y, t * 4, t, rel)
        att = self.op(9, att, t * 4, t)
        y = self.linear(x, t, q + "vg_in_proj")
        y = self.op(21, y, t, 256, att, w[q + "weighted_mean.weights"])
        x = self.linear(y, t, q + "out_proj", x)
        if conv:
            q = p + "conv_module."
            y = self.linear(self.op(22, x, t, d), t, q + "in_proj")
            y = self.op(
                23,
                y,
                t,
                d,
                w[q + "depthwise_conv.weight"],
                w[q + "weighted_mean.weights"],
            )
            x = self.linear(y, t, q + "out_proj", x)
            x = ff(x, "feed_forward2")
        y = self.op(25, x, t, d, orig)
        ms = self.op(31, y, t, 1, d)
        return self.op(
            24,
            y,
            t,
            d,
            ms,
            *[
                w[p + "norm." + k]
                for k in ("ballast_frames", "ballast_rms", "scale", "offset")
            ],
        )

    def encode(self, features, lang):
        self.top = self.used = 0
        embedded, frames = self.embed(features, lang)
        padded = (frames + 3) // 4 * 4
        self.top = 0
        full = self.alloc(padded * 256)
        self.retain(full, embedded, padded, 256)
        for i, (d, ds, layers) in enumerate(
            [(256, 1, 3), (384, 2, 4), (512, 4, 12), (384, 2, 4)]
        ):
            t = (frames + 3) // 4 * 4 // ds
            p = f"encoder.encoders.{i}."
            x = self.linear(full, t, p + "proj")
            scales = self.w[p + "residual_scales"]
            skip = self.op(17, x, t, d, scales, -1)
            x = self.op(17, x, t, d, self.w[p + "input_scale"], -1)
            pos = self.input(angular_basis(t))
            for layer in range(layers):
                mark = self.top
                y = self.zap_layer(x, t, d, p + f"layers.{layer}.", pos, i != 2)
                self.retain(x, y, t, d)
                self.retain(skip, self.op(17, x, t, d, scales + layer + 1, skip), t, d)
                self.top = mark
            full = self.op(18, skip, t, ds * 256, d, self.w[p + "proj.weight"], full)
        t = (frames + 1) // 2
        y = self.rms(full, t, 512, "encoder.out_norm")
        return self.linear(y, t, "joiner.encoder_proj"), t

    def predict(self, ids):
        w = self.w
        h = self.op(
            26,
            0,
            4,
            512,
            w["decoder.conv.weight"],
            w["decoder.embedding.weight"],
            *ids[-6:],
        )
        dw = self.op(
            27, h, 1, 512, w["decoder.conv2_dw.weight"], w["decoder.conv2_dw.bias"]
        )
        y = self.linear(dw, 1, "decoder.conv2_in")
        y = self.linear(self.op(28, y, 1, 256), 1, "decoder.conv2_out")
        y = self.op(29, y, 1, 512, h, w["decoder.conv2_gate.g"], w["lang_dec.weight"])
        return self.linear(y, 1, "joiner.decoder_proj")
