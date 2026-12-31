"""Streaming TZF3 / TZF7 reader for the pinned Telegram runtime packs."""

import math
import struct


def aligned(data):
    return data + bytes(-len(data) % 4)


def packed_tensor(bits, group, half, codes, scales):
    """Three-word GPU header, original integer codes, original group scales."""
    codes = aligned(codes)
    return (
        struct.pack("<3I", bits, group, len(codes) // 4 | (int(half) << 31))
        + codes
        + aligned(scales)
    )


def tensors(stream, graph):
    def number(n=4):
        raw = stream.read(n)
        if len(raw) != n:
            raise ValueError("Incomplete TinyASR pack")
        return int.from_bytes(raw, "little")

    def string():
        return stream.read(number(2)).decode()

    def payload(size):
        stream.read(-stream.tell() % 4)
        data = stream.read(size)
        if len(data) != size:
            raise ValueError("Incomplete TinyASR tensor")
        return data

    if stream.read(4) != (b"TZF7" if graph.zap else b"TZF3"):
        raise ValueError("Unexpected TinyASR runtime version")
    for _ in range(number()):
        string()
        number()
    for _ in range(number()):
        string()
        string()
    offset = 0
    for _ in range(number()):
        name = string()
        integer = number(1)
        shape = tuple(number() for _ in range(number(1)))
        graph.shape[name] = shape
        if integer:
            bits, group, half = number(1), number(), number(1)
            if bits not in (4, 8) or not group or half not in (0, 1):
                raise ValueError("Unsupported TinyASR quantization")
            stride = (math.prod(shape[1:]) + group - 1) // group * group
            count = stride * shape[0]
            codes = payload((count * bits + 7) // 8)
            scales = payload(count // group * (2 if half else 4))
            block = packed_tensor(bits, group, half, codes, scales)
            graph.stride[name] = stride
            # Nonnegative addresses denote floats. -1 is the absent tensor.
            graph.w[name] = -offset - 2
        else:
            block = payload(math.prod(shape) * 4)
            graph.w[name] = offset
        offset += len(block) // 4
        yield block
    graph.tokens = [string() for _ in range(number())]
    if stream.read(1) or len(graph.tokens) != (1056 if graph.zap else 4128):
        raise ValueError("Unexpected TinyASR vocabulary")
