import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ENTRY = str(Path(__file__).resolve().parent.parent / "run_neyra.py")


class EntryPointTests(unittest.TestCase):
    def test_a_windowed_build_gets_writable_output_streams(self):
        def app():
            sys.stdout.write("progress")
            sys.stderr.write("progress")

        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None), \
                patch.object(sys, "argv", ["neyra"]), patch("neyra.main.main", app), \
                patch("neyra.bundled.configure_bundled_runtime"):
            runpy.run_path(ENTRY, run_name="__main__")
            sys.stdout.close()
            sys.stderr.close()


if __name__ == "__main__":
    unittest.main()
