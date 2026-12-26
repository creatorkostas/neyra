"""Vulkan encoder: selection, fallback, weight lookup, and (with a model and a GPU) accuracy."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import onnx
from onnx import helper, numpy_helper

from neyra import voz, voz_gpu, vulkan_compute
from neyra.voz import VULKAN, VozEngine, use_vulkan

MODEL = os.environ.get('NEYRA_VOZ_MODEL_DIR', '')


class SelectionTests(unittest.TestCase):
    def test_automatic_only_on_windows(self):
        self.assertTrue(use_vulkan('win32', '', 'auto'))
        self.assertTrue(use_vulkan('win32', '', 'gpu'))
        self.assertFalse(use_vulkan('linux', '', 'auto'))
        self.assertFalse(use_vulkan('darwin', '', 'gpu'))

    def test_explicit_settings_win(self):
        self.assertTrue(use_vulkan('linux', '', 'vulkan'))
        self.assertFalse(use_vulkan('win32', '', 'cpu'))
        self.assertFalse(use_vulkan('win32', '', 'webgpu'))
        self.assertFalse(use_vulkan('win32', 'WebGpuExecutionProvider', 'auto'))
        self.assertEqual(voz.select_provider(['WebGpuExecutionProvider'], 'win32', '', 'vulkan'), 'WebGpuExecutionProvider')


class RuntimeFallbackTests(unittest.TestCase):
    def test_a_gpu_failure_moves_the_same_audio_to_onnx_runtime(self):
        engine = object.__new__(VozEngine)
        engine.config = dict(hop_length=160, n_rows=1503, n_samples=240000, n_fft=512, n_padded_samples=240480,
                             valid_frames=1500, enc_frames=188, preemph=.97)
        engine.closed, engine.device, engine.provider = threading.Event(), 'auto', VULKAN
        engine.sessions = {'decoder': 'decoder'}
        engine.gpu = gpu = Mock()
        gpu.run.side_effect = vulkan_compute.VulkanError('vkWaitForFences failed with VkResult -4.')
        engine._open_sessions = Mock(return_value={'mel': 'mel', 'encoder': 'encoder'})
        engine.run = Mock(side_effect=lambda name, values: [np.full((1, 2, 1, 188), 7, np.float32)])
        with self.assertLogs(level='ERROR'):
            encoded = engine.encode_many([np.zeros(16000, np.float32)])
        self.assertEqual(encoded[0][0][0, 0], 7)
        gpu.close.assert_called_once()
        engine._open_sessions.assert_called_once_with(('mel', 'encoder'))
        self.assertEqual(set(engine.sessions), {'mel', 'encoder', 'decoder'})
        self.assertNotEqual(engine.provider, VULKAN)
        engine.encode_many([np.zeros(16000, np.float32)])
        gpu.run.assert_called_once()

    def test_other_model_files_are_refused_before_touching_the_gpu(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(vulkan_compute, 'Device') as device:
            for name in ('encoder.onnx', 'mel.onnx', 'encoder.weights'):
                (Path(folder) / name).write_bytes(b'other')
            with self.assertRaises(ValueError):
                voz_gpu.VozGpu(folder)
            device.assert_not_called()


class WeightTests(unittest.TestCase):
    def test_inline_tensors_are_found_by_exact_name(self):
        values = {'layer.1.bias': np.arange(300, dtype=np.float16), 'layer.1.bias.long': np.ones(2, np.float16)}
        graph = helper.make_graph([], 'g', [], [], [numpy_helper.from_array(v, k) for k, v in reversed(values.items())])
        data = helper.make_model(graph).SerializeToString()
        for name, expected in values.items():
            np.testing.assert_array_equal(voz_gpu.tensor(data, name), expected)

    def test_every_shader_is_compiled_and_packaged(self):
        sources = list(voz_gpu.SHADERS.glob('*.comp'))
        self.assertTrue(sources)
        for source in sources:
            self.assertEqual(source.with_suffix('.spv').read_bytes()[:4], b'\x03\x02\x23\x07')

    def test_shader_directory_in_bundle(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'neyra').touch()
            shaders = root / 'assets' / 'voz_shaders'
            shaders.mkdir(parents=True)
            self.assertEqual(voz_gpu.shader_directory(root / 'neyra' / 'voz_gpu.py'), shaders)

    @unittest.skipUnless(MODEL, 'needs NEYRA_VOZ_MODEL_DIR')
    def test_matrix_offsets_match_the_graph(self):
        graph = onnx.load(str(Path(MODEL) / 'encoder.onnx'), load_external_data=False).graph
        stored = sorted(int(next(e.value for e in t.external_data if e.key == 'offset'))
                        for t in graph.initializer if t.data_location == 1)
        self.assertEqual(sorted(voz_gpu.layout().values()), stored)


@unittest.skipUnless(MODEL, 'needs NEYRA_VOZ_MODEL_DIR')
class AccuracyTests(unittest.TestCase):
    def test_encoder_matches_onnx_runtime_on_the_cpu(self):
        import json
        import onnxruntime
        try:
            gpu = voz_gpu.VozGpu(MODEL, any_gpu=True)
        except vulkan_compute.VulkanError as error:
            self.skipTest(str(error))
        config = json.loads((Path(MODEL) / 'meta.json').read_text(encoding='utf-8'))
        t = np.arange(240000) / 16000
        tone = (.2 * np.sin(2 * np.pi * (200 + 80 * np.sin(5 * t)) * t) * (np.sin(9 * t) > 0)).astype(np.float32)
        framed = [voz.frame_audio(audio, config) for audio in (tone, tone[:50000])]
        rows, mask, bias = (np.concatenate([item[n] for item in framed]) for n in range(3))
        sessions = [onnxruntime.InferenceSession(str(Path(MODEL) / name), providers=['CPUExecutionProvider'])
                    for name in ('mel.onnx', 'encoder.onnx')]
        mel = sessions[0].run(None, {'audio_rows': rows, 'mel_mask': mask})[0]
        expected = sessions[1].run(None, {'mel': mel, 'key_bias': bias})[0]
        for batch in (1, 2):
            actual = gpu.run(rows[:batch], mask[:batch], bias[:batch])
            error = np.sqrt(np.mean((actual - expected[:batch]) ** 2) / np.mean(expected[:batch] ** 2))
            self.assertLess(error, .02)
        gpu.close()


if __name__ == '__main__':
    unittest.main()
