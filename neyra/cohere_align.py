"""Word times for a Cohere transcript, from the model's word and boundary heads.

A NumPy port of the Apache-2.0 alignment in huggingface/transformers
(processing_cohere_asr_v2): CTC forced alignment on 80 ms frames, then each
word's start and end are placed on 10 ms frames.
"""
import json
import math
import re
import unicodedata

import numpy as np

HOP = 0.01  # seconds per spectrogram frame
SUBSAMPLING = 8
BLANK_PIECE = '▁'
WINDOW, PENALTY, MIN_DURATION = 48, 0.05, 6


def normalize(word):
    """The alignment tokenizer's normalizer: what the word head was trained to spell."""
    word = unicodedata.normalize('NFKC', unicodedata.normalize('NFKC', word).casefold()).lower()
    word = word.replace('\u0390', '\u03b9\u0308\u0301').replace('\u03b0', '\u03c5\u0308\u0301')
    word = re.sub(r'(?<=\d)\u066b(?=\d)', '.', word)
    kept = []
    for index, char in enumerate(word):
        decimal_point = (char == '.' and 0 < index < len(word) - 1
                         and unicodedata.category(word[index - 1]) in ('Nd', 'No')
                         and unicodedata.category(word[index + 1]) in ('Nd', 'No'))
        if decimal_point or (char != '.' and not char.isspace() and unicodedata.category(char)[0] not in 'CPS'):
            kept.append(char)
    return ''.join(kept)


def is_cjk(char):
    return '぀' <= char <= 'ヿ' or '㐀' <= char <= '鿿' or '豈' <= char <= '﫿' or 'ｦ' <= char <= 'ﾟ'


def split_words(text):
    """Words as written; Chinese and Japanese, which have no spaces, by character."""
    letters = [char for char in text if unicodedata.category(char).startswith('L')]
    if 2 * sum(map(is_cjk, letters)) <= len(letters):
        return text.split()
    return re.findall(r'[A-Za-z0-9]+[^\w\s]*|\S[^\w\s]*', text)


class Aligner:
    def __init__(self, tokenizer_path):
        model = json.loads(tokenizer_path.read_text(encoding='utf-8'))['model']
        self.vocabulary = model['vocab']
        self.ranks = {tuple(pair) if isinstance(pair, list) else tuple(pair.split(' ')): rank
                      for rank, pair in enumerate(model['merges'])}
        self.blank = self.vocabulary[BLANK_PIECE]

    def labels(self, word):
        """BPE classes of one word, without the word start mark, which is the CTC blank."""
        pieces = [BLANK_PIECE]
        for char in normalize(word):
            pieces += [char] if char in self.vocabulary else [f'<0x{byte:02X}>' for byte in char.encode()]
        while len(pieces) > 1:
            rank, index = min((self.ranks.get(pair, math.inf), index)
                              for index, pair in enumerate(zip(pieces, pieces[1:])))
            if rank == math.inf:
                break
            pieces[index:index + 2] = [pieces[index] + pieces[index + 1]]
        return [self.vocabulary[piece] for piece in pieces if piece != BLANK_PIECE and piece in self.vocabulary]

    def align(self, text, emissions, boundaries, frames):
        """``[{'text', 'start', 'end'}]`` in seconds from the start of one chunk of ``frames`` mel frames.

        ``emissions(classes)`` gives the word head's log probabilities
        [encoder frames, len(classes)]; ``boundaries()`` the start and end logits
        [mel frames, 2].
        """
        words = []  # [text, labels]; punctuation on its own joins a neighbour
        leading = ''
        for word in split_words(text):
            labels = self.labels(word)
            if labels:
                words.append([leading + word, labels])
                leading = ''
            elif words:
                words[-1][0] += ' ' + word
            else:
                leading += word + ' '
        if not words:
            return []
        labels = [label for _, word_labels in words for label in word_labels]
        steps = -(-frames // SUBSAMPLING)
        repeats = sum(a == b for a, b in zip(labels, labels[1:]))
        split = next((parts for parts in (1, 2) if steps * parts >= len(labels) + repeats), None)
        classes = sorted({self.blank, *labels})
        if split is None or len(classes) > 512:
            # shortcut: more text than the audio can hold (hallucinated) is spread evenly, not aligned.
            each = frames * HOP / len(words)
            return [{'text': word, 'start': i * each, 'end': (i + 1) * each} for i, (word, _) in enumerate(words)]
        column = {label: index for index, label in enumerate(classes)}
        log_probs = np.repeat(emissions(classes)[:steps], split, axis=0)
        spans = forced_align(log_probs, [column[label] for label in labels], column[self.blank])
        step = SUBSAMPLING // split
        anchors, at = [], 0
        for _, word_labels in words:
            anchors.append((spans[at][0] * step, spans[at + len(word_labels) - 1][1] * step))
            at += len(word_labels)
        scores = -np.logaddexp(0, -boundaries()[:frames].astype(np.float64))
        scores = np.concatenate([scores, scores[-1:]])
        placed = place_boundaries(scores[:, 0], scores[:, 1], anchors)
        if placed is None:  # very fast speech: keep the word head's times
            placed = [(start, min(end, frames)) for start, end in anchors]
        return [{'text': word, 'start': start * HOP, 'end': end * HOP}
                for (word, _), (start, end) in zip(words, placed)]


def forced_align(log_probs, labels, blank):
    """The best CTC path: each label's ``(first frame, end frame)``. Needs enough frames."""
    states = np.full(2 * len(labels) + 1, blank)
    states[1::2] = labels
    emit = log_probs[:, states]
    # A blank may be skipped between two different labels.
    skippable = np.zeros(len(states), bool)
    skippable[3::2] = states[3::2] != states[1:-2:2]
    score = np.full(len(states), -np.inf)
    score[:2] = emit[0, :2]
    moves = np.zeros(emit.shape, np.int8)
    for t in range(1, len(emit)):
        from_previous = np.concatenate([[-np.inf], score[:-1]])
        from_label = np.where(skippable, np.concatenate([[-np.inf, -np.inf], score[:-2]]), -np.inf)
        choices = np.stack([score, from_previous, from_label])
        moves[t] = choices.argmax(0)
        score = choices.max(0) + emit[t]
    state = len(states) - 1 - int(score[-2] > score[-1])
    spans = [None] * len(labels)
    for t in range(len(emit) - 1, -1, -1):
        if state % 2:
            label = state // 2
            spans[label] = (t, spans[label][1] if spans[label] else t + 1)
        state -= int(moves[t, state])
    return spans


def place_boundaries(start_scores, end_scores, anchors):
    """``start_1 < end_1 <= start_2 < ...`` near the anchors with the best scores, or None."""
    unreachable = -1e18
    previous_start = previous_values = previous_best = previous_best_index = None
    backpointers = []
    for boundary in range(2 * len(anchors)):
        anchor = anchors[boundary // 2][boundary % 2]
        low = int(max(0, math.floor(anchor - WINDOW)))
        high = int(min(len(start_scores) - 1, math.ceil(anchor + WINDOW)))
        if low > high:
            return None
        positions = np.arange(low, high + 1)
        scores = (end_scores if boundary % 2 else start_scores)[low:high + 1] - PENALTY * np.abs(positions - anchor)
        if previous_values is None:
            values = scores
            backpointers.append(None)
        else:
            gap = MIN_DURATION if boundary % 2 else 0
            latest = np.minimum(positions - gap, previous_start + len(previous_values) - 1) - previous_start
            reachable = latest >= 0
            latest = np.clip(latest, 0, None)
            values = np.where(reachable, previous_best[latest], unreachable)
            values = np.where(values > unreachable / 2, scores + values, unreachable)
            backpointers.append((previous_start, np.where(reachable, previous_best_index[latest], 0)))
        if values.max() < unreachable / 2:
            return None
        previous_start, previous_values = low, values
        previous_best = np.maximum.accumulate(values)
        previous_best_index = np.maximum.accumulate(np.where(values >= previous_best, np.arange(len(values)), 0))
    position = previous_start + int(np.argmax(previous_values))
    path = [position]
    window_start = previous_start
    for boundary in range(2 * len(anchors) - 1, 0, -1):
        start, index = backpointers[boundary]
        position = start + int(index[position - window_start])
        window_start = start
        path.append(position)
    path.reverse()
    return list(zip(path[::2], path[1::2]))
