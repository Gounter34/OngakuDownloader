"""OngakuDownloader entry point and compatibility facade.

The implementation lives in the ``ongaku`` package:
``core`` (paths, tools, PO token provider), ``manifest`` (download registry),
``lyrics``, ``ytdlp`` (command builders/preflight), ``jobs`` (queue) and
``webapp`` (Flask routes). This module re-exports the previous public names so
existing scripts, tests and ``python app.py`` keep working.
"""
from __future__ import annotations

import subprocess  # noqa: F401  (kept patchable as app.subprocess)
import sys
import threading
from pathlib import Path

import yt_dlp  # noqa: F401  (kept patchable as app.yt_dlp)

from ongaku import core, jobs as jobs_module, lyrics as lyrics_module
from ongaku import manifest as manifest_module, updater as updater_module
from ongaku import webapp as webapp_module, ytdlp as ytdlp_module
from ongaku.core import *  # noqa: F401,F403
from ongaku.jobs import *  # noqa: F401,F403
from ongaku.lyrics import *  # noqa: F401,F403
from ongaku.manifest import *  # noqa: F401,F403
from ongaku.ytdlp import *  # noqa: F401,F403
from ongaku.webapp import (  # noqa: F401
    app,
    cancel_download,
    diagnostics_log,
    download_status,
    health,
    index,
    manifest_check,
    manifest_inspect,
    open_folder,
    playlist,
    preview_track,
    select_folder,
    start_download,
    track_details,
    update_check,
    update_install,
)

# Canonical modules, handy for tests and debugging.
core = core
manifest = manifest_module
lyrics = lyrics_module
ytdlp = ytdlp_module
jobs_module_ref = jobs_module
webapp = webapp_module
updater = updater_module


def serve(port: int = 8766) -> None:
    """Run the local server with waitress and resume an interrupted queue."""
    from waitress import serve as waitress_serve

    jobs_module.resume_pending_job()
    waitress_serve(app, host="127.0.0.1", port=port, threads=8, _quiet=True)


if __name__ == "__main__":
    threading.Timer(1.0, core.open_local_app).start()
    serve()
