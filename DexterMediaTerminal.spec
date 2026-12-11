# -*- mode: python ; coding: utf-8 -*-

from importlib.metadata import distribution, PackageNotFoundError
from pathlib import Path
import os
import sys


def license_files():
    for name in ("pyinstaller", "yt-dlp", "requests", "urllib3", "certifi",
                 "idna", "charset-normalizer", "imageio-ffmpeg", "packaging"):
        try:
            package = distribution(name)
        except PackageNotFoundError:
            continue
        for path in package.files or ():
            if ".dist-info" in str(path) and path.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                yield str(package.locate_file(path)), f"licenses/{name}"

    for path, name in (
        (Path(sys.base_prefix) / "LICENSE.txt", "Python"),
        (Path(sys.base_prefix) / "tcl" / "tk8.6" / "license.terms", "Tk"),
    ):
        if path.is_file():
            yield str(path), f"licenses/{name}"


a = Analysis(
    ["desktop.py"],
    datas=[("LICENSE", "licenses/DexterMediaTerminal"),
           ("build/FFmpeg-COPYING.GPLv3", "licenses/FFmpeg"),
           ("THIRD_PARTY.md", "."), *license_files()],
)
pyz = PYZ(a.pure)
portable = os.environ.get("DEXTER_PORTABLE") == "1"
exe = EXE(
    pyz, a.scripts, a.binaries if portable else [], a.datas if portable else [], [],
    name="DexterMediaTerminal-Windows-x64",
    exclude_binaries=not portable,
    console=False,
    upx=False,
)
if not portable:
    coll = COLLECT(exe, a.binaries, a.datas, name="DexterMediaTerminal-Windows-x64", upx=False)
