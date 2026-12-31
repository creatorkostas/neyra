"""TinyASR streaming, native graph contracts and optional real-device coverage."""

import os
from pathlib import Path
import queue
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from neyra import tinyasr
from neyra.stt import Transcriber, WINDOW_SAMPLES
from neyra.tiny_gpu import SHADERS


class TinyTests(unittest.TestCase):
    def test_features_are_finite_on_silence(self):
        mel = tinyasr.features(np.zeros(16000, np.float32))
        self.assertEqual(mel.shape, (100, 80))
        self.assertTrue(np.isfinite(mel).all())

    def test_language_local_phrase_bias(self):
        tokens = ["<unused>"] * 2080
        tokens[1100:1102] = ["▁Ney", "ra"]
        boosts = tinyasr.context(tokens, 1, ["Neyra"])
        self.assertEqual(boosts([]), [(76, 1.1)])
        self.assertEqual(boosts([1100]), [(77, 2.4)])
        self.assertEqual(boosts([1100, 1101]), boosts([]))

    def test_cleanup_keeps_greek_and_punctuation(self):
        self.assertEqual(tinyasr.clean("▁καλημέρα▁σας ?", True), "Καλημέρα σας?")
        self.assertEqual(tinyasr.clean("▁καλημέρα", False), "καλημέρα")

    def test_preview_is_replaced_by_full_context(self):
        engine = tinyasr.TinyEngine.__new__(tinyasr.TinyEngine)
        engine.lang = 0
        engine.tokens = ["<reserved>"] * 1056
        engine.tokens[42:44] = ["▁draft", "▁finished"]
        engine.lock = threading.Lock()
        engine.cancelled = threading.Event()
        engine.graph = Mock()
        engine.graph.decode.side_effect = [[42], [43]]
        chunks = queue.Queue()
        for block in (
            np.ones(WINDOW_SAMPLES, np.float32),
            np.ones(3200, np.float32),
            None,
        ):
            chunks.put(block)
        partial = []
        self.assertEqual(engine.stream(chunks, [], partial.append), "Finished.")
        self.assertEqual(partial, ["draft"])
        self.assertEqual(len(engine.graph.decode.call_args.args[0]), 532)

    def test_transcript_queue_uses_final_frame_offsets_and_stops_on_cancel(self):
        chunks = tinyasr.TranscriptQueue()
        chunks.commit(Mock(word_frames=[4, 12]), 16000, "hello world")
        chunks.commit(Mock(word_frames=[6]), 16000, "γειά")
        self.assertEqual(chunks.starts, [0, 5120, 17280])
        chunks.put(np.ones(320, np.float32))
        chunks.cancelled = True
        self.assertIsNone(chunks.get())
        self.assertFalse(chunks.pcm)

    def test_worker_routes_selected_language_and_hints(self):
        worker = Transcriber()
        chunks = queue.Queue()
        with patch("neyra.tinyasr.TinyEngine") as create:
            create.return_value.stream.return_value = "Done."
            worker.run(chunks, keywords=["Neyra"], model="tiny_el")
            worker.thread.join(3)
            self.assertFalse(worker.thread.is_alive())
            self.assertEqual(create.call_args.args[0], "tiny_el")
            self.assertEqual(
                create.return_value.stream.call_args.args[:2], (chunks, ["Neyra"])
            )
            with self.assertRaises(ValueError):
                worker.run(chunks, model="tiny_el", meeting_options={})
            worker.close()

    def test_auto_rechecks_uncertain_language_and_ignores_silence(self):
        engine = tinyasr.AutoEngine.__new__(tinyasr.AutoEngine)
        engine.codes = ("el", "en")
        engine.lock = threading.Lock()
        engine.cancelled = threading.Event()
        engine.detector = Mock()
        engine.detector.scores.side_effect = [
            {"en": 1, "el": 1.1, "es": 8},
            {"en": 3, "el": 1},
            {"en": 1, "el": 5},
        ]
        self.assertEqual(engine.detect(np.zeros(48000), "en"), "en")
        engine.detector.scores.assert_not_called()
        self.assertEqual(engine.detect(np.ones(48000), "en"), "en")
        self.assertEqual(engine.detect(np.ones(48000), "en"), "el")

    def test_bilingual_boundary_does_not_require_low_energy(self):
        engine = tinyasr.AutoEngine.__new__(tinyasr.AutoEngine)
        engine.lock = threading.Lock()
        engine.cancelled = threading.Event()
        engine.detector = Mock()
        # Constant power across the switch. Only the language scores change.
        engine.detector.scores.side_effect = lambda block: {
            "el": float(block.mean() * 5),
            "en": 0,
        }
        for source, target, sign in [("el", "en", 1), ("en", "el", -1)]:
            audio = sign * np.r_[np.ones(12800), -np.ones(9600)]
            language, cut = engine.bilingual_switch(audio, source)
            self.assertEqual(language, target)
            self.assertLessEqual(abs(cut - 12800), 1280)
            self.assertEqual(
                engine.bilingual_switch(audio[:12800], source), (source, 0)
            )

    def test_auto_failed_load_releases_previous_models(self):
        with (
            patch.object(tinyasr, "files"),
            patch("neyra.tiny_lid.Detector") as detector,
            patch.object(tinyasr, "TinyEngine") as create,
        ):
            first = Mock()
            create.side_effect = [first, RuntimeError("out of memory")]
            with self.assertRaisesRegex(RuntimeError, "out of memory"):
                tinyasr.AutoEngine("tiny_auto_el_en", Mock(), threading.Event())
            detector.return_value.dev.close.assert_called_once()
            first.close.assert_called_once()

    @unittest.skipUnless(
        os.getenv("NEYRA_TINY_TEST_DIR"), "Local TinyASR GPU fixtures required"
    )
    def test_live_language_switch_on_vulkan(self):
        root = Path(os.environ["NEYRA_TINY_TEST_DIR"])
        lid = root / "tinylid.bin.gz"
        if not lid.exists():
            self.skipTest("TinyLID fixture required")
        el = np.fromfile(root / "tiny_el.f32", "<f4")
        en = np.fromfile(root / "tiny_en.f32", "<f4")[:48000]
        with patch.object(
            tinyasr,
            "files",
            lambda pack, status: lid if pack == "lid" else root / (pack + ".tzf.gz"),
        ):
            engine = tinyasr.AutoEngine("tiny_auto_el_en", Mock(), threading.Event())
        try:
            self.assertLessEqual(engine.detector.weight_bytes, 5 << 20)
            self.assertLess(engine.detector.w["0.q.weight"], -1)
            for audio, expected in [
                # Trim all three clips inside speech, without interstitial silence.
                (
                    np.concatenate([en[:14400], el[20640:40160], en[6400:28640]]),
                    ["review", "ουράνιο", "release"],
                ),
                (np.concatenate([el, en, el]), ["ουράνιο", "review", "ουράνιο"]),
                (
                    np.concatenate([en, np.zeros(4800), el, np.zeros(4800), en]),
                    ["review", "ουράνιο", "review"],
                ),
            ]:
                chunks = queue.Queue()
                for start in range(0, len(audio), 320):
                    chunks.put(audio[start : start + 320])
                chunks.put(None)
                partial = []
                final = engine.stream(chunks, [], partial.append)
                for text in (partial[-1], final):
                    if expected[-1] == "release":
                        self.assertNotIn(".", text.rstrip("."))
                    remaining = text.lower()
                    for word in expected:
                        self.assertIn(word, remaining)
                        remaining = remaining.split(word, 1)[1]
        finally:
            engine.close()

    def test_downloads_only_packed_runtime_files(self):
        import tempfile

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(tinyasr, "cache_root", return_value=Path(directory)),
            patch("huggingface_hub.hf_hub_download") as download,
        ):
            for pack in ("en-es-it-pt", "el", "lid"):
                tinyasr.files(pack, Mock())
            self.assertEqual(
                [call.args[1] for call in download.call_args_list],
                [
                    "models/en-es-it-pt.tzf.gz",
                    "models/el.tzf.gz",
                    "models/tinylid.bin.gz",
                ],
            )
            for call in download.call_args_list:
                self.assertEqual(call.kwargs["revision"], tinyasr.REVISION)

    def test_packed_codes_and_half_scales_are_preserved(self):
        import struct
        from neyra.tiny_tzf import packed_tensor

        codes = bytes(range(64))
        scales = struct.pack("<ee", 0.5, 0.25)
        block = packed_tensor(4, 64, True, codes, scales)
        self.assertEqual(struct.unpack_from("<3I", block), (4, 64, 0x80000010))
        self.assertEqual(block[12:], codes + scales)

    @unittest.skipUnless(
        os.getenv("NEYRA_TINY_TEST_DIR"), "Local TinyASR GPU fixtures required"
    )
    def test_vulkan_packed_matrix_math(self):
        import struct
        from neyra.tiny_gpu import Graph, vk
        from neyra.tiny_tzf import packed_tensor

        class SmallGraph(Graph):
            workspace = 4096

            def load_weights(self, path, digest, cancelled):
                # 3 rows with 48 real and 16 padding columns per row.
                q4 = packed_tensor(
                    4,
                    64,
                    True,
                    bytes([0xF0] * 32) * 3,
                    struct.pack("<3e", 0.5, 0.25, 1),
                )
                q8 = packed_tensor(
                    8,
                    48,
                    False,
                    bytes([0x80, 0x7F] * 24) * 3,
                    struct.pack("<3f", 1, 0.25, 0.5),
                )
                self.w = {"q4.weight": -2, "q8.weight": -2 - len(q4) // 4}
                self.shape = {key: (3, 48) for key in self.w}
                self.stride["q4.weight"] = 64
                return self.upload(len(q4) + len(q8), [q4, q8], cancelled)

        graph = SmallGraph(None, None, threading.Event())
        try:
            for name, expected in [("q4", [-12, -6, -24]), ("q8", [-24, -6, -12])]:
                graph.top = graph.used = 0
                x = graph.input(np.ones((1, 48), np.float32))
                result = graph.linear(x, 1, name)
                graph.op(30, result, 1, 3)
                graph.dev.barrier(graph.cmd, vk.SHADER, vk.HOST_READ)
                graph.flush()
                np.testing.assert_array_equal(graph.io[1:4], expected)
        finally:
            graph.dev.close()

    def test_compiled_shaders(self):
        for name in ("best", "linear", "ops"):
            binary = (SHADERS / f"{name}.spv").read_bytes()
            self.assertEqual(binary[:4], b"\x03\x02\x23\x07")

    @unittest.skipUnless(
        os.getenv("NEYRA_TINY_TEST_DIR"), "Local TinyASR GPU fixtures required"
    )
    def test_real_vulkan_transcripts(self):
        root = Path(os.environ["NEYRA_TINY_TEST_DIR"])
        for model, expected in [
            ("tiny_en", "review the release"),
            ("tiny_el", "ουράνιο τόξο"),
        ]:
            with patch.object(
                tinyasr, "files", lambda pack, status: root / (pack + ".tzf.gz")
            ):
                engine = tinyasr.TinyEngine(model, Mock(), threading.Event())
            try:
                self.assertLessEqual(engine.graph.weight_bytes, 39 << 20)
                self.assertLess(engine.graph.w["joiner.output_linear.weight"], -1)
                self.assertGreater(len(engine.graph.stride), 150)
                chunks = queue.Queue()
                audio = np.fromfile(root / (model + ".f32"), dtype="<f4")
                for start in range(0, len(audio), 320):
                    chunks.put(audio[start : start + 320])
                chunks.put(None)
                partial = []
                self.assertIn(
                    expected, engine.stream(chunks, [], partial.append).lower()
                )
                self.assertTrue(partial)
            finally:
                engine.close()
