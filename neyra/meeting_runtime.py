"""One-request JSON-lines process for Neyra's Python meeting models."""
from __future__ import annotations

import importlib.util
import importlib
import json
import math
import os
from pathlib import Path
import sys
import threading


MAX_REQUEST_BYTES = 16 * 1024 * 1024
MAX_AUDIO_BYTES = 1024 * 1024 * 1024
LANGUAGES = ("en", "es", "fr", "it", "pt", "de", "ja", "ko", "zh")
CAPABILITY_MODULES = {
    "align": "neyra.align_runtime",
    "who": "neyra.who_runtime",
    "clear": "neyra.clear_runtime",
    "gist": "neyra.gist_runtime",
}
CAPABILITY_DEPENDENCIES = {
    "align": ("ai_edge_litert.interpreter", "huggingface_hub"),
    "who": ("ai_edge_litert.interpreter", "huggingface_hub"),
    "clear": ("onnxruntime", "huggingface_hub"),
    "gist": ("ai_edge_litert.interpreter", "huggingface_hub"),
}


class RuntimeErrorMessage(Exception):
    pass


class Events:
    def __init__(self, output, request_id=None):
        self.output = output
        self.request_id = request_id
        self.lock = threading.Lock()

    def emit(self, fields):
        event = dict(fields)
        if self.request_id is not None:
            event["id"] = self.request_id
        with self.lock:
            self.output.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
            self.output.flush()

    def progress(self, message):
        self.emit({"event": "progress", "message": str(message)})

    def model_loaded(self, model, model_version):
        self.emit({"event": "model_loaded", "model": model,
                   "model_version": model_version})


def _read_request(stream):
    data = stream.readline(MAX_REQUEST_BYTES + 2)
    if not data:
        raise RuntimeErrorMessage("Expected a JSON request on stdin.")
    # Match the Swift reader: the limit applies to JSON bytes, not the line
    # terminator, and a final newline is optional.
    payload = data[:-1] if data.endswith(b"\n") else data
    if len(payload) > MAX_REQUEST_BYTES:
        raise RuntimeErrorMessage("Request exceeds 16 MiB.")
    try:
        request = json.loads(payload, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeErrorMessage("Invalid JSON request.") from exc
    if not isinstance(request, dict):
        raise RuntimeErrorMessage("Request must be a JSON object.")
    return request


def _valid_path(value, name):
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 32768:
        raise RuntimeErrorMessage(f"A valid {name} path is required.")
    return Path(value).expanduser().resolve()


def _validate(request):
    for field in ("path", "output_path", "language"):
        if request.get(field) is not None and not isinstance(request[field], str):
            raise RuntimeErrorMessage(f"{field} must be a string or null.")
    for field in ("speakers", "organize"):
        if request.get(field) is not None and not isinstance(request[field], bool):
            raise RuntimeErrorMessage(f"{field} must be a boolean or null.")
    if request.get("words") is not None:
        if not isinstance(request["words"], list):
            raise RuntimeErrorMessage("words must be an array or null.")
        for word in request["words"]:
            if not isinstance(word, dict) or not isinstance(word.get("text"), str):
                raise RuntimeErrorMessage("Invalid transcript word.")
            for field in ("start", "end"):
                value = word.get(field)
                if (isinstance(value, bool) or not isinstance(value, (int, float))
                        or not math.isfinite(value)):
                    raise RuntimeErrorMessage("Invalid transcript word timestamps.")
    operation = request.get("operation")
    if operation not in ("check", "enhance", "analyze"):
        raise RuntimeErrorMessage("Unknown operation. Use check, enhance or analyze.")
    if operation == "check":
        return operation, None

    path = _valid_path(request.get("path"), "WAV")
    if not path.is_file():
        raise RuntimeErrorMessage("WAV path does not name a file.")
    size = path.stat().st_size
    if not 0 < size <= MAX_AUDIO_BYTES:
        raise RuntimeErrorMessage("WAV must be nonempty and no larger than 1 GiB.")
    language = request.get("language")
    if language is not None and (not isinstance(language, str) or language not in LANGUAGES):
        raise RuntimeErrorMessage("Align supports en, es, fr, it, pt, de, ja, ko and zh.")

    if operation == "enhance":
        output = _valid_path(request.get("output_path"), "output")
        if output == path:
            raise RuntimeErrorMessage("A distinct output_path is required.")
        if output.exists():
            raise RuntimeErrorMessage("output_path already exists; refusing to overwrite it.")
        return operation, (path, output)

    words = request.get("words")
    if not isinstance(words, list) or not 1 <= len(words) <= 200000:
        raise RuntimeErrorMessage("analyze requires 1 to 200000 transcript words.")
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get("text"), str):
            raise RuntimeErrorMessage("Invalid transcript word.")
        if not word["text"].strip() or len(word["text"].encode("utf-8")) > 4096:
            raise RuntimeErrorMessage("Invalid transcript word text.")
        start, end = word.get("start"), word.get("end")
        try:
            finite = (math.isfinite(start) and math.isfinite(end)
                      if isinstance(start, (int, float)) and isinstance(end, (int, float))
                      else False)
        except (OverflowError, TypeError):
            finite = False
        if (isinstance(start, bool) or not isinstance(start, (int, float))
                or isinstance(end, bool) or not isinstance(end, (int, float))
                or not finite or start < 0 or end < start or end > 10_000_000):
            raise RuntimeErrorMessage("Invalid transcript word timestamps.")
    return operation, (path, words)


def _capabilities():
    available = []
    for name, module in CAPABILITY_MODULES.items():
        if importlib.util.find_spec(module) is None:
            continue
        try:
            importlib.import_module(module)
            for dependency in CAPABILITY_DEPENDENCIES[name]:
                importlib.import_module(dependency)
        except (ImportError, OSError):
            continue
        available.append(name)
    return available


def _analyze(path, words, request, events):
    try:
        from . import align_runtime
    except ImportError as exc:
        raise RuntimeErrorMessage("Python Align runtime is not installed yet.") from exc
    aligned = align_runtime.refine(path, words, request.get("language") or "en", events.progress)
    turns, speaker_count = [], 0
    if request.get("speakers") is True:
        try:
            from . import who_runtime
        except ImportError as exc:
            raise RuntimeErrorMessage("Python speaker-label runtime is not installed yet.") from exc
        turns, speaker_count = who_runtime.diarize(path, events.progress)
    topics = []
    if request.get("organize") is True:
        try:
            from . import gist_runtime
        except ImportError as exc:
            raise RuntimeErrorMessage("Python topic runtime is not installed yet.") from exc
        topics = gist_runtime.classify(" ".join(word["text"] for word in words), request.get("language") or "en", events.progress)
    return {"event": "result", "words": aligned, "turns": turns,
            "speaker_count": speaker_count, "topics": topics}


def handle(request, events):
    operation, args = _validate(request)
    if operation == "check":
        events.emit({"event": "result", "capabilities": _capabilities(), "runtime": "python"})
    elif operation == "enhance":
        from .clear_runtime import enhance
        path, output = args
        events.progress("Loading Clear and cleaning audio. First use downloads model weights.")
        enhanced = enhance(path, output, events.progress)
        events.emit({"event": "result", "path": enhanced})
    else:
        path, words = args
        events.progress("Analyzing the meeting with local models.")
        events.emit(_analyze(path, words, request, events))


def main():
    output = sys.stdout
    sys.stdout = sys.stderr
    events = Events(output)
    from . import model_usage
    model_usage.set_event_callback(events.model_loaded)
    try:
        request = _read_request(sys.stdin.buffer)
        request_id = request.get("id")
        if (request_id is not None
                and (not isinstance(request_id, (str, int, float, bool))
                     or isinstance(request_id, float) and not math.isfinite(request_id))):
            raise RuntimeErrorMessage("id must be a string, number or null.")
        events.request_id = request_id
        handle(request, events)
    except Exception as exc:
        events.emit({"event": "error", "message": str(exc) or type(exc).__name__})
        raise SystemExit(1)
    finally:
        model_usage.set_event_callback(None)


if __name__ == "__main__":
    main()
