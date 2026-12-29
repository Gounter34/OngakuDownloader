"""yt-dlp command builders, retry profiles and access preflight."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import TYPE_CHECKING
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import yt_dlp

from . import core
from .core import (
    APP_DIR,
    POT_PROVIDER_URL,
    clean_error_text,
    ensure_pot_provider,
    output_template,
    yt_dlp_base_command,
)
from .quality import QUALITY_FALLBACK_BITRATES, QUALITY_LEVELS, normalize_quality

if TYPE_CHECKING:
    from .jobs import DownloadJob


QUALITY_BITRATES = QUALITY_FALLBACK_BITRATES


def audio_quality_arg(quality: str) -> str:
    """Fallback bitrate (kbps) for converted audio, capped below 320 on purpose.

    In the normal path ongaku.adaptive derives the output bitrate from each
    song's real Opus source. These conservative values only apply if the
    adaptive probe fails and yt-dlp falls back to the fixed tier selector.
    """
    return QUALITY_BITRATES[normalize_quality(quality)]


def format_selector(fmt: str, quality: str = "max") -> str:
    tier = normalize_quality(quality)
    opus_limits = {"medium_high": 140, "medium": 100, "medium_low": 80, "low": 64}
    m4a_limits = {"medium_high": 112, "medium": 80, "medium_low": 64, "low": 56}
    any_limits = {"medium_high": 140, "medium": 100, "medium_low": 80, "low": 64}
    if fmt == "opus":
        base = "bestaudio[acodec^=opus]"
        limit = opus_limits.get(tier)
        if limit:
            return f"{base}[abr<={limit}]/{base}/bestaudio[abr<={limit}]/bestaudio/best"
        return f"{base}/bestaudio/best"
    if fmt == "m4a":
        base = "bestaudio[ext=m4a]"
        limit = m4a_limits.get(tier)
        if limit:
            return f"{base}[abr<={limit}]/{base}/bestaudio[abr<={limit + 20}]/bestaudio/best"
        return f"{base}/bestaudio/best"
    limit = any_limits.get(tier)
    if limit:
        return f"bestaudio[abr<={limit}]/bestaudio/best"
    return "bestaudio/best"


def build_command(job: DownloadJob, song: dict, player_clients: str = "default,mweb") -> list[str]:
    fmt = job.options["format"]
    quality = normalize_quality(job.options.get("quality", "max"))
    output = output_template(job, song)
    cmd = [
        *yt_dlp_base_command(), f"--ongaku-dynamic-quality={quality}", "--ignore-config",
        "--newline", "--no-playlist", "--no-overwrites", "--continue",
        "--socket-timeout", "25", "--retries", "5", "--fragment-retries", "5",
        "--retry-sleep", "http:linear=2::8", "--retry-sleep", "fragment:linear=1::5",
        "--concurrent-fragments", "1", "--sleep-requests", "0.1",
        "--force-ipv4", "--remote-components", "ejs:github",
        "--extractor-args", f"youtube:player_client={player_clients}", "--extract-audio",
        "--audio-format", fmt, "--audio-quality", audio_quality_arg(quality),
        "--format", format_selector(fmt, quality), "--output", output,
        "--embed-metadata", "--windows-filenames",
    ]
    if job.options.get("cover"):
        size = str(job.options.get("cover_size", 500))
        cmd += [
            "--convert-thumbnails", "jpg", "--embed-thumbnail",
            "--postprocessor-args", f"ThumbnailsConvertor:-vf scale={size}:{size}:force_original_aspect_ratio=increase,crop={size}:{size}",
        ]
    if fmt == "m4a" and job.options.get("fast_aac"):
        # El codificador AAC nativo de FFmpeg es ~2x más rápido en modo fast;
        # se usa solo si el usuario activa la conversión rápida M4A.
        cmd += ["--postprocessor-args", "ExtractAudio:-aac_coder fast"]
    cmd.append(str(song["url"]))
    return cmd


def invalidate_pot_cache() -> None:
    try:
        request_ = Request(f"{POT_PROVIDER_URL}/invalidate_caches", data=b"", method="POST")
        with urlopen(request_, timeout=5):
            pass
    except Exception:
        # A failed invalidation must not hide the original download error.
        pass


def retry_profiles_for_error(error_text: str) -> list[str]:
    lowered = error_text.lower()
    if "http error 429" in lowered or "too many requests" in lowered:
        return ["visionos"]
    token_or_403 = (
        "http error 403" in lowered
        or "gvs po token which was not provided" in lowered
        or "po token provider" in lowered
    )
    if token_or_403:
        return ["visionos", "web_embedded,android_vr"]
    if "requested format is not available" in lowered:
        return ["visionos", "web_embedded,android_vr"]
    if "video unavailable" in lowered:
        return ["web_embedded,android_vr"]
    return []


def build_preflight_command(options: dict, song: dict, player_clients: str = "default,mweb") -> list[str]:
    cmd = [
        *yt_dlp_base_command(), "--ignore-config",
        "--simulate", "--get-url", "--no-playlist", "--force-ipv4",
        "--socket-timeout", "25", "--retries", "2",
        "--remote-components", "ejs:github",
        "--extractor-args", f"youtube:player_client={player_clients}",
        "--format", format_selector(str(options.get("format", "opus")), str(options.get("quality", "max"))),
    ]
    cmd.append(str(song["url"]))
    return cmd


def preflight_download(
    options: dict,
    song: dict,
    cancel_event: threading.Event | None = None,
) -> tuple[bool, str]:
    if not ensure_pot_provider():
        detail = f" {core.PROVIDER_ERROR}" if core.PROVIDER_ERROR else ""
        return False, f"No se pudo iniciar el proveedor automático de tokens de YouTube.{detail}"
    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    profiles = ["default,mweb"]
    index = 0
    detail = ""
    while index < len(profiles):
        if cancel_event is not None and cancel_event.is_set():
            return False, "Prueba previa cancelada."
        try:
            result = subprocess.run(
                build_preflight_command(options, song, profiles[index]),
                cwd=str(APP_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=child_env,
                timeout=90,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, "La prueba de acceso superó 90 segundos. No se inició la cola para evitar cientos de fallos."
        combined = clean_error_text("\n".join(part for part in (result.stdout, result.stderr) if part))
        if result.returncode == 0:
            return True, ""
        useful = [line for line in combined.splitlines() if line.strip()]
        detail = "\n".join(useful[-10:]) or f"yt-dlp terminó con código {result.returncode}"

        # An unavailable first item is a problem with that video, not with the
        # downloader. Let the queue continue so other songs are not blocked.
        if "video unavailable" in detail.lower():
            return True, detail[:4000]

        # A rate limit or an incomplete format list affects this request/video,
        # not necessarily the whole playlist. The per-track retry engine will
        # try alternate clients without blocking every other selected song.
        transient_access_error = any(marker in detail.lower() for marker in (
            "http error 429",
            "too many requests",
            "only images are available",
            "requested format is not available",
        ))

        fallbacks = retry_profiles_for_error(detail)
        for fallback in fallbacks:
            if fallback not in profiles:
                profiles.append(fallback)
        if not fallbacks or index + 1 >= len(profiles):
            break
        if "403" in detail or "po token" in detail.lower():
            invalidate_pot_cache()
        time.sleep(min(3, 1 + index))
        index += 1
        if transient_access_error and index >= len(profiles):
            return True, detail[:4000]
    if any(marker in detail.lower() for marker in (
        "http error 429", "too many requests", "only images are available",
        "requested format is not available",
    )):
        return True, detail[:4000]
    return False, detail[:4000]


PREVIEW_FORMAT = "bestaudio[acodec^=opus]/bestaudio/best"


def _preview_url_from_info(info: dict | None) -> str:
    if not isinstance(info, dict):
        return ""
    candidates = [info.get("url")]
    for fmt in info.get("requested_formats") or []:
        if isinstance(fmt, dict):
            candidates.append(fmt.get("url"))
    for candidate in candidates:
        if not candidate:
            continue
        try:
            host = (urlparse(str(candidate)).hostname or "").lower()
        except ValueError:
            continue
        if host.endswith(".googlevideo.com") or host.endswith(".googleusercontent.com"):
            return str(candidate)
    return ""


def _extract_preview_url_inprocess(song: dict, profile: str) -> str:
    args = [
        "--ignore-config", "--no-playlist",
        "--socket-timeout", "25", "--retries", "2",
        "--remote-components", "ejs:github",
        "--extractor-args", f"youtube:player_client={profile}",
        "--format", PREVIEW_FORMAT,
        str(song["url"]),
    ]
    parsed = yt_dlp.parse_options(args)
    opts = dict(parsed[3])
    opts.update({"quiet": True, "no_warnings": True, "noprogress": True, "skip_download": True})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(str(song["url"]), download=False)
    return _preview_url_from_info(info)


def extract_audio_url(song: dict, options: dict | None = None, timeout: int = 45) -> str:
    """Resolve a direct audio URL for the in-app preview.

    Runs yt-dlp in-process (no extra Python subprocess startup) and tries the
    fast android_vr client first, falling back to the default,mweb profile and
    the usual retry profiles. android_vr responds ~1.5 s faster and usually
    offers a progressive format that browsers can stream in <audio>.
    """
    options = options or {}
    if not ensure_pot_provider():
        detail = f" {core.PROVIDER_ERROR}" if core.PROVIDER_ERROR else ""
        raise RuntimeError(f"No se pudo iniciar el proveedor automático de tokens de YouTube.{detail}")
    profiles = ["android_vr", "default,mweb"]
    index = 0
    last_detail = ""
    while index < len(profiles):
        profile = profiles[index]
        try:
            url = _extract_preview_url_inprocess(song, profile)
        except Exception as exc:
            detail = clean_error_text(str(exc))
            lines = [line for line in detail.splitlines() if line.strip()]
            last_detail = "\n".join(lines[-4:]) or f"{type(exc).__name__}: {exc}"
            url = ""
            for fallback in retry_profiles_for_error(last_detail):
                if fallback not in profiles:
                    profiles.append(fallback)
            if "403" in last_detail or "po token" in last_detail.lower():
                invalidate_pot_cache()
        if url:
            return url
        if not last_detail:
            last_detail = "YouTube no devolvió un enlace de audio utilizable para esta canción."
        if index + 1 >= len(profiles):
            break
        time.sleep(min(1.0, 0.25 + index * 0.25))
        index += 1
    raise RuntimeError(last_detail or "No se pudo obtener el audio de la vista previa.")
