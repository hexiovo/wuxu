"""Collect the installed distributions' notices and create the offline Windows archive."""

import importlib.metadata
from pathlib import Path
import shutil
import sys

project = Path(__file__).resolve().parents[1]
dist_path = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else project / "dist"
target = dist_path / "Wuxu"
notices = target / "licenses"
notices.mkdir(exist_ok=True)
shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python.txt")
for dist in importlib.metadata.distributions():
    name = dist.metadata["Name"]
    if name.lower() in {
        "pyinstaller",
        "pyinstaller-hooks-contrib",
        "altgraph",
        "pefile",
        "pywin32-ctypes",
    }:
        continue
    dest = notices / name
    for entry in dist.files or ():
        if ".." in entry.parts:
            continue
        if "licenses" in entry.parts or entry.name.upper().split(".")[0] in {
            "LICENSE",
            "COPYING",
            "NOTICE",
            "LICENSE-3RD-PARTY",
        }:
            path = dist.locate_file(entry)
            if path.is_file():
                out = dest / entry
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, out)
    dest.mkdir(exist_ok=True)
    info = dist.metadata
    (dest / "distribution.txt").write_text(
        "\n".join(
            filter(
                None,
                [
                    name + " " + dist.version,
                    info.get("License-Expression") or info.get("License"),
                    info.get("Home-page"),
                    *(info.get_all("Project-URL") or []),
                ],
            )
        ),
        encoding="utf-8",
    )
shutil.make_archive(
    str(dist_path / "Wuxu-Windows-x64"), "zip", dist_path, "Wuxu"
)
