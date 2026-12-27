"""Cohere Vulkan engine: fallback, graph reading, packaging, and (with a model and a GPU) accuracy."""
import os
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from onnx import helper, numpy_helper

from neyra import cohere_gpu, vulkan_compute
from neyra.cohere import MEL, RATE, WINDOW, CohereEngine, detokenize, emphasize

MODEL = os.environ.get('NEYRA_COHERE_MODEL_DIR', '')


def features(samples):
    """The log-mel input of the ONNX reference; the engine computes its own on the GPU."""
    samples = emphasize(samples)
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(samples, 256), 512)[::160][:len(samples) // 160]
    mel = np.log(np.abs(np.fft.rfft(frames * WINDOW)).astype(np.float32) ** 2 @ MEL.T + 2 ** -24)
    return (mel - mel.mean(0)) / (mel.std(0, ddof=1) + 1e-5)


def onnx_tokens(decoder, engine, hidden):
    """Greedy reference decoding on ONNX Runtime."""
    past = {node.name: np.zeros((1, node.shape[1], 0, node.shape[3]), np.float32)
            for node in decoder.get_inputs()[2:]}
    names = [node.name for node in decoder.get_outputs()]
    tokens, feed = [], engine.prefix
    while len(engine.prefix) + len(tokens) < 512:
        values = dict(zip(names, decoder.run(None, {
            'input_ids': np.array([feed], np.int64), 'encoder_hidden_states': hidden, **past})))
        token = int(values['logits'][0, -1].argmax())
        if token == engine.end:
            break
        for name in past:
            if '.decoder.' in name or not past[name].shape[2]:
                past[name] = values[name.replace('past_key_values', 'present')]
        tokens.append(token)
        feed = [token]
    return tokens


class EngineTests(unittest.TestCase):
    def test_the_runtime_setting_cannot_move_cohere_off_the_gpu(self):
        for device in ('cpu', 'webgpu'):
            with patch.dict(os.environ, {'NEYRA_VOZ_DEVICE': device}), \
                    self.assertRaisesRegex(RuntimeError, 'only on a GPU'):
                CohereEngine()

    def test_a_gpu_failure_restarts_the_engine_for_the_same_audio(self):
        engine = object.__new__(CohereEngine)
        engine.closed, engine.prefix, engine.end, engine.pieces = threading.Event(), [0], 1, {}
        engine.gpu = broken = Mock()
        broken.decode.side_effect = vulkan_compute.VulkanError('vkWaitForFences failed with VkResult -4.')
        fresh = Mock(decode=Mock(side_effect=lambda lanes, *_: [[]] * lanes))
        engine._open = Mock(return_value=fresh)
        chunks = [np.zeros(RATE, np.float32)] * 5
        with self.assertLogs(level='ERROR'):
            self.assertEqual(list(engine._run(chunks, False)), [('', [])] * 5)
        broken.close.assert_called_once()
        engine._open.assert_called_once()

    def test_other_model_files_are_refused_before_touching_the_gpu(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(vulkan_compute, 'Device') as device:
            (Path(folder) / 'onnx').mkdir()
            for name in ('encoder_model_q4.onnx', 'encoder_model_q4.onnx_data'):
                (Path(folder) / 'onnx' / name).write_bytes(b'other')
            with self.assertRaises(ValueError):
                cohere_gpu.CohereGpu(folder)
            device.assert_not_called()


class WeightTests(unittest.TestCase):
    def test_graph_reader_finds_tensors_and_node_inputs(self):
        values = np.arange(300, dtype=np.float32)
        graph = helper.make_graph([helper.make_node('Add', ['x', 'bias'], ['sum'])], 'g', [], [],
                                  [numpy_helper.from_array(values, 'bias')])
        tensors, nodes = cohere_gpu.read_graph(helper.make_model(graph).SerializeToString())
        self.assertEqual(nodes['sum'], ['x', 'bias'])
        np.testing.assert_array_equal(np.frombuffer(tensors['bias']['raw'], '<f4'), values)

    def test_quantized_weights_are_grouped_by_four_outputs(self):
        outputs, blocks = 8, 3
        stored = np.arange(outputs * blocks * 4, dtype='<u4').reshape(outputs, blocks, 4)
        scales = np.arange(outputs * blocks, dtype='<f4').reshape(outputs, blocks)
        words, scale = cohere_gpu.quantized(stored.tobytes(), scales.tobytes(), outputs, blocks * 32)
        words = np.frombuffer(words, '<u4').reshape(outputs // 4, blocks, 4, 4)
        scale = np.frombuffer(scale, '<f4').reshape(outputs // 4, blocks, 4)
        self.assertEqual(words[1, 2, 3, 1], stored[5, 2, 3])
        self.assertEqual(scale[1, 2, 1], scales[5, 2])

    def test_every_shader_is_compiled(self):
        sources = list(cohere_gpu.SHADERS.glob('*.comp'))
        self.assertTrue(sources)
        for source in sources:
            self.assertEqual(source.with_suffix('.spv').read_bytes()[:4], b'\x03\x02\x23\x07')

    def test_shader_directory_in_bundle(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'neyra').touch()
            shaders = root / 'assets' / 'cohere_shaders'
            shaders.mkdir(parents=True)
            self.assertEqual(cohere_gpu.shader_directory(root / 'neyra' / 'cohere_gpu.py'), shaders)


@unittest.skipUnless(MODEL, 'needs NEYRA_COHERE_MODEL_DIR')
class AccuracyTests(unittest.TestCase):
    def test_encoder_matches_onnx_runtime_on_the_cpu(self):
        import onnxruntime
        try:
            gpu = cohere_gpu.CohereGpu(MODEL)
        except vulkan_compute.VulkanError as error:
            self.skipTest(str(error))
        self.addCleanup(gpu.close)
        t = np.arange(35 * RATE) / RATE
        tone = (.2 * np.sin(2 * np.pi * (200 + 80 * np.sin(5 * t)) * t) * (np.sin(9 * t) > 0)).astype(np.float32)
        session = onnxruntime.InferenceSession(str(Path(MODEL) / 'onnx/encoder_model_q4.onnx'),
                                               providers=['CPUExecutionProvider'])
        # Lengths around the rounding of the three halvings, then back to a short one.
        for samples in (1600, 16160, 57321, 35 * RATE, 1600):
            audio = tone[:samples]
            expected = session.run(['last_hidden_state'], {'input_features': features(audio)[None]})[0]
            actual = gpu.run(emphasize(audio))
            self.assertEqual(actual.shape, expected.shape)
            error = np.sqrt(np.mean((actual - expected) ** 2) / np.mean(expected ** 2))
            # This synthetic tone drifts with length in FP16 (3.8% at 35 s); speech stays near 0.2%.
            self.assertLess(error, .05 if samples > 10 * RATE else .02, samples)

    def test_text_and_word_times_match_onnx_runtime_on_the_cpu(self):
        wav = os.environ.get('NEYRA_COHERE_TEST_WAV', '')
        if not wav:
            self.skipTest('needs NEYRA_COHERE_TEST_WAV with speech')
        import onnxruntime
        try:
            engine = CohereEngine()
        except RuntimeError as error:
            self.skipTest(str(error))
        self.addCleanup(engine.gpu.close)
        with wave.open(wav) as audio:
            pcm = audio.readframes(30 * RATE)  # one chunk
        chunk = np.frombuffer(pcm, '<i2').astype(np.float32) / 32768
        (text, words), = engine._run([chunk], True)
        sessions = [onnxruntime.InferenceSession(str(Path(MODEL) / 'onnx' / name), providers=['CPUExecutionProvider'])
                    for name in ('encoder_model_q4.onnx', 'decoder_model_merged_q4.onnx')]
        hidden, heard, bounds = sessions[0].run(
            ['last_hidden_state', 'word_timestamp_logits', 'word_boundary_logits'],
            {'input_features': features(chunk)[None]})
        self.assertEqual(text, detokenize(engine.pieces[t] for t in onnx_tokens(sessions[1], engine, hidden)))
        expected = engine.aligner.align(text, lambda classes: heard[0][:, classes], lambda: bounds[0], len(chunk) // 160)
        self.assertEqual([w['text'] for w in words], [w['text'] for w in expected])
        for got, want in zip(words, expected):
            self.assertAlmostEqual(got['start'], want['start'], delta=.1)
            self.assertAlmostEqual(got['end'], want['end'], delta=.1)

if __name__ == '__main__':
    unittest.main()
