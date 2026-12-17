"""Synthetic audio only: no native devices are opened by these tests."""
import queue
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np
import sounddevice as sd

from neyra import audio_runtime as runtime
from neyra.audio import Microphone, input_devices


class StreamLifetimeTests(unittest.TestCase):
    def test_refresh_waits_for_full_lifetime_and_close_failure_releases_lease(self):
        stream = Mock(closed=True)
        stream.close.side_effect = RuntimeError("close failed")
        with patch.object(runtime.sd, "_terminate") as terminate, patch.object(runtime.sd, "_initialize"):
            with self.assertRaisesRegex(RuntimeError, "close failed"):
                with runtime.stream_scope(lambda: stream) as actual:
                    self.assertIs(actual, stream)
                    self.assertFalse(runtime.refresh_devices())
                    terminate.assert_not_called()
            self.assertTrue(runtime.refresh_devices())
        stream.close.assert_called_once()

    def test_failed_initialize_is_retried_without_a_second_terminate(self):
        with patch.object(runtime.sd, "_terminate") as terminate, patch.object(
                runtime.sd, "_initialize", side_effect=[RuntimeError("init failed"), None]) as initialize:
            with self.assertRaisesRegex(RuntimeError, "init failed"):
                runtime.refresh_devices()
            self.assertFalse(runtime._backend_ready)
            self.assertTrue(runtime.refresh_devices())
            terminate.assert_called_once()
            self.assertEqual(initialize.call_count, 2)
            self.assertTrue(runtime._backend_ready)

    def test_stream_creation_reinitializes_or_refuses_before_factory(self):
        factory = Mock(return_value=Mock())
        with patch.object(runtime.sd, "_terminate") as terminate, patch.object(
                runtime.sd, "_initialize", side_effect=[RuntimeError("init failed"),
                                                      RuntimeError("still unavailable"), None]):
            with self.assertRaisesRegex(RuntimeError, "init failed"):
                runtime.refresh_devices()
            with self.assertRaisesRegex(RuntimeError, "still unavailable"):
                with runtime.stream_scope(factory):
                    pass
            factory.assert_not_called()
            self.assertEqual(runtime._live_streams, 0)
            with runtime.stream_scope(factory):
                self.assertTrue(runtime._backend_ready)
            factory.assert_called_once()
            terminate.assert_called_once()

    def test_uncertain_close_blocks_refresh_until_handle_is_confirmed_closed(self):
        stream = Mock(closed=False, active=True)
        stream.close.side_effect = RuntimeError("native close failed")
        with patch.object(runtime.sd, "_terminate") as terminate, patch.object(runtime.sd, "_initialize"):
            try:
                with self.assertRaisesRegex(RuntimeError, "native close failed"):
                    with runtime.stream_scope(lambda: stream):
                        pass
                self.assertEqual(runtime._live_streams, 1)
                with self.assertRaisesRegex(RuntimeError, "Restart Neyra"):
                    runtime.refresh_devices()
                terminate.assert_not_called()
                factory = Mock()
                with self.assertRaisesRegex(RuntimeError, "Restart Neyra"):
                    with runtime.stream_scope(factory):
                        self.fail("must not open beside an uncertain native handle")
                factory.assert_not_called()
                # Inactive alone does not prove that the native handle was closed.
                stream.active = False
                with self.assertRaisesRegex(RuntimeError, "Restart Neyra"):
                    runtime.refresh_devices()
                terminate.assert_not_called()
            finally:
                stream.closed = True
                self.assertTrue(runtime.refresh_devices())
            self.assertEqual(runtime._live_streams, 0)

    def test_constructor_failure_releases_lease(self):
        with self.assertRaisesRegex(RuntimeError, "constructor failed"):
            with runtime.stream_scope(Mock(side_effect=RuntimeError("constructor failed"))):
                self.fail("must not enter")
        self.assertEqual(runtime._live_streams, 0)

    def test_refresh_refuses_in_progress_construction_and_close(self):
        constructing = threading.Event()
        finish_construction = threading.Event()
        closing = threading.Event()
        finish_close = threading.Event()
        errors = []

        def close():
            closing.set()
            if not finish_close.wait(3):
                raise TimeoutError("close test stalled")

        def factory():
            constructing.set()
            if not finish_construction.wait(3):
                raise TimeoutError("construction test stalled")
            return Mock(close=close)

        def worker():
            try:
                with runtime.stream_scope(factory):
                    pass
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        try:
            self.assertTrue(constructing.wait(2))
            self.assertFalse(runtime.refresh_devices())
            finish_construction.set()
            self.assertTrue(closing.wait(2))
            self.assertFalse(runtime.refresh_devices())
        finally:
            finish_construction.set()
            finish_close.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(runtime._live_streams, 0)

    def test_inventory_query_serializes_with_refresh(self):
        queried = threading.Event()
        completed = threading.Event()

        def query():
            queried.set()
            input_devices()
            completed.set()

        with patch.object(runtime.sd, "query_devices", return_value=[]), patch.object(runtime.sd, "query_hostapis", return_value=[]):
            with runtime.inventory_lock:
                thread = threading.Thread(target=query)
                thread.start()
                self.assertTrue(queried.wait(2))
                self.assertFalse(completed.wait(0.02))
            thread.join(2)
        self.assertTrue(completed.is_set())


class MicrophoneTests(unittest.TestCase):
    def setUp(self):
        self.chunks = queue.Queue()
        self.levels = []
        self.mic = Microphone(self.chunks, self.levels.append, device=7)
        self.factory_patch = patch("neyra.audio.sd.InputStream")
        self.factory = self.factory_patch.start()
        self.addCleanup(self.factory_patch.stop)
        self.addCleanup(self.mic.stop)
        self.stream = self.factory.return_value
        self.stream.active = True

    def callback(self, samples=None):
        if samples is None:
            samples = np.zeros((4000, 1), dtype=np.float32)
        self.factory.call_args.kwargs["callback"](samples, len(samples), None, None)

    def test_silence_is_healthy_but_stalled_stream_is_not(self):
        self.mic.start()
        with patch("neyra.audio.time.monotonic", return_value=10):
            self.callback()
        self.assertIsNone(self.mic.check_health(now=12.9))
        self.assertIn("delivering", self.mic.check_health(now=13))
        self.assertEqual(self.levels, [0])
        self.assertEqual(self.chunks.get().dtype, np.float32)

    def test_finished_callback_and_disconnection_report_failures(self):
        self.mic.start()
        self.stream.active = False
        self.assertIn("inactive", self.mic.check_health())
        self.stream.active = True
        self.factory.call_args.kwargs["finished_callback"]()
        self.assertIn("unexpectedly", self.mic.check_health())

    def test_callback_exception_is_reported_without_dispatching_samples(self):
        self.mic.level = Mock(side_effect=ValueError("meter failed"))
        self.mic.start()
        self.callback()
        self.assertIn("meter failed", self.mic.check_health())
        self.callback()
        self.assertTrue(self.chunks.empty())

    def test_stop_failure_closes_and_sends_exactly_one_sentinel(self):
        self.mic.start()
        self.stream.stop.side_effect = RuntimeError("disconnected")
        self.stream.closed = True
        self.stream.close.side_effect = RuntimeError("close failed")
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            self.mic.stop()
        self.callback()
        self.mic.stop()
        self.assertIsNone(self.chunks.get_nowait())
        self.assertTrue(self.chunks.empty())
        self.stream.close.assert_called_once()
        self.assertEqual(runtime._live_streams, 0)
        self.assertIsNone(self.mic.check_health())

    def test_close_failure_is_raised_after_sentinel_and_original_start_error_survives(self):
        self.mic.start()
        self.stream.closed = True
        self.stream.close.side_effect = RuntimeError("close failed")
        with self.assertRaisesRegex(RuntimeError, "close failed"):
            self.mic.stop()
        self.assertIsNone(self.chunks.get_nowait())
        self.assertTrue(self.chunks.empty())
        self.assertEqual(runtime._live_streams, 0)
        chunks = queue.Queue()
        mic = Microphone(chunks, self.levels.append)
        self.stream.start.side_effect = RuntimeError("original start failure")
        with self.assertRaisesRegex(RuntimeError, "original start failure"):
            mic.start()
        self.assertIsNone(chunks.get_nowait())
        self.assertEqual(runtime._live_streams, 0)

    def test_start_and_constructor_failure_close_and_end_queue(self):
        for constructing in (False, True):
            with self.subTest(constructing=constructing):
                stream = Mock()
                factory = Mock(return_value=stream)
                if constructing:
                    factory.side_effect = RuntimeError("failed")
                else:
                    stream.start.side_effect = RuntimeError("failed")
                chunks = queue.Queue()
                mic = Microphone(chunks, self.levels.append)
                with patch("neyra.audio.sd.InputStream", factory), self.assertRaisesRegex(RuntimeError, "failed"):
                    mic.start()
                self.assertEqual(stream.close.call_count, 0 if constructing else 1)
                self.assertIsNone(chunks.get_nowait())
                mic.stop()
                self.assertTrue(chunks.empty())
                self.assertEqual(runtime._live_streams, 0)

    def test_native_rate_fallback_retains_selected_device_and_16k_output(self):
        self.factory.side_effect = [sd.PortAudioError("Invalid sample rate", -9997), self.stream]
        with patch("neyra.audio.sd.query_devices", return_value={"default_samplerate": 48000}) as query:
            self.mic.start()
        query.assert_called_once_with(7, "input")
        self.assertEqual([call.kwargs["device"] for call in self.factory.call_args_list], [7, 7])
        self.assertEqual(self.factory.call_args.kwargs["samplerate"], 48000)
        self.assertEqual(self.factory.call_args.kwargs["blocksize"], 12000)
        self.callback(np.zeros((12000, 1), np.float32))
        self.assertEqual(len(self.chunks.get_nowait()), 4000)

    def test_native_rate_fallback_also_handles_start_failure(self):
        rejected = Mock()
        rejected.start.side_effect = sd.PortAudioError("Invalid sample rate", -9997)
        self.factory.side_effect = [rejected, self.stream]
        with patch("neyra.audio.sd.query_devices", return_value={"default_samplerate": 44100}):
            self.mic.start()
        rejected.close.assert_called_once()
        self.assertIs(self.mic.stream, self.stream)
        self.assertEqual(runtime._live_streams, 1)

    def test_stop_waits_for_callback_before_sentinel(self):
        entered = threading.Event()
        release = threading.Event()

        def level(value):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("callback test stalled")

        self.mic.level = level
        self.mic.start()
        callback_thread = threading.Thread(target=self.callback)
        callback_thread.start()
        self.assertTrue(entered.wait(2))
        stop_thread = threading.Thread(target=self.mic.stop)
        stop_thread.start()
        try:
            self.assertTrue(self.chunks.empty())
        finally:
            release.set()
            callback_thread.join(3)
            stop_thread.join(3)
        self.assertFalse(callback_thread.is_alive())
        self.assertFalse(stop_thread.is_alive())
        self.assertIsInstance(self.chunks.get_nowait(), np.ndarray)
        self.assertIsNone(self.chunks.get_nowait())
        self.callback()
        self.assertTrue(self.chunks.empty())

    def test_permission_failure_does_not_retry_or_query_another_device(self):
        self.factory.side_effect = sd.PortAudioError("Permission denied", -9996)
        with patch("neyra.audio.sd.query_devices") as query, self.assertRaises(sd.PortAudioError):
            self.mic.start()
        self.factory.assert_called_once()
        query.assert_not_called()


class ResamplerTests(unittest.TestCase):
    def test_streaming_matches_whole_array_and_preserves_cadence(self):
        rng = np.random.default_rng(2)
        samples = rng.normal(size=48000).astype(np.float32)
        for source, target in ((48000, 16000), (44100, 16000), (16000, 48000), (16000, 16000)):
            with self.subTest(source=source, target=target):
                converter = runtime.StreamingResampler(source, target)
                output = []
                consumed = 0
                for block in np.array_split(samples, 137):
                    consumed += len(block)
                    output.append(converter.process(block))
                    self.assertEqual(sum(map(len, output)), int(consumed * target / source))
                    self.assertLessEqual(len(converter._tail), len(converter._kernel))
                    self.assertEqual(len(converter._previous), 2)
                actual = np.concatenate(output)
                expected = runtime.resample_audio(samples, source, target)
                np.testing.assert_allclose(actual, expected, atol=1e-6)
                self.assertEqual(actual.dtype, np.float32)

    def test_downsampling_rejects_alias_and_passes_speech_band(self):
        times = np.arange(48000) / 48000
        low = runtime.resample_audio(np.sin(2 * np.pi * 1000 * times), 48000, 16000)[200:]
        high = runtime.resample_audio(np.sin(2 * np.pi * 12000 * times), 48000, 16000)[200:]
        self.assertGreater(np.sqrt(np.mean(low ** 2)), 0.65)
        self.assertLess(np.sqrt(np.mean(high ** 2)), 0.005)

    def test_empty_and_invalid_rates(self):
        self.assertEqual(runtime.resample_audio([], 48000, 16000).shape, (0,))
        for rate in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                runtime.StreamingResampler(rate, 16000)


if __name__ == "__main__":
    unittest.main()
