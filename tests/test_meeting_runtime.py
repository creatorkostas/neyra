"""Contract checks for the Python meeting-model JSON-lines runtime."""
from io import BytesIO, StringIO
import json
import unittest
from unittest.mock import patch

import numpy as np

from neyra import align_runtime, clear_runtime, meeting_runtime


class MeetingRuntimeTests(unittest.TestCase):
    def test_request_accepts_eof_and_counts_only_json_bytes(self):
        self.assertEqual(meeting_runtime._read_request(BytesIO(b'{"operation":"check"}')),
                         {"operation": "check"})

        prefix = b'{"operation":"check","padding":"'
        suffix = b'"}'
        padding = b"x" * (meeting_runtime.MAX_REQUEST_BYTES - len(prefix) - len(suffix))
        payload = prefix + padding + suffix
        self.assertEqual(len(payload), meeting_runtime.MAX_REQUEST_BYTES)
        request = meeting_runtime._read_request(BytesIO(payload + b"\n"))
        self.assertEqual(request["operation"], "check")

    def test_request_rejects_oversize_and_non_json_constants(self):
        payload = b'{"operation":"check","padding":"' + (
            b"x" * meeting_runtime.MAX_REQUEST_BYTES) + b'"}'
        with self.assertRaisesRegex(meeting_runtime.RuntimeErrorMessage, "exceeds 16 MiB"):
            meeting_runtime._read_request(BytesIO(payload))
        with self.assertRaisesRegex(meeting_runtime.RuntimeErrorMessage, "Invalid JSON"):
            meeting_runtime._read_request(BytesIO(b'{"operation":"check","id":NaN}'))

    def test_check_emits_python_runtime_and_capabilities(self):
        output = StringIO()
        events = meeting_runtime.Events(output, request_id="check-1")
        with patch.object(meeting_runtime, "_capabilities", return_value=["align", "clear"]):
            meeting_runtime.handle({"operation": "check"}, events)
        self.assertEqual(json.loads(output.getvalue()), {
            "event": "result", "capabilities": ["align", "clear"],
            "runtime": "python", "id": "check-1",
        })

    def test_optional_fields_follow_swift_decodable_types(self):
        for request in (
            {"operation": "check", "speakers": 1},
            {"operation": "check", "organize": "true"},
            {"operation": "check", "language": 1},
            {"operation": "check", "words": [{"text": "word", "start": True, "end": 1}]},
        ):
            with self.subTest(request=request), self.assertRaises(meeting_runtime.RuntimeErrorMessage):
                meeting_runtime._validate(request)


class MeetingSignalTests(unittest.TestCase):
    """The block implementations must match the plain per-sample definitions."""

    def test_biquad_matches_the_sample_recursion_across_blocks(self):
        samples = np.random.default_rng(1).normal(size=256 * 1024 + 300).astype(np.float32)
        b, a = (1, -2, 1), (-1.99004745483398, 0.99007225036621)
        expected, x1, x2, y1, y2 = [], 0.0, 0.0, 0.0, 0.0
        for x in samples.tolist():
            y = b[0] * x + b[1] * x1 + b[2] * x2 - a[0] * y1 - a[1] * y2
            expected.append(y)
            x2, x1, y2, y1 = x1, x, y1, y
        np.testing.assert_allclose(clear_runtime._biquad(samples, b, a), expected, rtol=0, atol=1e-6)

    def test_limiter_matches_the_per_sample_envelope(self):
        rng = np.random.default_rng(2)
        samples = (rng.normal(size=60_000) * 0.02).astype(np.float32)
        # Isolated, clustered (240, 241 and 242 apart), first and last sample.
        samples[[0, 9000, 9240, 9481, 9723, 20000, 59_999]] = [.9, .7, -.9, .8, .9, -.95, .9]
        with patch.object(clear_runtime, "_biquad", side_effect=lambda values, b, a: values.copy()):
            actual = clear_runtime._master(samples.copy())
            with patch.object(clear_runtime.np, "flatnonzero", return_value=np.empty(0, dtype=np.int64)):
                expected = clear_runtime._master(samples.copy())  # gain only, no limiting
        ceiling = np.float32(10 ** (-1.5 / 20))
        release = np.float32(np.exp(-1 / (48_000 * 0.050)))
        one = envelope = np.float32(1)
        magnitude = np.abs(expected)
        self.assertGreater(magnitude.max(), ceiling)
        for index in range(len(expected)):
            ahead = magnitude[index:index + 241].max()
            if ahead > ceiling:
                envelope = min(envelope, ceiling / ahead)
            expected[index] *= envelope
            envelope = one - (one - envelope) * release
        np.testing.assert_array_equal(actual, expected)

    def test_log_mel_matches_the_ordered_float32_transform(self):
        rng = np.random.default_rng(3)
        config = {"n_fft": 64, "hop_length": 20, "win_length": 50, "n_mels": 4, "log_eps": 1e-6}
        filters = np.abs(rng.normal(size=(4, 33))).astype(np.float32)
        samples = rng.normal(size=3000).astype(np.float32)
        padded = np.pad(samples, 32, mode="reflect")
        f32 = np.float32
        window = np.zeros(64, f32)
        window[7:57] = f32(.5) - f32(.5) * np.cos(f32(2) * f32(np.pi) * np.arange(50, dtype=f32) / f32(50))
        angles = f32(2) * f32(np.pi) * np.arange(33, dtype=f32) * np.arange(64, dtype=f32)[:, None] / f32(64)
        rows = []
        for start in range(0, len(padded) - 63, 20):
            frame = padded[start:start + 64] * window
            real, imaginary, mel = np.zeros(33, f32), np.zeros(33, f32), np.zeros(4, f32)
            for t in range(64):
                real += frame[t] * np.cos(angles[t])
                imaginary -= frame[t] * np.sin(angles[t])
            for k, power in enumerate(real * real + imaginary * imaginary):
                mel += power * filters[:, k]
            rows.append(np.log(mel + f32(1e-6)))
        expected = align_runtime._normalize(np.array(rows).T)
        np.testing.assert_allclose(align_runtime._log_mel(samples, config, filters), expected, rtol=1e-4, atol=1e-5)


if __name__ == "__main__":
    unittest.main()
