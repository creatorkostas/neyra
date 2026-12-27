import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from neyra import cohere_align
from neyra.cohere import RATE, detokenize, split
from neyra.stt import Transcriber


class CohereAudioTests(unittest.TestCase):
    def test_long_audio_is_cut_in_a_pause_without_losing_samples(self):
        samples = np.ones(50 * RATE, np.float32)
        samples[32 * RATE:32 * RATE + RATE // 2] = 0
        chunks = list(split(samples))
        self.assertEqual([len(chunk) for chunk in chunks], [32 * RATE, 18 * RATE])

    def test_byte_fallbacks_join_and_control_tokens_are_dropped(self):
        pieces = ["<|en|>", "▁Hi", "▁", "<0xCE>", "<0xB1>", "<pad>"]
        self.assertEqual(detokenize(pieces), "Hi α")


class ModelSwitchTests(unittest.TestCase):
    def test_only_the_engine_in_use_stays_loaded(self):
        worker = Transcriber()
        self.addCleanup(worker.close)
        engines = []

        def engine(text):
            def load(status, closed, device):
                engines.append(Mock(provider=None, close=Mock(), transcribe=Mock(return_value={"text": text})))
                return engines[-1]
            return load

        chunks = queue.Queue()
        chunks.put(np.ones(160, np.float32))
        chunks.put(None)
        with patch("neyra.voz.VozEngine", side_effect=engine("voz")), \
                patch("neyra.cohere.CohereEngine", side_effect=engine("cohere")):
            worker._start_voz()
            self.assertEqual(worker._run_voz(chunks, model="cohere"), "cohere")
        engines[0].close.assert_called_once()
        self.assertIs(worker._voz_engine, engines[1])


class AlignmentTests(unittest.TestCase):
    def test_words_get_the_frames_where_their_letters_are_heard(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tokenizer.json'
            vocabulary = {'h': 0, 'i': 1, 'o': 2, '▁': 3, '▁h': 4}
            path.write_text(json.dumps({'model': {'vocab': vocabulary, 'merges': [['▁', 'h']]}}), encoding='utf-8')
            aligner = cohere_align.Aligner(path)
        self.assertEqual(aligner.labels('Hi!'), [4, 1])

        def emissions(classes):
            heard = [3, 4, 4, 1, 3, 3, 2, 2, 3, 3]  # blank, "hi", blank, "o", blank
            return np.log(np.array([[.97 if c == label else .01 for c in classes] for label in heard]))

        def boundaries():
            logits = np.full((80, 2), -8.0)
            logits[[10, 49], [0, 0]] = logits[[31, 63], [1, 1]] = 8
            return logits

        words = aligner.align('— Hi, o', emissions, boundaries, 80)
        self.assertEqual([w['text'] for w in words], ['— Hi,', 'o'])
        self.assertEqual([(round(w['start'], 2), round(w['end'], 2)) for w in words], [(.1, .31), (.49, .63)])


if __name__ == "__main__":
    unittest.main()
