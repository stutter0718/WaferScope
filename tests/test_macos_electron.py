"""Offline regression tests for the macOS Electron repair step."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "scripts" / "build_macos_release.py"
spec = importlib.util.spec_from_file_location("build_macos_release", script)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class ElectronRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.package = Path(tmp.name)
        (self.package / "package.json").write_text('{"version":"35.7.5"}')
        self.dist = self.package / "dist"
        self.contents = self.dist / "Electron.app" / "Contents"
        self.contents.mkdir(parents=True)
        self.marker = self.package / "path.txt"

    def test_healthy_app_only_needs_marker(self):
        with patch.object(build, "check_electron") as check, patch.object(build, "download_electron") as get:
            app = build.ensure_electron(self.package, "arm64")
            check.assert_called_once_with(self.dist, "35.7.5", "arm64")
            get.assert_not_called()
        self.assertEqual(app, self.contents.parent)
        self.assertEqual(self.marker.read_text(), build.ELECTRON_BIN)

    def test_truncated_plist_and_failed_download_keep_old_files(self):
        plist = self.contents / "Info.plist"
        plist.write_bytes(b'<?xml version="1.0"?><plist>')
        with patch.object(build, "download_electron", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                build.ensure_electron(self.package, "arm64")
        self.assertEqual(plist.read_bytes(), b'<?xml version="1.0"?><plist>')
        self.assertFalse(self.marker.exists())

    def test_incomplete_extraction_keeps_old_dist(self):
        old = self.contents / "original"
        old.touch()
        with patch.object(build, "download_electron", return_value=Path("test.zip")), \
                patch.object(build, "run_cmd") as extract:
            with self.assertRaises(FileNotFoundError):
                build.ensure_electron(self.package, "x64")
            extract.assert_called_once()
        self.assertTrue(old.exists())
        self.assertFalse(self.marker.exists())
