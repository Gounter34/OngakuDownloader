# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-folder build for OngakuDownloader.

FFmpeg and the PO token provider are not packed here: the build script copies
them next to the executable under ``tools/``. Node.js is downloaded by the app
on first use. Only the yt-dlp YouTube extractor family is bundled; the rest of
the extractors are reachable through yt-dlp's lazy loader and omitted on
purpose to keep the package small.
"""
import importlib.util
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(os.environ.get("ONGAKU_SPEC_ROOT") or SPECPATH).resolve().parent

datas = [
    (str(ROOT / "VERSION"), "."),
    (str(ROOT / "static"), "static"),
    (str(ROOT / "templates"), "templates"),
    (str(ROOT / "README.md"), "."),
]

# yt-dlp looks for third-party plugins by scanning yt_dlp_plugins folders on
# disk, so the provider plugin modules are shipped as plain data files too.
plugin_spec = importlib.util.find_spec("yt_dlp_plugins")
if plugin_spec and plugin_spec.submodule_search_locations:
    for location in plugin_spec.submodule_search_locations:
        plugin_dir = Path(location)
        for source in plugin_dir.rglob("*.py"):
            target = Path("yt_dlp_plugins") / source.relative_to(plugin_dir).parent
            datas.append((str(source), str(target)))

binaries = []
hiddenimports = [
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "webview.platforms.win32",
    "clr_loader",
    "pythonnet",
    "yt_dlp_plugins.extractor.getpot_bgutil",
    "yt_dlp_plugins.extractor.getpot_bgutil_http",
    "yt_dlp_plugins.extractor.getpot_bgutil_script",
    "yt_dlp.extractor.lazy_extractors",
    "yt_dlp.extractor.extractors",
    "yt_dlp.extractor.common",
    "yt_dlp.extractor.generic",
    "yt_dlp.extractor.openload",
    "yt_dlp.extractor.adobepass",
    "yt_dlp.extractor.afreecatv",
]
hiddenimports += collect_submodules("yt_dlp.extractor.youtube")
hiddenimports += collect_submodules("yt_dlp_ejs")
hiddenimports += collect_submodules("webview", filter=lambda name: not any(
    platform in name for platform in ("platforms.cef", "platforms.gtk", "platforms.qt",
                                      "platforms.android", "platforms.cocoa", "platforms.mshtml")
))
for package in ("flask", "werkzeug", "jinja2", "mutagen", "ytmusicapi"):
    hiddenimports += collect_submodules(package)

# Runtime assets of yt-dlp-ejs (solver JS files) and ytmusicapi (gettext
# locales: without locales/<lang>/LC_MESSAGES/base.mo lyrics lookup fails).
datas += collect_data_files("yt_dlp_ejs")
datas += collect_data_files("ytmusicapi")

# Packages with native DLLs. Their Python sources go to the PYZ archive, so
# the .py copies collected as data are dropped (they would be duplicated).
for package in ("curl_cffi", "pythonnet", "clr_loader"):
    try:
        package_datas, package_binaries, package_hidden = collect_all(package)
    except Exception:
        continue
    datas += [(src, dst) for src, dst in package_datas if not src.lower().endswith(".py")]
    binaries += package_binaries
    hiddenimports += package_hidden

a = Analysis(
    [str(ROOT / "desktop.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "_tkinter",
        "tcl",
        "tk",
        "PIL.ImageTk",
        "webview.platforms.cef",
        "webview.platforms.gtk",
        "webview.platforms.qt",
        "webview.platforms.android",
        "webview.platforms.cocoa",
        "webview.platforms.mshtml",
        "pytest",
        "setuptools",
        "pip",
        "wheel",
    ],
    noarchive=False,
    optimize=0,
)

# Ongaku only handles YouTube URLs. Keep the YouTube extractor family (plus
# the shared helpers) and drop the ~900 other site extractors that were pulled
# in statically by yt_dlp.extractor.
ALLOWED_EXTRACTORS = (
    "yt_dlp.extractor.youtube",
    "yt_dlp.extractor.common",
    "yt_dlp.extractor.generic",
    "yt_dlp.extractor.openload",
    "yt_dlp.extractor.lazy_extractors",
    "yt_dlp.extractor.extractors",
    # Statically imported by yt_dlp/__init__.py and yt_dlp/downloader/soop.py.
    "yt_dlp.extractor.adobepass",
    "yt_dlp.extractor.afreecatv",
)


def _keep_pure(entry):
    name = entry[0]
    if not name.startswith("yt_dlp.extractor."):
        return True
    return any(name == prefix or name.startswith(prefix + ".") for prefix in ALLOWED_EXTRACTORS)


a.pure = [entry for entry in a.pure if _keep_pure(entry)]
pyz = PYZ(a.pure)

version_file = ROOT / "build" / "version_info.txt"
if not version_file.exists():
    version_file = ROOT / "packaging" / "version_info.txt"

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OngakuDownloader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ROOT / "packaging" / "app.ico"),
    version=str(version_file),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="OngakuDownloader",
)
