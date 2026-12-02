"""Stage the desktop UI plugins and their file-list entries in a MAH build."""

import shutil
import sys
from pathlib import Path


def install_ui_plugins(source: Path, package: Path) -> None:
    plugins = {}
    for directory in (source / "plugins", source / "app/plugins"):
        for script in sorted(directory.glob("*.py")):
            if script.is_file() and not script.name.startswith("_"):
                plugins[script.name.casefold()] = script
    if not plugins:
        raise ValueError(f"No desktop UI plugins found in {source}")

    destination = package / "app/plugins"
    destination.mkdir(parents=True, exist_ok=True)
    manifest = package / "file_list.txt"
    entries = manifest.read_text(encoding="utf-8").splitlines() if manifest.exists() else []
    # Older host archives list their bundled plugins using mixed Windows and POSIX separators.
    entries = [
        entry for entry in entries
        if not entry.replace("\\", "/").removeprefix("./").casefold().startswith("app/plugins/")
    ]
    for name in sorted(plugins):
        script = plugins[name]
        shutil.copy2(script, destination / script.name)
        entries.append(f"./app/plugins/{script.name}")
    manifest.write_text("\n".join(entries) + "\n", encoding="utf-8")


if __name__ == "__main__":
    source, package = sys.argv[1:]
    install_ui_plugins(Path(source), Path(package))
