from pathlib import Path
import tempfile
import unittest

from tools.install_ui_plugins import install_ui_plugins


class DesktopPluginPackagingTests(unittest.TestCase):
    def test_plugin_sources_override_host_entries_and_keep_native_plugins_separate(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            package = Path(temp) / "package"
            for name in ("plugins/shared.py", "plugins/gacha.py", "app/plugins/shared.py",
                         "app/plugins/editor.py", "app/plugins/_helper.py", "plugins/notes.txt"):
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding="utf-8")
            native = package / "plugins/win-x64/native.dll"
            native.parent.mkdir(parents=True)
            native.write_bytes(b"native")
            manifest = package / "file_list.txt"
            manifest.write_bytes(b"./MAH.exe\r\n./app\\plugins/obsolete.py\r\n./app/plugins/shared.py\r\n")

            for _ in range(2):
                install_ui_plugins(source, package)
                installed = package / "app/plugins"
                self.assertEqual({p.name for p in installed.iterdir()}, {"shared.py", "gacha.py", "editor.py"})
                self.assertEqual((installed / "shared.py").read_text(encoding="utf-8"), "app/plugins/shared.py")
                self.assertEqual(native.read_bytes(), b"native")
                self.assertEqual(manifest.read_text(encoding="utf-8").splitlines(), [
                    "./MAH.exe", "./app/plugins/editor.py", "./app/plugins/gacha.py", "./app/plugins/shared.py",
                ])
