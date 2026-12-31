"""Live Whistle and TinyASR dictation, plus Voz and Cohere inference workers."""
import queue
import tempfile
import threading
import wave
from pathlib import Path
import numpy as np
from PySide6.QtCore import QObject, Signal
from .tinyasr import LANGUAGES
from .meeting import MeetingModels, validated_words, label_words, suggested_title
from .whistle_runtime import WHISTLE_LOCK

LANGUAGE = "en"
SAMPLE_RATE = 16_000
FRAME_SAMPLES = round(.02 * SAMPLE_RATE)
# libneedle's encoder has a fast path up to 64 frames (5.12 s); past that it is
# about seven times slower per second of audio, so transcription windows stop there.
WINDOW_SECONDS = 5.12
WINDOW_MIN_SECONDS = 2.5
WINDOW_SEARCH_SECONDS = 3.0
WINDOW_SAMPLES = round(WINDOW_SECONDS * SAMPLE_RATE)
WINDOW_MIN_SAMPLES = round(WINDOW_MIN_SECONDS * SAMPLE_RATE)
# A sustained gap this far below the typical speech frame is a pause between
# words; single quiet frames are usually a fricative inside a word.
PAUSE_RATIO = 10 ** (-12 / 10)
PAUSE_FRAMES = 3  # 60 ms
SILENCE = 1e-5  # mean square below this is room noise, which the model may hallucinate on
# Downloadable models. They share the _voz_ load, idle and unload lifecycle, one in memory at a time.
LABELS = {"voz": "Voz", "cohere": "Cohere", **{k: f"TinyASR {v}" for k, v in LANGUAGES.items()}}


def window_end(samples):
    """Index to end the next Whistle window at, or None to keep listening.

    A window never grows past WINDOW_SAMPLES. It ends early in the middle of a
    pause, so a cut rarely splits a word, and else exactly at the cap, which
    keeps every encoder run on its fast path.
    """
    if len(samples) < WINDOW_MIN_SAMPLES:
        return None
    limit = min(len(samples), WINDOW_SAMPLES)
    begin = max(WINDOW_MIN_SAMPLES, limit - round(WINDOW_SEARCH_SECONDS * SAMPLE_RATE))
    begin -= begin % FRAME_SAMPLES
    block = samples[begin:begin + (limit - begin) // FRAME_SAMPLES * FRAME_SAMPLES]
    if not len(block):
        return limit if len(samples) >= WINDOW_SAMPLES else None
    energy = np.mean(block.reshape(-1, FRAME_SAMPLES) ** 2, axis=1)
    quiet = energy <= np.percentile(energy, 75) * PAUSE_RATIO
    edges = np.flatnonzero(np.diff(np.concatenate(([0], quiet.astype(np.int8), [0]))))
    pauses = [(start, stop) for start, stop in zip(edges[::2], edges[1::2]) if stop - start >= PAUSE_FRAMES]
    if pauses:
        # The quietest pause wins, later ones on a tie for more speech per window.
        start, stop = min(pauses, key=lambda pause: (float(energy[pause[0]:pause[1]].mean()), -pause[0]))
        return int(begin + ((start + stop) // 2) * FRAME_SAMPLES + FRAME_SAMPLES // 2)
    return limit if len(samples) >= WINDOW_SAMPLES else None


class Transcriber(QObject):
    partial = Signal(str)
    finished = Signal(str)
    failed = Signal(str)
    model_status = Signal(str, str, str, int)

    def __init__(self):
        super().__init__()
        self.thread = None
        self._worker_done = threading.Event()
        self._worker_done.set()
        self._voz_engine = None
        self._model = self._loaded_model = "voz"  # selected and in-memory final-transcript model
        self._voz_start_lock = threading.Lock()
        self._voz_prepare_thread = None
        self._closed = False
        self._voz_ready = False
        self._voz_closed = threading.Event()
        self._voz_wanted = True
        self._voz_idle_timer = None
        self._voz_idle_unloaded = False
        self._voz_runtime = self._voz_loaded_runtime = "auto"
        self._voz_idle_seconds = 0  # 0 keeps Voz loaded
        self._whistle_ready = threading.Event()
        self._whistle_start_lock = threading.Lock()
        self._whistle_thread = None
        self._whistle_load_error = None
        self.meeting_models = MeetingModels()
        self.meeting_result = None

    def prepare_whistle(self):
        if self._closed:
            return
        if self._whistle_ready.is_set() and self._whistle_load_error is None:
            self.model_status.emit("whistle", "ready", "Whistle is ready. English recognition runs on your PC.", 100)
            return
        with self._whistle_start_lock:
            if self._closed or (self._whistle_ready.is_set() and self._whistle_load_error is None):
                return
            if self._whistle_thread and self._whistle_thread.is_alive():
                return
            self._whistle_ready.clear()
            self._whistle_load_error = None
            self.model_status.emit("whistle", "loading", "Loading Whistle on your PC...", -1)

            def load():
                try:
                    from neyra.bundled import configure_bundled_runtime
                    with WHISTLE_LOCK:
                        configure_bundled_runtime()
                        import needle
                        needle.Whistle()
                    self.model_status.emit("whistle", "ready", "Whistle is ready. English recognition runs on your PC.", 100)
                except Exception as exc:
                    self._whistle_load_error = exc
                    self.model_status.emit("whistle", "error", f"Whistle could not load: {exc}", -1)
                finally:
                    self._whistle_ready.set()

            self._whistle_thread = threading.Thread(target=load, name="whistle-model-loader", daemon=True)
            self._whistle_thread.start()

    def configure_voz(self, runtime, idle_minutes):
        """Apply the Voz settings now, or as soon as the current load or recording ends."""
        self._voz_runtime, self._voz_idle_seconds = runtime, idle_minutes * 60
        self._settle_voz_later()

    def release_voz(self):
        """Unload Voz now, or as soon as its current load or recording ends."""
        self._voz_wanted = self._voz_idle_unloaded = False
        self._settle_voz_later()

    def remove_download(self, modes, delete):
        """Serialize cache changes with engine loading and unloading."""
        if not self._voz_start_lock.acquire(timeout=1):
            raise RuntimeError("Wait for the model to finish loading, then try again.")
        try:
            if self._closed or not self._worker_done.is_set():
                raise RuntimeError("Finish the current transcription first.")
            if self._voz_wanted and self._model in modes:
                raise RuntimeError("Switch to a different speech model first.")
            if self._voz_engine is not None and self._loaded_model in modes:
                if self._voz_idle_timer:
                    self._voz_idle_timer.cancel()
                    self._voz_idle_timer = None
                self._discard_voz()
            delete()
        finally:
            self._voz_start_lock.release()

    def _settle_voz_later(self):
        if self._voz_engine is not None:  # a load in progress settles itself when it ends
            # A load can hold the lock for minutes; neither the GUI nor a finished recording may wait for it.
            threading.Thread(target=self._settle_voz, name="voz-release", daemon=True).start()

    def _settle_voz(self, idle=False):
        """Unload Voz when unselected or idle, reload it on a new runtime, or restart the idle timer."""
        with self._voz_start_lock:
            if self._voz_idle_timer:
                self._voz_idle_timer.cancel()
                self._voz_idle_timer = None
            engine = self._voz_engine
            if self._closed or engine is None or not self._worker_done.is_set():
                return
            reload = self._voz_wanted and not idle
            if reload and (self._loaded_model, self._voz_loaded_runtime) == (self._model, self._voz_runtime):
                if self._voz_idle_seconds:
                    self._voz_idle_timer = threading.Timer(self._voz_idle_seconds, self._settle_voz, kwargs={"idle": True})
                    self._voz_idle_timer.daemon = True
                    self._voz_idle_timer.start()
                return
            self._voz_idle_unloaded = self._voz_wanted and idle
            label = LABELS[self._loaded_model]
            del engine
            self._discard_voz()
        if reload:
            try:
                self._start_voz()
            except Exception as exc:
                self.model_status.emit(self._model, "error", f"{LABELS[self._model]} could not load: {exc}", -1)
            else:
                self._settle_voz()
            return
        self.model_status.emit(self._loaded_model, "idle", f"{label} is unloaded to free memory. It reloads when you need it.", -1)

    def prepare_voz(self, model=None):
        if self._closed:
            return
        self._voz_wanted = True
        self._model = model or self._model
        if self._voz_ready and self._voz_engine is not None:
            if (self._loaded_model, self._voz_loaded_runtime) == (self._model, self._voz_runtime):
                self.model_status.emit(self._model, "ready", self._voz_ready_text(), 100)
            else:
                self._settle_voz_later()
            return
        if self._voz_prepare_thread and self._voz_prepare_thread.is_alive():
            return

        def load():
            try:
                self._start_voz()
                self._settle_voz()
            except Exception as exc:
                self.model_status.emit(self._model, "error", f"{LABELS[self._model]} could not load: {exc}", -1)

        self._voz_prepare_thread = threading.Thread(target=load, name="voz-model-loader", daemon=True)
        self._voz_prepare_thread.start()

    def _voz_ready_text(self):
        from .voz import PROVIDER_LABELS
        runtime = PROVIDER_LABELS.get(getattr(self._voz_engine, "provider", None), "CPU")
        return f"{LABELS[self._loaded_model]} is ready for your next recording ({runtime})."

    def _wait_for_whistle(self):
        self.prepare_whistle()
        if not self._whistle_ready.is_set():
            self.partial.emit("Loading Whistle on CPU...")
        while not self._whistle_ready.wait(0.1):
            if self._closed:
                raise RuntimeError("Neyra is shutting down.")
        if self._whistle_load_error is not None:
            raise RuntimeError(f"Whistle failed to load: {self._whistle_load_error}")

    def run(self, chunks, keywords=(), model="whistle", meeting_options=None):
        if self._closed:
            raise RuntimeError("Neyra is shutting down.")
        if model != "whistle" and model not in LABELS:
            raise ValueError(f"Unknown transcription engine: {model}")
        if meeting_options is not None and model not in ("voz", "cohere"):
            raise ValueError("Meeting word timestamps require Voz or Cohere, and Align.")
        if self.thread and self.thread.is_alive():
            # A completion signal can reach the UI just before Python marks its
            # worker thread as exited. Join that completed worker before reuse.
            if self._worker_done.is_set():
                self.thread.join()
            else:
                raise RuntimeError("Transcription already running")

        self.meeting_result = None
        def worker():
            result = None
            failure = None
            try:
                if model in LANGUAGES:
                    engine = self._start_voz(model)
                    result = engine.stream(chunks, keywords, self.partial.emit)
                elif model in LABELS:
                    result = self._run_voz(chunks, meeting_options=meeting_options, model=model)
                else:
                    self._wait_for_whistle()
                    with WHISTLE_LOCK:
                        result = self._run_whistle(chunks, keywords)
            except Exception as exc:
                failure = f"{type(exc).__name__}: {exc}"
            finally:
                self._worker_done.set()
            if failure is not None:
                self.model_status.emit(model, "error", failure, -1)
                self.failed.emit(failure)
            else:
                ready = self._voz_ready and self._voz_wanted if model in LABELS else self._whistle_ready.is_set() and self._whistle_load_error is None
                if ready:
                    self.model_status.emit(model, "ready", self._voz_ready_text() if model in LABELS else "Whistle is ready for another recording.", 100)
                self.finished.emit(result or "")
            self._settle_voz_later()

        worker_name = f"{model}-inference"
        self._worker_done.clear()
        self.thread = threading.Thread(target=worker, name=worker_name, daemon=True)
        self.thread.start()

    def _run_whistle(self, chunks, keywords=()):
        """Transcribe the recording as soon as each window is complete.

        Calling the model once per window instead of once per second of live
        audio is what keeps a long dictation faster than real time: the native
        streaming call re-encodes the audio it has kept on every pass.
        """
        import needle
        engine = needle.Whistle()
        committed = []
        buffer = np.zeros(0, np.float32)

        def commit(window):
            if float(np.mean(window ** 2)) < SILENCE:
                return
            text = str(engine.transcribe(window, language=LANGUAGE, keywords=keywords).get("text") or "").strip()
            if text:
                committed.append(text)
                self.partial.emit(" ".join(committed))

        while True:
            item = chunks.get()
            if item is None:
                break
            samples = np.asarray(item, dtype=np.float32)
            if len(samples):
                buffer = np.concatenate((buffer, samples))
            end = window_end(buffer)
            while end is not None:
                commit(buffer[:end])
                buffer = buffer[end:]
                end = window_end(buffer)
        if len(buffer):
            commit(buffer)
        return " ".join(committed).strip()

    def _run_voz(self, chunks, meeting_options=None, model="voz"):
        label = LABELS[model]
        if self._voz_idle_unloaded and self._model == model:
            self.prepare_voz()  # reload while the user is still speaking
        audio_directory = tempfile.TemporaryDirectory(prefix="neyra-audio-")
        audio_path = Path(audio_directory.name) / "recording.wav"
        try:
            with wave.open(str(audio_path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(SAMPLE_RATE)
                has_audio = False
                while True:
                    item = chunks.get()
                    if item is None:
                        break
                    samples = np.asarray(item, dtype=np.float32)
                    if len(samples):
                        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
                        wav.writeframes(pcm.tobytes())
                        has_audio = True
                    self.partial.emit(f"{label} will show the transcript after recording stops...")
            if not has_audio:
                return ""
            source_path = audio_path
            clean_path = audio_path.with_name(audio_path.stem + "-clean.wav")
            with wave.open(str(audio_path), "rb") as recorded:
                duration = recorded.getnframes() / recorded.getframerate()
            if meeting_options is not None:
                self.partial.emit("Checking local meeting models...")
                check = self.meeting_models.request({"operation": "check"}, timeout=15)
                required = {"align"}
                required.update(name for name, option in (("clear", "cleanup"), ("who", "speakers"), ("gist", "organize")) if meeting_options.get(option))
                if not required.issubset(set(check.get("capabilities", []))):
                    raise RuntimeError("Meeting runtime is missing Python model components. Update or reinstall Neyra, then retry.")
                if meeting_options.get("cleanup"):
                    self.partial.emit("Cleaning meeting audio with Clear...")
                    self.meeting_models.request({"operation": "enhance", "path": str(audio_path), "output_path": str(clean_path)}, self.partial.emit)
                    if not clean_path.is_file():
                        raise RuntimeError("Clear did not produce a cleaned recording.")
                    source_path = clean_path
            engine = self._start_voz(model)
            self.model_status.emit(model, "transcribing", f"Transcribing with {label}...", 0)
            def progress(fraction):
                percent = round(fraction * 100)
                self.model_status.emit(model, "transcribing", f"Transcribing with {label} · {percent}%", percent)
                self.partial.emit(f"Transcribing with {label}... {percent}%")
            # Voz always times its words; Cohere does the extra work only for meetings.
            extra = {"words": True} if model == "cohere" and meeting_options is not None else {}
            result = engine.transcribe(source_path, progress, **extra)
            for event in [dict(result, event="result")]:
                if event["event"] == "result":
                    text = str(event.get("text", "")).strip()
                    if meeting_options is not None and text:
                        words = validated_words(event.get("words"), duration)
                        if not words:
                            raise RuntimeError(f"{label} returned speech without word timestamps. Update Neyra and retry.")
                        self.partial.emit("Refining word timestamps with Align...")
                        analysis = self.meeting_models.request({
                            "operation": "analyze", "path": str(source_path), "words": words,
                            "speakers": bool(meeting_options.get("speakers")),
                            "organize": bool(meeting_options.get("organize")), "language": meeting_options.get("language", "en"),
                        }, self.partial.emit)
                        aligned = validated_words(analysis.get("words"), duration)
                        if [word["text"] for word in aligned] != [word["text"] for word in words]:
                            raise RuntimeError("Align returned a different word sequence.")
                        if meeting_options.get("speakers"):
                            label_words(aligned, analysis.get("turns"))
                        topics = analysis.get("topics", [])
                        if not isinstance(topics, list) or any(not isinstance(topic, dict) or not isinstance(topic.get("name"), str) or not isinstance(topic.get("slug"), str) for topic in topics):
                            raise ValueError("Gist returned invalid topics.")
                        self.meeting_result = {
                            "text": text, "words": aligned, "topics": topics,
                            "title": suggested_title(text) if meeting_options.get("organize") else "",
                            "speaker_labels": bool(meeting_options.get("speakers")),
                            "audio_cleanup": bool(meeting_options.get("cleanup")),
                            "timestamp_model": "align", "language": meeting_options.get("language", "en"),
                        }
                    return text
                elif event["event"] in ("error", "fatal"):
                    raise RuntimeError(f"{label} failed: {event.get('message', 'Unknown model error')}")
        except Exception:
            self._discard_voz()
            raise
        finally:
            audio_directory.cleanup()

    def _start_voz(self, model=None):
        with self._voz_start_lock:
            if self._closed:
                raise RuntimeError("Neyra is shutting down.")
            model = model or self._model
            if self._loaded_model != model:
                self._discard_voz()
            if self._voz_engine is None:
                if model in LANGUAGES:
                    from functools import partial
                    from .tinyasr import AUTO, AutoEngine, TinyEngine
                    Engine = partial(AutoEngine if model in AUTO else TinyEngine, model)
                elif model == "cohere":
                    from .cohere import CohereEngine as Engine
                else:
                    from .voz import VozEngine as Engine
                runtime = self._voz_runtime
                engine = Engine(lambda state, detail, progress: self.model_status.emit(model, state, detail, progress),
                                self._voz_closed, device=runtime)
                if self._closed:
                    engine.close()
                    raise RuntimeError("Neyra is shutting down.")
                self._voz_engine, self._voz_loaded_runtime, self._loaded_model = engine, runtime, model
                self._voz_idle_unloaded = False
            self._voz_ready = True
            self.model_status.emit(model, "ready", self._voz_ready_text(), 100)
            return self._voz_engine

    def _discard_voz(self):
        self._voz_ready = False
        engine, self._voz_engine = self._voz_engine, None
        if engine:
            engine.close()
            if not self._closed:
                # The engine shares this event; a set one would abort every later load.
                self._voz_closed = threading.Event()

    def close(self):
        self._closed = True
        self._voz_closed.set()
        if self._voz_idle_timer:
            self._voz_idle_timer.cancel()
        self.meeting_models.close()
        self._discard_voz()
        from .model_usage import close as close_model_usage
        close_model_usage()
