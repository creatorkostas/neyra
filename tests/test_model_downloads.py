import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from neyra.model_downloads import catalog, inventory, remove_pack
from neyra.speech import PiperSpeech, VOICE
from neyra.stt import Transcriber


class ModelDownloadsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.shared = next(p for p in catalog() if "tiny_en" in p.modes)

    def create(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test")
        return path

    def test_shared_pack_and_partial_voice(self):
        self.assertEqual(
            self.shared.modes,
            {
                "tiny_auto_el_en",
                "tiny_auto",
                "tiny_en",
                "tiny_es",
                "tiny_it",
                "tiny_pt",
            },
        )
        voice = next(p for p in catalog() if p.voice == VOICE)
        a = self.create(self.shared.files[0])
        b = self.create(voice.files[0])
        other = self.create(voice.files[0].parent / "notes.txt")
        downloads = dict(inventory(self.root))
        self.assertEqual(set(downloads), {self.shared, voice})
        self.assertEqual(downloads[voice][voice.files[0]][0], 4)
        remove_pack(self.root, voice, downloads[voice])
        self.assertFalse(b.exists())
        self.assertTrue(a.exists() and other.exists())

    def test_changed_file_is_kept(self):
        path = self.create(self.shared.files[0])
        [(pack, snapshot)] = inventory(self.root)
        path.write_bytes(b"replacement")
        with self.assertRaises(RuntimeError):
            remove_pack(self.root, pack, snapshot)
        self.assertTrue(path.exists())

    def test_linked_folder_is_rejected(self):
        file = self.create(self.shared.files[0])
        [(pack, snapshot)] = inventory(self.root)
        other = file.parent.rename(self.root / "other")
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(other), str(file.parent))
        else:
            file.parent.symlink_to(other, target_is_directory=True)
        voice = next(p for p in catalog() if p.voice == VOICE)
        self.create(voice.files[0])
        errors = []
        self.assertEqual(list(dict(inventory(self.root, errors.append))), [voice])
        self.assertTrue(errors)
        with self.assertRaises(OSError):
            remove_pack(self.root, pack, snapshot)
        self.assertTrue((other / file.name).exists())

    def test_transcriber_busy_and_unload(self):
        engine = Transcriber()
        self.addCleanup(engine.close)
        delete = Mock()
        engine._worker_done.clear()
        try:
            with self.assertRaises(RuntimeError):
                engine.remove_download(self.shared.modes, delete)
        finally:
            engine._worker_done.set()
        engine._model = engine._loaded_model = "tiny_auto_el_en"
        engine._voz_wanted = True
        with self.assertRaises(RuntimeError):
            engine.remove_download(self.shared.modes, delete)
        delete.assert_not_called()
        engine._voz_wanted = False
        loaded = engine._voz_engine = Mock()
        engine.remove_download(self.shared.modes, delete)
        loaded.close.assert_called_once()
        delete.assert_called_once()

    def test_voice_busy_and_unload(self):
        speech = PiperSpeech(self.root)
        self.addCleanup(speech.close)
        speech._voice = Mock()
        speech._loaded_voice_id = VOICE
        speech._busy = True
        with self.assertRaises(RuntimeError):
            speech.release_download(VOICE)
        speech._busy = False
        speech.release_download(VOICE)
        self.assertIsNone(speech._voice)
