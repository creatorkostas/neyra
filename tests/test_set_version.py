import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.set_version import ROOT, next_version, stamp


class SetVersionTests(unittest.TestCase):
    def test_next_version(self):
        self.assertEqual(next_version("0.1.5", ["v0.1.4", "v0.1.5"]), "0.1.6")
        self.assertEqual(next_version("0.1.5", ["v0.1.9", "v0.1.10"]), "0.1.11")
        self.assertEqual(next_version("0.2.0", ["v0.1.10"]), "0.2.0")
        self.assertEqual(next_version("0.1.5", ["v0.1.6"], ["v0.1.6"]), "0.1.6")

    def test_stamp_updates_every_version_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "neyra").mkdir()
            names = ("pyproject.toml", "neyra/version.py", "uv.lock")
            for name in names:
                shutil.copy(ROOT / name, root / name)
            stamp("9.8.7", root)
            for name in names:
                self.assertIn('"9.8.7"', (root / name).read_text(encoding="utf-8"), name)
