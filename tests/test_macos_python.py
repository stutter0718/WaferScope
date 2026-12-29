"""Offline tests for macOS Python runtime selection."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "scripts" / "build_macos_release.py"
spec = importlib.util.spec_from_file_location("build_macos_release", script)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

ARM = "aarch64-apple-darwin"
INTEL = "x86_64-apple-darwin"
STANDARD = f"cpython-3.13.18+20261215-{ARM}-install_only_stripped.tar.gz"
FREE_THREADED = STANDARD.replace("-install_only", "-freethreaded-install_only")


class PythonSelectionTests(unittest.TestCase):
    def test_standard_selected_regardless_of_release_order(self):
        for names in ([FREE_THREADED, STANDARD], [STANDARD, FREE_THREADED]):
            self.assertEqual(build.select_python_archive(names, ARM), STANDARD)

    def test_no_fallback_to_experimental_or_wrong_architecture(self):
        names = [FREE_THREADED, STANDARD.replace(ARM, INTEL),
                 STANDARD.replace("3.13.18", "3.13.19rc1"), STANDARD + ".part"]
        self.assertIsNone(build.select_python_archive(names, ARM))

    def test_numeric_patch_order_and_stripped_preference(self):
        names = [STANDARD.replace("3.13.18", "3.13.9"), STANDARD.replace("_stripped", ""),
                 STANDARD.replace("3.13.", "3.14."), STANDARD]
        self.assertEqual(build.select_python_archive(names, ARM), STANDARD)

    def test_intel_standard_fallback(self):
        fallback = STANDARD.replace(ARM, INTEL).replace("3.13.", "3.12.").replace("_stripped", "")
        self.assertEqual(build.select_python_archive([STANDARD, fallback], INTEL), fallback)

    def test_cache_ignores_experimental_runtime(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(build, "CACHE_DIR", Path(folder)):
            (Path(folder) / FREE_THREADED).touch()
            with patch.object(build.urllib.request, "urlopen", side_effect=RuntimeError("fetch")):
                with self.assertRaisesRegex(RuntimeError, "fetch"):
                    build.download_relocatable_python(ARM)
                standard = Path(folder) / STANDARD
                standard.touch()
                self.assertEqual(build.download_relocatable_python(ARM), standard)
