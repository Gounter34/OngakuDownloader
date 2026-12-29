"""Descarga adaptativa por canción: elige la mejor fuente disponible y
convierte a MP3/M4A/Opus con un bitrate acorde a esa fuente (sin inflarlo).
"""
from __future__ import annotations

import sys

import yt_dlp

from .quality import QUALITY_RATIOS

STANDARD_BITRATES = (48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
ENCODED_BITRATES = (64, 80, 96, 112, 128, 160, 192, 224, 256, 320)

# Factores de compensación al recodificar un Opus de YT Music a otro códec:
# MP3 es menos eficiente que Opus (necesita más bitrate para conservar la
# misma calidad); AAC está más cerca. Siempre proporcional a la fuente real.
FORMAT_BITRATE_FACTORS = {"mp3": 1.5, "m4a": 1.25, "aac": 1.25}


def _bitrate(fmt: dict) -> float:
    try:
        return float(fmt.get("abr") or fmt.get("tbr") or 0)
    except (TypeError, ValueError):
        return 0.0


def closest_standard_bitrate(value: float | None) -> int:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        number = 0.0
    if number <= 0:
        return 160
    return min(STANDARD_BITRATES, key=lambda bitrate: (abs(bitrate - number), -bitrate))


def output_bitrate_for(source_kbps: float | None, target_format: str) -> int:
    """Bitrate (kbps) to encode in `target_format` preserving an Opus source.

    Uses a proportional headroom over the real source bitrate, rounded *up* to
    the next standard bitrate and capped at 320. Examples:
      96 kbps Opus  -> MP3 160, M4A 128
      128 kbps Opus -> MP3 192, M4A 160
      160 kbps Opus -> MP3 256, M4A 224
      192 kbps Opus -> MP3 320, M4A 256
      48 kbps Opus  -> MP3 80,  M4A 64
    Opus target is copied as-is (no re-encode).
    """
    try:
        value = float(source_kbps or 0)
    except (TypeError, ValueError):
        value = 0.0
    target_format = (target_format or "opus").lower()
    if value <= 0:
        return closest_standard_bitrate(value)
    if target_format == "opus":
        return int(round(value))
    factor = FORMAT_BITRATE_FACTORS.get(target_format)
    if factor is None:
        return closest_standard_bitrate(value)
    wanted = value * factor
    for bitrate in ENCODED_BITRATES:
        if bitrate >= wanted:
            return bitrate
    return ENCODED_BITRATES[-1]


def _codec_label(fmt: dict, target_format: str = "") -> str:
    acodec = str(fmt.get("acodec") or "").lower()
    ext = str(fmt.get("ext") or target_format or "").lower()
    if acodec.startswith("opus") or ext == "opus":
        return "Opus"
    if "mp4a" in acodec or ext == "m4a":
        return "AAC"
    if "mp3" in acodec or ext == "mp3":
        return "MP3"
    return (acodec or ext or "audio").upper()


def _is_opus(fmt: dict) -> bool:
    return str(fmt.get("acodec") or "").startswith("opus")


def choose_audio_format(
    formats: list[dict] | None,
    target_format: str = "opus",
    tier: str = "max",
) -> tuple[dict | None, int | None]:
    """Pick the source audio format and the output bitrate (kbps) for a song.

    YouTube Music stores its streams in Opus, so the best available Opus format
    of that song is always preferred (AAC/other only if no Opus exists):
    - max: the song's best available Opus quality.
    - medium_high: Opus source around 75 % of that best bitrate.
    - medium: Opus source around 50 %.
    - medium_low: Opus source around 37.5 %.
    - low: Opus source around 25 %.
    For tiers below max the top rung is excluded when lower rungs exist, so an
    intermediate tier does not silently pick the same format as max.
    When the target is MP3 or M4A, the output bitrate is derived from the
    chosen source with a proportional headroom (see output_bitrate_for), so a
    192 kbps Opus is converted to MP3 320 / M4A 256 while a 48 kbps song only
    gets MP3 80 / M4A 64. Opus target is copied untouched.
    """
    audio: list[dict] = []
    for fmt in formats or []:
        if not isinstance(fmt, dict):
            continue
        acodec = str(fmt.get("acodec") or "")
        if not acodec or acodec == "none":
            continue
        if fmt.get("vcodec") not in (None, "none"):
            continue
        if not fmt.get("format_id") or _bitrate(fmt) <= 0:
            continue
        audio.append(fmt)
    if not audio:
        return None, None
    non_drc = [fmt for fmt in audio if not str(fmt.get("format_id") or "").endswith("-drc")]
    if non_drc:
        audio = non_drc
    audio.sort(key=_bitrate, reverse=True)
    opus_formats = [fmt for fmt in audio if _is_opus(fmt)]
    pool = opus_formats or audio
    best_source = pool[0]
    max_bitrate = _bitrate(best_source)
    target_format = (target_format or "opus").lower()
    tier = tier if tier in QUALITY_RATIOS else "max"

    if tier == "max":
        best = best_source
    else:
        lower_rungs = [fmt for fmt in pool if _bitrate(fmt) < max_bitrate] or pool
        target = max_bitrate * QUALITY_RATIOS[tier]
        best = min(lower_rungs, key=lambda fmt: (abs(_bitrate(fmt) - target), -_bitrate(fmt)))

    return best, output_bitrate_for(_bitrate(best), target_format)


def _run_standard(argv: list[str]) -> int:
    """Run yt-dlp with its normal options without reloading plugins.

    ``yt_dlp.main`` calls ``_load_all_plugins`` unconditionally, which fails if
    a YoutubeDL instance was already created in this process (the BGUtil
    providers get registered twice). Using parse_options + YoutubeDL.download
    keeps the fallback working inside the adaptive CLI process.
    """
    try:
        parsed = yt_dlp.parse_options(argv)
        urls = list(parsed[2])
        ydl_opts = dict(parsed[3])
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return int(ydl.download(urls) or 0)
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception as exc:
        _print_error(exc)
        return 1


def _print_error(exc: Exception) -> None:
    text = str(exc).strip() or f"{type(exc).__name__}: {exc}"
    if not text.upper().startswith("ERROR:"):
        text = f"ERROR: {text}"
    print(text, file=sys.stderr)


def download_adaptive(argv: list[str], tier: str = "max") -> int:
    """Like `yt_dlp.main(argv)` but picks format and bitrate per song.

    Extraction happens once (process=False) to inspect the available audio
    formats; the selected format ID and output bitrate are then applied before
    processing/downloading the already-extracted info.
    """
    try:
        parsed = yt_dlp.parse_options(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception:
        return _run_standard(argv)
    ydl_opts = dict(parsed[3])
    urls = list(parsed[2])
    postprocessors = ydl_opts.get("postprocessors") or []
    extract_pp = next(
        (pp for pp in postprocessors if isinstance(pp, dict) and pp.get("key") == "FFmpegExtractAudio"),
        None,
    )
    target_format = str(
        (extract_pp or {}).get("preferredcodec")
        or ydl_opts.get("audioformat")
        or ydl_opts.get("final_ext")
        or "opus"
    ).lower()
    if len(urls) != 1 or extract_pp is None:
        return _run_standard(argv)
    probe_opts = dict(ydl_opts)
    probe_opts.update({"skip_download": True, "quiet": True, "no_warnings": True, "noprogress": True})
    try:
        with yt_dlp.YoutubeDL(probe_opts) as probe:
            raw = probe.extract_info(urls[0], download=False, process=False)
        chosen, output_kbps = choose_audio_format(raw.get("formats") if isinstance(raw, dict) else None, target_format, tier)
    except Exception:
        # Deja que el flujo normal de yt-dlp gestione/reporte el error.
        return _run_standard(argv)
    if not chosen or not output_kbps:
        return _run_standard(argv)
    ydl_opts["format"] = str(chosen["format_id"])
    ydl_opts.pop("skip_download", None)
    for pp in postprocessors:
        if isinstance(pp, dict) and pp.get("key") == "FFmpegExtractAudio":
            pp["preferredquality"] = str(output_kbps)
    source_label = _codec_label(chosen)
    source_kbps = int(round(_bitrate(chosen)))
    target_label = {"mp3": "MP3", "m4a": "M4A (AAC)", "opus": "Opus"}.get(target_format, target_format.upper() or "audio")
    try:
        print(
            f"[ongaku-quality] {source_label} {source_kbps} kbps -> {target_label} {int(output_kbps)} kbps",
            flush=True,
        )
    except Exception:
        pass
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.process_ie_result(raw, download=True)
            retcode = getattr(ydl, "_download_retcode", 0)
            if retcode:
                return int(retcode)
        return 0
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception as exc:
        _print_error(exc)
        return 1
