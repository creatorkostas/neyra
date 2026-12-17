"""Deterministic local wake tests; microphones and native inference are mocked."""
import queue
import sys
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtCore import Qt

from neyra.handsfree import (
    FRAME, QUEUE_BLOCKS, HandsFreeListener, _wake_cut,
    strip_wake_phrase, validate_wake_phrase,
)
from neyra.whistle_runtime import WHISTLE_LOCK

RATE = 16000


def detection(end=0.4, text="Hey Neyra open calculator"):
    return {"text": text, "words": [
        {"word": "Hey", "start": 0.02, "end": end / 2},
        {"word": "Neyra", "start": end / 2, "end": end},
        {"word": "open", "start": end, "end": end + 0.2},
        {"word": "calculator", "start": end + 0.2, "end": end + 0.4},
    ]}


class FakeMicrophone:
    def __init__(self, chunks, level, device=None):
        self.chunks = chunks
        self.device = device
        self.started = 0
        self.stopped = 0
        self.health = None

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1
        self.chunks.put(None)

    def check_health(self):
        return self.health


class PhraseTests(unittest.TestCase):
    def test_default_phrase_uses_common_english_words(self):
        from neyra.handsfree import DEFAULT_WAKE_PHRASE
        self.assertEqual(DEFAULT_WAKE_PHRASE, "Hey computer")
        self.assertEqual(validate_wake_phrase(DEFAULT_WAKE_PHRASE), DEFAULT_WAKE_PHRASE)

    def test_validation_and_canonical_spacing(self):
        self.assertEqual(validate_wake_phrase("  Hey\tNeyra  "), "Hey Neyra")
        self.assertEqual(validate_wake_phrase("Listen"), "Listen")
        for invalid in (None, "", "Hi", "Hey 2", "Héy Neyra", "hey-ne yra",
                        "one two three four five", "a" * 65, "hey! neyra"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_wake_phrase(invalid)

    def test_only_exact_normalized_prefix_is_stripped(self):
        self.assertEqual(strip_wake_phrase("HEY, Neyra! Open calculator.", "Hey Neyra"), "Open calculator.")
        for text in ("The TV says Hey Neyra open calculator", "Hey Neyraska open calculator",
                     "Hey Neyra2 open calculator", "Hey Neyraé open calculator", "HeyNeyra open calculator"):
            self.assertEqual(strip_wake_phrase(text, "Hey Neyra"), text)
            self.assertIsNone(_wake_cut(detection(text=text), "Hey Neyra", RATE * 2))

    def test_timings_must_match_each_wake_word_and_be_finite_in_range(self):
        self.assertEqual(_wake_cut(detection(), "Hey Neyra", RATE), 6400)
        for field, value in (("start", -1), ("end", float("nan")), ("end", float("inf")),
                             ("end", 3), ("start", True), ("end", 0)):
            result = detection()
            result["words"][1][field] = value
            with self.subTest(field=field, value=value):
                self.assertIsNone(_wake_cut(result, "Hey Neyra", RATE))
        result = detection()
        result["words"][1]["word"] = "Neyraska"
        self.assertIsNone(_wake_cut(result, "Hey Neyra", RATE))
        self.assertIsNone(_wake_cut({"text": "Hey Neyra"}, "Hey Neyra", RATE))


class ListenerTests(unittest.TestCase):
    def setUp(self):
        self.mics = []
        self.native = Mock(return_value=detection())
        self.constructor = Mock(return_value=types.SimpleNamespace(transcribe=self.native))
        needle = types.SimpleNamespace(Whistle=self.constructor)
        self.configure = Mock()

        def create(*args, **kwargs):
            mic = FakeMicrophone(*args, **kwargs)
            self.mics.append(mic)
            return mic

        def speech(pcm, rate):
            self.assertEqual(rate, RATE)
            self.assertEqual(len(pcm), FRAME * 2)
            return bool(np.any(np.frombuffer(pcm, dtype="<i2")))

        patches = (
            patch("neyra.handsfree.Microphone", side_effect=create),
            patch("neyra.handsfree.configure_bundled_runtime", self.configure),
            patch("neyra.handsfree.webrtcvad.Vad", side_effect=lambda mode: Mock(is_speech=speech)),
            patch.dict(sys.modules, {"needle": needle}),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.listener = HandsFreeListener()
        self.output = queue.Queue()
        self.activated = threading.Event()
        self.ended = threading.Event()
        self.failed = threading.Event()
        self.activations = []
        self.endpoints = []
        self.errors = []
        self.auto_handoff = True

        def activation(run_id):
            self.activations.append(run_id)
            if self.auto_handoff:
                self.handed_mic = self.listener.handoff(run_id, self.output)
            self.activated.set()

        def finished(run_id, reason):
            self.endpoints.append((run_id, reason))
            self.ended.set()

        def failed(run_id, reason):
            self.errors.append((run_id, reason))
            self.failed.set()

        self.listener.activated.connect(activation, Qt.ConnectionType.DirectConnection)
        self.listener.finished.connect(finished, Qt.ConnectionType.DirectConnection)
        self.listener.failed.connect(failed, Qt.ConnectionType.DirectConnection)
        self.addCleanup(self.cleanup_listener)

    def cleanup_listener(self):
        self.listener.close()
        if self.listener._thread is not None:
            self.listener._thread.join(3)
            self.assertFalse(self.listener.running)

    def wait_for(self, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertTrue(predicate())

    def feed(self, samples):
        for start in range(0, len(samples), 4000):
            self.wait_for(lambda: self.listener._run.incoming.qsize() < 16)
            self.listener.put(samples[start:start + 4000])

    def wake(self, silence_seconds=1.5):
        run_id = self.listener.start(phrase="Hey Neyra", device=7, silence_seconds=silence_seconds)
        self.feed(np.full(int(RATE * 1.2), 0.2, np.float32))
        self.assertTrue(self.activated.wait(3))
        return run_id

    def stop_capture(self):
        self.mics[-1].stop()
        self.listener._thread.join(3)
        self.assertFalse(self.listener.running)

    def drain(self):
        items = []
        while not self.output.empty():
            items.append(self.output.get_nowait())
        return items

    def test_same_breath_handoff_keeps_tail_pending_frames_and_future_blocks(self):
        self.auto_handoff = False
        entered = threading.Event()
        release = threading.Event()

        def transcribe(audio, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return detection()

        self.native.side_effect = transcribe
        run_id = self.listener.start(phrase="Hey Neyra", device=7)
        original = np.linspace(0.1, 0.9, RATE * 2 + 123, dtype=np.float32)
        self.feed(original[:20000])
        self.assertTrue(entered.wait(3))
        self.feed(original[20000:])
        release.set()
        self.assertTrue(self.activated.wait(3))
        mic = self.listener.handoff(run_id, self.output)
        self.assertIs(mic, self.mics[0])
        self.assertEqual(mic.started, 1)
        self.assertEqual(mic.stopped, 0)
        self.assertEqual(mic.device, 7)
        self.stop_capture()
        items = self.drain()
        self.assertIsNone(items[-1])
        self.assertEqual(sum(item is None for item in items), 1)
        np.testing.assert_array_equal(np.concatenate(items[:-1]), original[6400:])
        self.assertEqual(self.errors, [])
        self.configure.assert_called_once()
        kwargs = self.native.call_args.kwargs
        self.assertEqual(kwargs, {"language": "en", "keywords": ["Hey Neyra"], "word_timestamps": True})

    def test_silence_endpoint_waits_for_parent_eos(self):
        run_id = self.wake(silence_seconds=0.4)
        self.feed(np.zeros(int(RATE * 0.3), np.float32))
        self.wait_for(lambda: self.listener._run.incoming.empty())
        self.assertFalse(self.ended.is_set())
        self.feed(np.zeros(int(RATE * 0.2), np.float32))
        self.assertTrue(self.ended.wait(3))
        self.assertEqual(self.endpoints, [(run_id, "silence")])
        before = self.drain()
        self.assertFalse(any(item is None for item in before))
        self.feed(np.full(RATE, 0.3, np.float32))
        self.wait_for(lambda: self.listener._run.incoming.empty())
        self.assertTrue(self.output.empty())
        self.assertTrue(self.listener.running)
        self.stop_capture()
        self.assertEqual(self.drain(), [None])

    def test_empty_endpoint_requires_command_speech(self):
        self.native.return_value = detection(end=1.2, text="Hey Neyra")
        run_id = self.wake()
        self.feed(np.zeros(RATE * 8, np.float32))
        self.assertTrue(self.ended.wait(3))
        self.assertEqual(self.endpoints, [(run_id, "empty")])
        self.assertFalse(any(item is None for item in self.drain()))
        self.stop_capture()

    def test_command_duration_limit(self):
        run_id = self.wake()
        self.feed(np.full(RATE * 60, 0.2, np.float32))
        self.assertTrue(self.ended.wait(3))
        self.assertEqual(self.endpoints, [(run_id, "limit")])
        self.stop_capture()

    def test_pause_transferred_mic_sends_one_eos_without_closing_it(self):
        self.wake()
        self.listener.pause()
        self.assertEqual(self.mics[0].stopped, 0)
        self.listener.put(np.ones(4000, np.float32))
        self.mics[0].stop()
        self.listener._thread.join(3)
        self.listener.pause()
        items = self.drain()
        self.assertIsNone(items[-1])
        self.assertEqual(sum(item is None for item in items), 1)
        self.assertIsNone(self.listener.check_health())

    def test_passive_health_and_ownership(self):
        self.listener.start(phrase="Hey Neyra")
        self.mics[0].health = "disconnected"
        self.assertEqual(self.listener.check_health(), "disconnected")
        self.assertTrue(self.listener.listening)
        self.listener.pause()
        self.listener._thread.join(3)
        self.assertEqual(self.mics[0].stopped, 1)
        self.assertFalse(self.listener.listening)
        self.assertIsNone(self.listener.check_health())

    def test_pause_ignores_blocked_inference_result_and_prevents_restart_until_exit(self):
        entered = threading.Event()
        release = threading.Event()

        def transcribe(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return detection()

        self.native.side_effect = transcribe
        self.listener.start(phrase="Hey Neyra")
        self.feed(np.ones(int(RATE * 1.2), np.float32) * 0.2)
        self.assertTrue(entered.wait(3))
        old_id = self.listener.run_id
        self.listener.pause()
        self.assertNotEqual(old_id, self.listener.run_id)
        self.assertTrue(self.listener.running)
        with self.assertRaisesRegex(RuntimeError, "still stopping"):
            self.listener.start(phrase="Hey Neyra")
        with self.assertRaisesRegex(RuntimeError, "expired"):
            self.listener.handoff(old_id, self.output)
        release.set()
        self.listener._thread.join(3)
        self.assertEqual(self.activations, [])
        self.assertEqual(self.errors, [])
        self.native.assert_called_once()
        self.assertEqual(self.mics[0].stopped, 1)

    def test_native_lock_wait_is_cancel_aware(self):
        WHISTLE_LOCK.acquire()
        try:
            self.listener.start(phrase="Hey Neyra")
            self.feed(np.full(int(RATE * 1.2), 0.2, np.float32))
            self.wait_for(lambda: self.listener._run.incoming.empty())
            self.listener.pause()
            self.listener._thread.join(1)
            self.assertFalse(self.listener.running)
            self.configure.assert_not_called()
            self.constructor.assert_not_called()
        finally:
            WHISTLE_LOCK.release()

    def test_overflow_cancels_incomplete_audio_with_clear_error(self):
        entered = threading.Event()
        release = threading.Event()

        def transcribe(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return detection()

        self.native.side_effect = transcribe
        self.listener.start(phrase="Hey Neyra")
        self.feed(np.full(int(RATE * 1.2), 0.2, np.float32))
        self.assertTrue(entered.wait(3))
        for _ in range(QUEUE_BLOCKS + 2):
            self.listener.put(np.ones(4000, np.float32))
        self.assertLessEqual(self.listener._run.incoming.qsize(), QUEUE_BLOCKS)
        self.assertTrue(self.listener._run.cancel.is_set())
        release.set()
        self.assertTrue(self.failed.wait(3))
        self.assertIn("overflowed", self.errors[0][1])
        self.listener._thread.join(3)
        self.assertEqual(self.activations, [])
        self.assertEqual(self.mics[0].stopped, 1)
        self.assertTrue(self.listener._run.incoming.empty())

    def test_transferred_failure_waits_for_controller_stop_before_output_eos(self):
        self.wake()
        self.listener.put(np.ones(RATE * 2 + 1, np.float32))
        self.assertTrue(self.failed.wait(3))
        self.assertIn("capture limit", self.errors[0][1])
        self.assertTrue(self.listener.running)
        self.assertFalse(any(item is None for item in self.drain()))
        self.stop_capture()
        self.assertEqual(self.drain(), [None])

    def test_pause_during_model_load_prevents_transcribe(self):
        entered = threading.Event()
        release = threading.Event()

        def load():
            self.assertTrue(WHISTLE_LOCK.locked())
            entered.set()
            self.assertTrue(release.wait(3))
            return types.SimpleNamespace(transcribe=self.native)

        self.constructor.side_effect = load
        self.listener.start(phrase="Hey Neyra")
        self.feed(np.full(int(RATE * 1.2), 0.2, np.float32))
        self.assertTrue(entered.wait(3))
        self.listener.pause()
        release.set()
        self.listener._thread.join(3)
        self.assertFalse(self.listener.running)
        self.native.assert_not_called()
        self.assertEqual(self.activations, [])

    def test_invalid_wake_timings_do_not_activate(self):
        self.native.return_value = {"text": "Hey Neyra open calculator"}
        self.listener.start(phrase="Hey Neyra")
        self.feed(np.full(RATE * 2, 0.2, np.float32))
        self.wait_for(lambda: self.native.call_count >= 1)
        self.listener.pause()
        self.listener._thread.join(3)
        self.assertEqual(self.activations, [])

    def test_long_speech_is_only_checked_at_its_start(self):
        self.native.return_value = {"text": "Something else entirely", "words": []}
        self.listener.start(phrase="Hey Neyra")
        self.feed(np.full(RATE * 12, 0.2, np.float32))
        self.wait_for(lambda: self.listener._run.incoming.empty())
        self.listener.pause()
        self.listener._thread.join(3)
        self.assertEqual(self.native.call_count, 3)

    def test_silent_passive_audio_never_calls_whistle(self):
        self.listener.start(phrase="Hey Neyra")
        self.feed(np.zeros(RATE * 3, np.float32))
        self.wait_for(lambda: self.listener._run.incoming.empty())
        self.listener.pause()
        self.listener._thread.join(3)
        self.native.assert_not_called()

    def test_setup_failure_closes_mic_and_drops_data(self):
        mic = FakeMicrophone(self.listener, lambda value: None)

        def fail_start():
            self.listener.put(np.ones(320, np.float32))
            raise RuntimeError("device missing")

        mic.start = fail_start
        with patch("neyra.handsfree.Microphone", return_value=mic), self.assertRaisesRegex(RuntimeError, "device missing"):
            self.listener.start(phrase="Hey Neyra")
        self.assertEqual(mic.stopped, 1)
        self.assertFalse(self.listener.running)
        self.assertFalse(self.listener.listening)
        self.assertTrue(self.listener._run.incoming.empty())

    def test_invalid_configuration_and_closed_listener(self):
        for seconds in (None, True, 0, 11, float("nan")):
            with self.assertRaises(ValueError):
                self.listener.start(phrase="Hey Neyra", silence_seconds=seconds)
        self.assertEqual(self.mics, [])
        self.listener.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            self.listener.start(phrase="Hey Neyra")


if __name__ == "__main__":
    unittest.main()
