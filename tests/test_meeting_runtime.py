"""Contract checks for the Python meeting-model JSON-lines runtime."""
from io import BytesIO, StringIO
import json
import unittest
from unittest.mock import patch

from neyra import meeting_runtime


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


if __name__ == "__main__":
    unittest.main()
