"""CLI entry point that wraps yt-dlp inside the app.

In development the app runs ``python -m ongaku.ytdlp_cli`` and in the frozen
build ``OngakuDownloader.exe --yt-dlp`` delegates here, so both paths support
the internal ``--ongaku-dynamic-quality=<tier>`` flag used for adaptive audio
downloads.
"""
from __future__ import annotations

import sys

# Importing core applies the bundled FFmpeg PATH in the frozen app and sets up
# the same environment even when this CLI is invoked directly.
from . import core as _core  # noqa: F401


def run_cli(argv: list[str]) -> int:
    tier = "max"
    dynamic = False
    args: list[str] = []
    for token in argv:
        if token.startswith("--ongaku-dynamic-quality="):
            tier = token.split("=", 1)[1].strip().lower() or "max"
            dynamic = True
        else:
            args.append(token)
    if dynamic:
        from .adaptive import download_adaptive
        return download_adaptive(args, tier)
    import yt_dlp
    try:
        return int(yt_dlp.main(args) or 0)
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
