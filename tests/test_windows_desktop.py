import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


@unittest.skipUnless(sys.platform == "win32", "Windows desktop integration")
class WindowsDesktopTest(unittest.TestCase):
    def setUp(self):
        from desktop.windows import DesktopActions

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.photoshop = self.root / "Photoshop custom"
        self.photoshop.mkdir()
        self.executable = self.photoshop / "Photoshop.exe"
        self.executable.touch()
        self.window = Mock()
        self.window.get_current_url.return_value = "http://127.0.0.1:8765/"
        self.webview = SimpleNamespace(windows=[self.window], FileDialog=SimpleNamespace(FOLDER=2))
        self.shelf = Mock()
        self.preferences = {}
        self.shelf.store.setting.side_effect = lambda key: self.preferences.get(key, "")
        self.shelf.store.save_setting.side_effect = self.preferences.__setitem__
        self.actions = DesktopActions(self.webview, "http://127.0.0.1:8765/", self.shelf)

    def test_photoshop_setting_and_launch(self):
        with patch("desktop.windows.detect_photoshop", return_value=None):
            self.assertFalse(self.actions.photoshop_settings()["available"])

        self.window.create_file_dialog.return_value = (str(self.photoshop),)
        self.assertEqual(self.actions.choose_photoshop_folder(), {
            "manual": True, "directory": str(self.photoshop), "available": True,
        })
        self.window.create_file_dialog.return_value = (str(self.root),)
        with self.assertRaises(ValueError):
            self.actions.choose_photoshop_folder()
        self.assertTrue(self.actions.photoshop_settings()["manual"])

        source = self.root / "中文设计 01.psb"
        source.touch()
        self.shelf.entry.return_value = SimpleNamespace(doc=SimpleNamespace(path=source), source_unverified=False)
        with patch("desktop.windows.launch_photoshop") as launch:
            self.assertTrue(self.actions.open_in_photoshop("current-document"))
            launch.assert_called_once_with(self.executable, source)
            self.shelf.entry.return_value.source_unverified = True
            with self.assertRaises(ValueError):
                self.actions.open_in_photoshop("current-document")

        with patch("desktop.windows.detect_photoshop", return_value=self.executable):
            self.assertEqual(self.actions.set_automatic_photoshop(), {
                "manual": False, "directory": str(self.photoshop), "available": True,
            })

    def test_folder_drop_uses_the_absolute_native_path(self):
        folder = self.root / "设计 文件夹"
        folder.mkdir()
        dropped = {"dataTransfer": {"files": [{"name": folder.name, "pywebviewFullPath": str(folder)}]}}
        self.actions._folder_dropped(dropped)
        self.window.evaluate_js.assert_called_once_with(f"openDroppedFolder({json.dumps(str(folder))})")

        self.window.evaluate_js.reset_mock()
        dropped["dataTransfer"]["files"].append({"name": self.executable.name,
                                                 "pywebviewFullPath": str(self.executable)})
        self.actions._folder_dropped(dropped)
        self.window.evaluate_js.assert_called_once_with('openDroppedFolder("")')
