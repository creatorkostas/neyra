"""Build/runtime agreement for native libraries and bundled Voz resources."""
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from neyra import stt
from scripts import build


class BuildPackagingTests(unittest.TestCase):
    def test_pinned_engine_wheel_for_each_release_platform(self):
        for tag, suffix in (("win_amd64", ".dll"), ("macosx_11_0_arm64", ".dylib"),
                            ("manylinux2014_x86_64", ".so")):
            with self.subTest(tag=tag), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                wheel = root / "engine.whl"
                with zipfile.ZipFile(wheel, "w") as archive:
                    archive.writestr(f"needle/libneedle3{suffix}", b"native library")
                with patch("needle.agent.fetch._platform_tag", return_value=tag), \
                        patch("huggingface_hub.hf_hub_download", return_value=wheel) as download:
                    build.fetch_engine(root)
                download.assert_called_once_with(
                    repo_id="Cactus-Compute/needle3",
                    filename=f"python/cactus_needle-3.3.2-py3-none-{tag}.whl",
                    revision="d6c7d6a2e9655505e0f8e23339356dd1705900eb",
                )
                self.assertEqual((root / f"libneedle{suffix}").read_bytes(), b"native library")

    def build_command(self, root, platform, *options):
        mode = "--standalone" if platform == "darwin" else "--onefile"
        with patch.object(build, "ROOT", root), patch.object(build, "ASSETS", root / "assets"), \
                patch.object(build, "run") as run, patch("neyra.bundled.configure_bundled_runtime"), \
                patch.object(sys, "platform", platform), patch.object(sys, "argv", ["build.py", mode, "--skip-download", *options]):
            build.main()
        return run.call_args.args

    def test_compiler_parallelism(self):
        with tempfile.TemporaryDirectory() as folder:
            for cores, options, expected in [(None, (), 1), (2, (), 2), (16, (), 4),
                                             (8, ("--jobs=1",), 1), (8, ("--jobs=-2",), -2)]:
                with self.subTest(cores=cores, options=options), patch.object(build.os, "cpu_count", return_value=cores):
                    command = self.build_command(Path(folder), "linux", *options)
                    self.assertEqual([arg for arg in command if arg.startswith("--jobs=")], [f"--jobs={expected}"])

    def test_bundles_generated_schemas_and_onnx_helpers_as_bytecode(self):
        with tempfile.TemporaryDirectory() as folder:
            for platform in ("linux", "darwin", "win32"):
                command = self.build_command(Path(folder), platform)
                self.assertIn("--include-package=ai_edge_litert", command)
                for module in ("ai_edge_litert.descriptor_pb2", "ai_edge_litert.schema_py_generated",
                               "onnx.backend", "onnx.reference", "onnxruntime.transformers",
                               "onnxruntime.quantization", "onnxruntime.tools"):
                    self.assertIn(f"--noinclude-custom-mode={module}:bytecode", command)

    def test_shader_data_avoids_executable_name(self):
        with tempfile.TemporaryDirectory() as folder:
            for platform in ("linux", "darwin", "win32"):
                command = self.build_command(Path(folder), platform)
                self.assertIn("--include-data-dir=neyra/voz_shaders=assets/voz_shaders", command)
                self.assertNotIn("--include-package-data=neyra", command)

    def test_native_onnx_libraries_are_not_also_included_as_package_data(self):
        with tempfile.TemporaryDirectory() as folder:
            for platform in ("linux", "darwin", "win32"):
                with self.subTest(platform=platform):
                    command = self.build_command(Path(folder), platform)
                    self.assertIn("--include-package=onnxruntime", command)
                    self.assertNotIn("--include-package-data=onnxruntime", command)

    def test_build_no_longer_bundles_node(self):
        with tempfile.TemporaryDirectory() as folder:
            for platform in ("linux", "darwin", "win32"):
                command = self.build_command(Path(folder), platform)
                self.assertFalse(any("node_modules" in str(arg) or ".mjs" in str(arg) for arg in command))
                self.assertIn("--include-package=neyra", command)
