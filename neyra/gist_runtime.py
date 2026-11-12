"""Python/LiteRT port of Desert Ant Core 4.0.0 Gist.

Adapted from Sources/Gist at revision
9ac125cc4b10696a7ae1d18723fb585b8c025ee1:
https://github.com/Desert-Ant-Labs/desert-ant-core
Copyright (c) 2026 Desert Ant Labs B.V.
SPDX-License-Identifier: LicenseRef-DAL-Source-Available-1.0
Terms: https://license.desertant.com/1.0
Attribution: Gist by Desert Ant Labs, https://desertant.com

The pinned model card, including its license and provenance notices, is retained
in the Hub cache. Its embedding/tokenizer derives from minishlab's
potion-multilingual-128M (MIT), distilled from BAAI/bge-m3 (MIT), using Model2Vec
(MIT). LiteRT is copyright Google LLC, Apache-2.0.

This reproduces the SDK's portable nmt_nfkc approximation, unigram Viterbi,
int8 embedding pooling, and CRC-32 n-grams. It retains the SDK's normalization
limits rather than substituting a different SentencePiece tokenizer. Unicode
library versions and inference kernels can affect cross-runtime numerical
parity. Call only in the inference worker; storage scales with text length.
"""

from functools import lru_cache
import json
from pathlib import Path
import re
import struct
import threading
import unicodedata
import zlib

import numpy as np


SDK_REVISION = "9ac125cc4b10696a7ae1d18723fb585b8c025ee1"
MODEL_ID = "gist"
MODEL_REPO = "desert-ant-labs/gist"
MODEL_TAG = "v2.2.0"
MODEL_REVISION = "c2f5d5a56f25c9d09d661101001826063d552722"
MODEL_FILES = ("gist.tflite", "gist_tokenizer.bin", "gist_embedding.i8",
               "gist_embedding.json", "gist_config.json", "taxonomy.json")
_LOCK = threading.Lock()
_CONTROL = set(range(0x01, 0x09)) | {0x0B, 0x7F, 0x8F, 0x9F} | set(range(0x0E, 0x20))
_SPACES = {0x09, 0x0A, 0x0C, 0x0D, 0xA0, 0x1680, 0x2028, 0x2029,
           0x202F, 0x205F, 0x2581, 0x3000, 0xFEFF, 0xFFFD} | set(range(0x2000, 0x2010))


def _nmt_normalize(text):
    pre = "".join(" " if ord(char) in _SPACES else char
                  for char in text if ord(char) not in _CONTROL)
    # The SDK preserves fullwidth tilde while applying NFKC to everything else.
    return "\uff5e".join(unicodedata.normalize("NFKC", part)
                         for part in pre.split("\uff5e"))


class _Tokenizer:
    def __init__(self, data):
        if len(data) < 21 or data[:4] != b"GSTK":
            raise ValueError("Gist tokenizer: invalid header.")
        self.unk_id, self.bos_id, self.eos_id, count = struct.unpack_from("<4i", data, 5)
        if count <= 0 or count > (len(data) - 21) // 6 or not 0 <= self.unk_id < count:
            raise ValueError("Gist tokenizer: invalid vocabulary size.")
        self.scores = np.frombuffer(data, dtype="<f4", count=count, offset=21)
        lengths = np.frombuffer(data, dtype="<u2", count=count, offset=21 + count * 4)
        offset = 21 + count * 6
        self.index = {}
        maximum = 1
        for token_id, length in enumerate(lengths):
            length = int(length)
            if offset + length > len(data):
                raise ValueError("Gist tokenizer: truncated vocabulary.")
            piece = data[offset:offset + length].decode("utf-8", errors="replace")
            offset += length
            # Swift String dictionary keys compare by canonical equivalence.
            self.index[unicodedata.normalize("NFC", piece)] = token_id
            maximum = max(maximum, len(piece))
        if offset != len(data) or not np.isfinite(self.scores).all():
            raise ValueError("Gist tokenizer: invalid vocabulary data.")
        self.max_len = min(maximum, 32)
        self.unk_penalty = float(self.scores.min()) - 10.0

    def encode(self, text):
        squeezed = " ".join(part for part in _nmt_normalize(text).split(" ") if part)
        normalized = "\u2581" + squeezed.replace(" ", "\u2581")
        count = len(normalized)
        best = [-1e18] * (count + 1)
        best[0] = 0.0
        back_pos = [-1] * (count + 1)
        back_id = [-1] * (count + 1)
        for end in range(1, count + 1):
            for start in range(max(0, end - self.max_len), end):
                piece = unicodedata.normalize("NFC", normalized[start:end])
                token_id = self.index.get(piece)
                if token_id is not None:
                    score = best[start] + float(self.scores[token_id])
                    if score > best[end]:
                        best[end], back_pos[end], back_id[end] = score, start, token_id
            candidate = best[end - 1] + self.unk_penalty
            if candidate > best[end]:
                best[end], back_pos[end], back_id[end] = candidate, end - 1, self.unk_id
        ids = []
        end = count
        while end > 0:
            ids.append(back_id[end])
            end = back_pos[end]
        return ids[::-1]


def _normalize(vector):
    # cumsum preserves the SDK's sequential float32 reduction, unlike sum's
    # pairwise reduction or BLAS dot products with different accumulation rules.
    norm = np.sqrt(np.cumsum(vector * vector, dtype=np.float32)[-1])
    if norm > 0:
        vector /= norm
    return vector


def _pool(ids, rows, scale, normalize):
    vector = np.zeros(rows.shape[1], dtype=np.float32)
    count = 0
    for token_id in ids:
        if 0 <= token_id < len(rows):
            vector += rows[token_id].astype(np.float32) * scale
            count += 1
    if count:
        vector /= np.float32(count)
    return _normalize(vector) if normalize else vector


def _ngrams(text, dim):
    words = re.findall("[a-z0-9']+", text.lower())
    vector = np.zeros(dim, dtype=np.float32)

    def add(gram):
        vector[zlib.crc32(gram.encode("utf-8")) % dim] += np.float32(1)

    for word in words:
        add(word)
    for first, second in zip(words, words[1:]):
        add(first + "_" + second)
    for word in words:
        bounded = "^" + word + "$"
        for width in (3, 4, 5):
            for start in range(len(bounded) - width + 1):
                add(bounded[start:start + width])
    return _normalize(vector)


@lru_cache(maxsize=2)
def _load(english):
    from ai_edge_litert.interpreter import Interpreter
    from huggingface_hub import hf_hub_download
    from . import model_usage

    prefix = "en/" if english else ""
    paths = {name: Path(hf_hub_download(MODEL_REPO, prefix + name, revision=MODEL_REVISION))
             for name in MODEL_FILES}
    hf_hub_download(MODEL_REPO, "README.md", revision=MODEL_REVISION)
    tokenizer = _Tokenizer(paths["gist_tokenizer.bin"].read_bytes())
    meta = json.loads(paths["gist_embedding.json"].read_text(encoding="utf-8"))
    config = json.loads(paths["gist_config.json"].read_text(encoding="utf-8"))
    taxonomy = json.loads(paths["taxonomy.json"].read_text(encoding="utf-8"))
    dim, vocab_size = meta["dim"], meta["vocab_size"]
    if (type(dim) is not int or dim <= 0 or type(vocab_size) is not int or vocab_size <= 0
            or type(config["ngram_dim"]) is not int or config["ngram_dim"] <= 0):
        raise ValueError("Gist model: invalid feature dimensions.")
    rows = np.frombuffer(paths["gist_embedding.i8"].read_bytes(), dtype=np.int8)
    if rows.size != vocab_size * dim:
        raise ValueError("Gist model: invalid embedding size.")
    scale = np.float32(meta["scale"])
    if not np.isfinite(scale) or not np.isfinite(config["threshold"]):
        raise ValueError("Gist model: invalid scale or threshold.")
    names = {topic["slug"]: topic["name"] for topic in taxonomy["topics"]}
    interpreter = Interpreter(model_path=str(paths["gist.tflite"]), num_threads=4)
    interpreter.allocate_tensors()
    signatures = interpreter.get_signature_list()
    if not signatures:
        raise ValueError("Gist model: missing TFLite signature.")
    runner = interpreter.get_signature_runner(next(iter(signatures)))
    model_usage.model_loaded(MODEL_ID, MODEL_TAG)
    return (tokenizer, rows.reshape(vocab_size, dim), scale, meta["normalize"],
            config, names, interpreter, runner)


def classify(text, language, progress=None) -> list[dict]:
    """Return up to three topics, always retaining the highest-scoring topic."""
    if not isinstance(text, str):
        raise TypeError("Gist text must be a string.")
    if progress:
        progress("Loading Gist topic model.")
    # Cached interpreters are not safe for simultaneous calls.
    with _LOCK:
        tokenizer, rows, scale, normalize, config, names, interpreter, runner = _load(language == "en")
        if progress:
            progress("Classifying topics with Gist.")
        semantic = _pool(tokenizer.encode(text), rows, scale, normalize)
        features = np.concatenate((semantic, _ngrams(text, config["ngram_dim"])))[None, :]
        probabilities = np.asarray(runner(features=features)["topic_probs"], dtype=np.float32).reshape(-1)
        slugs = config["slugs"]
        if len(probabilities) < len(slugs) or not np.isfinite(probabilities).all():
            raise RuntimeError("Gist returned invalid topic probabilities.")
        ranked = sorted(zip(slugs, map(float, probabilities)), key=lambda item: (-item[1], item[0]))
        return [{"slug": slug, "name": names.get(slug, slug), "score": score}
                for index, (slug, score) in enumerate(ranked[:3])
                if index == 0 or score >= config["threshold"]]
