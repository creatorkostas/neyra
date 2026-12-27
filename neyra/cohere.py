"""Cohere Transcribe 2.0 Nano (4-bit) on Neyra's own Vulkan engine, without ONNX Runtime.

Preprocessing follows the Apache-2.0 CohereAsrFeatureExtractor in huggingface/transformers.
Model weights (Apache-2.0) download on first use and are not bundled; the
.onnx files are only read as weight containers, by cohere_gpu.
"""
import json
import logging
import os
import re
import threading
import wave
from pathlib import Path

import numpy as np

from .cohere_align import Aligner
from .voz import VULKAN, release_loader_memory

REPOSITORY = 'onnx-community/cohere-transcribe-2.0-nano-ONNX'
REVISION = '772ddbc4c50b683b944afd58dc48e1bbc9040797'
ENCODER = 'onnx/encoder_model_q4.onnx'
DECODER = 'onnx/decoder_model_merged_q4.onnx'
FILES = ('tokenizer.json', ENCODER, ENCODER + '_data', DECODER, DECODER + '_data',
         'alignment_tokenizer/tokenizer.json')

RATE = 16_000
CHUNK_SECONDS, SEARCH_SECONDS = 35, 5
PREFIX = ('▁', '<|startofcontext|>', '<|startoftranscript|>', '<|pnc|>', '<|verbatim|>', '<|unklang|>')
END = '<|endoftext|>'
MAX_TOKENS = 512
LANES = 4  # chunks the Vulkan decoder runs together; cohere_gpu has the same number


def model_directory(status):
    configured = os.environ.get('NEYRA_COHERE_MODEL_DIR')
    if configured:
        root = Path(configured).expanduser()
    else:
        from huggingface_hub import hf_hub_download
        from PySide6.QtCore import QStandardPaths
        root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)) / 'cohere' / REVISION
        for index, name in enumerate(FILES):
            if not (root / name).is_file():
                status('downloading', f'Cohere: downloading {Path(name).name} ({index + 1}/{len(FILES)})',
                       round(index / len(FILES) * 100))
                hf_hub_download(REPOSITORY, name, revision=REVISION, local_dir=root)
    if any(not (root / name).is_file() for name in FILES):
        raise RuntimeError(f'Incomplete Cohere model. {root} must contain: {", ".join(FILES)}.')
    return root


def mel_filters(bins=128, n_fft=512):
    """Slaney-scale, Slaney-normalized triangular filters, (bins, n_fft // 2 + 1)."""
    step = np.log(6.4) / 27  # linear below 1 kHz (mel 15), logarithmic above
    top = 15 + np.log(RATE / 2 / 1000) / step
    mels = np.linspace(0, top, bins + 2)
    edges = np.where(mels < 15, mels * 200 / 3, 1000 * np.exp(step * (mels - 15)))
    frequencies = np.linspace(0, RATE / 2, n_fft // 2 + 1)
    low, center, high = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    triangles = np.maximum(0, np.minimum((frequencies - low) / (center - low), (high - frequencies) / (high - center)))
    return (triangles * (2 / (high - low))).astype(np.float32)


MEL = mel_filters()
WINDOW = np.pad(np.hanning(400), 56).astype(np.float32)


def emphasize(samples):
    """Dither, so silence has no zero spectrum, then pre-emphasis."""
    samples = samples + 1e-5 * np.random.default_rng(len(samples)).standard_normal(len(samples), np.float32)
    samples[1:] -= 0.97 * samples[:-1]
    return samples


def split(samples):
    """Cut long audio at the quietest 100 ms in the last seconds of each chunk."""
    size, search, window = CHUNK_SECONDS * RATE, SEARCH_SECONDS * RATE, RATE // 10
    while len(samples) > size:
        energy = np.mean(samples[size - search:size - window].reshape(-1, window) ** 2, axis=1)
        cut = size - search + int(np.argmin(energy)) * window
        yield samples[:cut]
        samples = samples[cut:]
    yield samples


def detokenize(pieces):
    """SentencePiece pieces to text, joining <0xNN> byte fallbacks into characters."""
    data = bytearray()
    for piece in pieces:
        if re.fullmatch('<0x[0-9A-F]{2}>', piece):
            data.append(int(piece[3:5], 16))
        elif not (piece.startswith('<|') or piece in ('<unk>', '<pad>')):
            data += piece.replace('▁', ' ').encode()
    return data.decode('utf-8', 'replace').strip()


class CohereEngine:
    gpu = None
    provider = VULKAN

    def __init__(self, status=lambda *args: None, closed=None, device='auto'):
        self.closed = closed or threading.Event()
        device = (os.environ.get('NEYRA_VOZ_DEVICE') or device).strip().lower()
        if device not in ('auto', 'gpu', 'vulkan'):
            raise RuntimeError('Cohere runs only on a GPU with Vulkan. Set Model runtime to Automatic '
                               'or Vulkan, or use Voz.')
        root = model_directory(status)
        tokenizer = json.loads((root / 'tokenizer.json').read_text(encoding='utf-8'))
        ids = dict(tokenizer['model']['vocab'])
        ids.update({token['content']: token['id'] for token in tokenizer['added_tokens']})
        self.pieces = {index: piece for piece, index in ids.items()}
        self.prefix = [ids[piece] for piece in PREFIX]
        self.end = ids[END]
        self.directory = root
        self.aligner = None  # loaded by the first recording that asks for word times
        status('loading', 'Loading Cohere (Vulkan)...', -1)
        self.gpu = self._open()
        self._lock = threading.Lock()
        release_loader_memory()

    def _open(self):
        from .cohere_gpu import CohereGpu
        from .vulkan_compute import VulkanError
        try:
            return CohereGpu(self.directory)
        except VulkanError as error:
            raise RuntimeError(f'Cohere needs a GPU with Vulkan: {error}') from error

    def check(self):
        if self.closed.is_set():
            raise RuntimeError('Cohere is shutting down.')

    def _result(self, tokens, chunk, words, emissions, boundaries):
        text = detokenize(self.pieces[token] for token in tokens)
        if not words or not text:
            return text, []
        if self.aligner is None:
            self.aligner = Aligner(self.directory / 'alignment_tokenizer/tokenizer.json')
        return text, self.aligner.align(text, emissions, boundaries, len(chunk) // 160)

    def _run_batch(self, chunks, words):
        """Up to one chunk per decoder lane: encoded one after another, decoded together."""
        if self.gpu is None:
            self.gpu = self._open()
        for lane, chunk in enumerate(chunks):
            self.check()
            self.gpu.encode(emphasize(chunk), lane)
        decoded = self.gpu.decode(len(chunks), self.prefix, self.end, self.check)
        return [self._result(tokens, chunk, words, lambda classes: self.gpu.emissions(lane, classes),
                             lambda: self.gpu.boundaries(lane))
                for lane, (chunk, tokens) in enumerate(zip(chunks, decoded))]

    def _run(self, chunks, words):
        """(text, words) of each chunk in order, a few at a time."""
        for start in range(0, len(chunks), LANES):
            batch = chunks[start:start + LANES]
            try:
                results = self._run_batch(batch, words)
            except Exception:
                self.check()
                # For example the driver restarted: a fresh device gets the same audio once.
                logging.exception('The Cohere Vulkan engine failed; restarting it.')
                if self.gpu:
                    self.gpu.close()
                    self.gpu = None
                results = self._run_batch(batch, words)
            yield from results

    def transcribe(self, path, progress=lambda value: None, words=False):
        """``words`` adds each word's start and end in seconds, from the model's timing heads."""
        with self._lock, wave.open(str(path), 'rb') as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, RATE):
                raise ValueError('Cohere expects mono, signed 16-bit, 16 kHz WAV.')
            samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype(np.float32) / 32768
            chunks, offsets, at = [], [], 0
            for chunk in split(samples):
                # The model hallucinates on silence, and needs a few frames to subsample.
                if len(chunk) >= RATE // 10 and np.mean(chunk ** 2) > 1e-7:
                    chunks.append(chunk)
                    offsets.append(at / RATE)
                at += len(chunk)
            texts, timed, done, total = [], [], 0, max(1, sum(map(len, chunks)))
            for index, (text, found) in enumerate(self._run(chunks, words)):
                texts.append(text)
                offset = offsets[index]
                timed += [{'text': w['text'], 'start': offset + w['start'], 'end': offset + w['end']} for w in found]
                done += len(chunks[index])
                progress(done / total)
            joined = ' '.join(text for text in texts if text)
            # Japanese and Chinese are written without spaces between chunks.
            joined = re.sub(r'(?<=[\u3000-\u30ff\u4e00-\u9fff\uff00-\uff9f]) ', '', joined)
            return {'text': joined, 'words': timed, 'duration': len(samples) / RATE}

    def close(self):
        self.closed.set()
