"""Subtitles, YouTube Music lyrics lookup and lyric embedding."""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import threading
from urllib.parse import parse_qs, urlparse

from mutagen import File as MutagenFile
from mutagen.id3 import ID3, ID3NoHeaderError, USLT

from .core import (
    APP_DIR,
    clean_error_text,
    finalize_audio_filenames,
    output_template,
    related_files,
    yt_dlp_base_command,
)

lyrics_lock = threading.Lock()



CAPTION_FORMAT_PRIORITY = ("vtt", "json3", "srv3", "srt")


def choose_caption(info: dict) -> tuple[str | None, str | None, str | None]:
    """Pick a caption URL, language and format.

    yt-dlp lists caption variants with json3 first, so the preferred WebVTT
    variant must be looked up explicitly instead of taking the first match.
    """
    languages = ["es", "es-419", "es-US", "en", "en-US"]
    sources = [info.get("subtitles") or {}, info.get("automatic_captions") or {}]
    for source in sources:
        ordered = languages + [lang for lang in source if lang not in languages]
        for lang in ordered:
            variants = [v for v in (source.get(lang) or []) if v.get("url")]
            for fmt in CAPTION_FORMAT_PRIORITY:
                preferred = next((v for v in variants if v.get("ext") == fmt), None)
                if preferred:
                    return preferred["url"], lang, fmt
    return None, None, None


def vtt_to_text(raw: str) -> str:
    lines: list[str] = []
    previous = ""
    skipping_block = False
    for line in raw.replace("\ufeff", "").splitlines():
        line = line.strip()
        if skipping_block:
            if not line:
                skipping_block = False
            continue
        if line == "NOTE" or line.startswith(("NOTE ", "STYLE", "REGION")):
            skipping_block = True
            continue
        if not line or line.startswith(("WEBVTT", "Kind:", "Language:")) or "-->" in line or line.isdigit():
            continue
        line = re.sub(r"<[^>]+>", "", line)
        line = html.unescape(line)
        line = re.sub(r"\s+", " ", line).strip()
        if line and line != previous:
            lines.append(line)
            previous = line
    return "\n".join(lines)


def json3_to_text(raw: str) -> str:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return vtt_to_text(raw)
    lines: list[str] = []
    previous = ""
    for event in data.get("events") or []:
        if not isinstance(event, dict):
            continue
        text = "".join(
            str(segment.get("utf8") or "") for segment in event.get("segs") or [] if isinstance(segment, dict)
        )
        text = re.sub(r"\s+", " ", html.unescape(text).replace("\n", " ")).strip()
        if text and text != previous:
            lines.append(text)
            previous = text
    return "\n".join(lines)


def srv3_to_text(raw: str) -> str:
    lines: list[str] = []
    previous = ""
    for match in re.finditer(r"<p[^>]*>(.*?)</p>", raw, flags=re.IGNORECASE | re.DOTALL):
        text = re.sub(r"<[^>]+>", "", match.group(1))
        text = re.sub(r"\s+", " ", html.unescape(text)).strip()
        if text and text != previous:
            lines.append(text)
            previous = text
    return "\n".join(lines)


def caption_to_text(raw: str, caption_format: str) -> str:
    if caption_format == "json3":
        return json3_to_text(raw)
    if caption_format == "srv3":
        return srv3_to_text(raw)
    return vtt_to_text(raw)


def video_id_from_url(url: str) -> str:
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    candidate = (parse_qs(parsed.query).get("v") or [""])[0]
    if not candidate and parsed.hostname in {"youtu.be", "www.youtu.be"}:
        candidate = parsed.path.lstrip("/").split("/", 1)[0]
    return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate or "") else ""


def _lyrics_text_from_obj(lyrics) -> str:
    if isinstance(lyrics, dict):
        text = lyrics.get("lyrics") or ""
    else:
        text = getattr(lyrics, "lyrics", "") or ""
    return str(text).replace("\r\n", "\n").replace("\r", "\n").strip()


def _ytmusic_lookup_for_video(client, video_id: str, timed: bool) -> dict | None:
    """Look up one video's lyrics, timed or plain, through the same path."""
    watch = client.get_watch_playlist(video_id)
    browse_id = watch.get("lyrics") if isinstance(watch, dict) else None
    if not browse_id:
        return None
    if timed:
        lyrics = None
        try:
            lyrics = client.get_lyrics(browse_id, timestamps=True)
        except TypeError:
            try:
                lyrics = client.get_lyrics(browse_id)
            except Exception:
                lyrics = None
        except Exception:
            lyrics = None
        payload = _timed_lyrics_payload(lyrics) if lyrics is not None else None
        if payload:
            return payload
        try:
            plain = client.get_lyrics(browse_id)
        except Exception:
            return None
        return _timed_lyrics_payload(plain)
    try:
        lyrics = client.get_lyrics(browse_id)
    except Exception:
        return None
    text = _lyrics_text_from_obj(lyrics)
    if not text:
        return None
    return {"lines": [], "synced": False, "lyrics": text}


LAST_YT_MUSIC_ERROR = ""


def last_lyrics_error() -> str:
    return LAST_YT_MUSIC_ERROR


def _fetch_ytmusic_payload(video_id: str, title: str, artist: str, timeout: float, timed: bool) -> dict:
    """Shared YouTube Music lookup (exact video first, then title/artist search)."""
    global LAST_YT_MUSIC_ERROR
    LAST_YT_MUSIC_ERROR = ""
    valid_id = bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", str(video_id or "")))
    query = " ".join(part for part in (str(title or "").strip(), str(artist or "").strip()) if part)
    if not valid_id and not query:
        return {}
    result: dict = {}

    def worker() -> None:
        try:
            from ytmusicapi import YTMusic

            client = YTMusic()
            tried: set[str] = set()

            def lookup(candidate: str) -> bool:
                tried.add(candidate)
                try:
                    payload = _ytmusic_lookup_for_video(client, candidate, timed)
                except Exception:
                    payload = None
                if payload and payload.get("lyrics"):
                    result.update(payload)
                    return True
                return False

            if valid_id and lookup(video_id):
                return
            if not query:
                return
            try:
                found = client.search(query, filter="songs", limit=3) or []
            except Exception:
                found = []
            for item in found:
                if not isinstance(item, dict):
                    continue
                candidate = str(item.get("videoId") or "")
                if not re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) or candidate in tried:
                    continue
                if lookup(candidate):
                    return
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=worker, daemon=True, name="ytmusic-lyrics")
    thread.start()
    thread.join(timeout)
    LAST_YT_MUSIC_ERROR = result.get("error", "")
    return result


def fetch_youtube_music_lyrics(video_id: str, title: str = "", artist: str = "", timeout: float = 20.0) -> str:
    """Best-effort plain lyrics lookup on YouTube Music (when captions are absent)."""
    return _fetch_ytmusic_payload(video_id, title, artist, timeout, timed=False).get("lyrics", "")


def embed_lyrics_and_cleanup(
    job: DownloadJob,
    song: dict,
    success: bool,
    fallback_lyrics: str | None = None,
) -> None:
    files = related_files(job, song)
    auxiliary = {".jpg", ".jpeg", ".png", ".webp", ".vtt", ".srt", ".ass", ".lrc"}
    subtitles = [path for path in files if path.suffix.lower() in {".vtt", ".srt"}]
    audio_files = [path for path in files if path.suffix.lower() in {".opus", ".m4a", ".mp3"}]

    if success and job.options.get("lyrics") and audio_files:
        lyrics = ""
        if subtitles:
            preferred = sorted(subtitles, key=lambda path: (".es" not in path.name.lower(), ".en" not in path.name.lower()))[0]
            try:
                lyrics = vtt_to_text(preferred.read_text(encoding="utf-8", errors="replace"))
            except OSError as exc:
                with job.lock:
                    job.warnings.append({"song": song, "warning": f"Audio descargado, pero no se pudo leer la letra: {exc}"})
        if not lyrics and fallback_lyrics:
            lyrics = fallback_lyrics.strip()
        if lyrics:
            try:
                audio_path = audio_files[0]
                if audio_path.suffix.lower() == ".mp3":
                    try:
                        tags = ID3(audio_path)
                    except ID3NoHeaderError:
                        tags = ID3()
                    tags.delall("USLT")
                    tags.add(USLT(encoding=3, lang="spa", desc="Letra", text=lyrics))
                    tags.save(audio_path)
                else:
                    audio = MutagenFile(audio_path)
                    if audio is not None:
                        if audio_path.suffix.lower() == ".m4a":
                            audio["©lyr"] = [lyrics]
                        else:
                            audio["LYRICS"] = lyrics
                        audio.save()
            except Exception as exc:
                with job.lock:
                    job.warnings.append({"song": song, "warning": f"Audio descargado, pero no se pudo incrustar la letra: {exc}"})

    for path in files:
        if path.suffix.lower() in auxiliary:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    if success:
        finalize_audio_filenames(job, audio_files)


def build_lyrics_command(job: DownloadJob, song: dict) -> list[str]:
    output = output_template(job, song)
    cmd = [
        *yt_dlp_base_command(), "--ignore-config", "--skip-download", "--no-playlist",
        "--socket-timeout", "20", "--retries", "1", "--force-ipv4",
        "--remote-components", "ejs:github",
        "--extractor-args", "youtube:player_client=default,mweb",
        "--write-subs", "--write-auto-subs", "--sub-langs", "es.*,en.*",
        "--sub-format", "vtt/best", "--output", output,
    ]
    cmd.append(str(song["url"]))
    return cmd


def fetch_lyrics_best_effort(job: DownloadJob, song: dict) -> None:
    fallback_lyrics: str | None = None
    try:
        if not job.options.get("lyrics") or job.cancel_event.is_set():
            return
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"
        warning = ""
        try:
            # Serializing this optional request avoids triggering YouTube's subtitle
            # rate limit when several audio downloads finish at the same time.
            with lyrics_lock:
                result = subprocess.run(
                    build_lyrics_command(job, song),
                    cwd=str(APP_DIR),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=child_env,
                    timeout=60,
                    check=False,
                )
            if result.returncode != 0:
                combined = clean_error_text("\n".join((result.stdout, result.stderr)))
                detail = next((line for line in reversed(combined.splitlines()) if line.strip()), "Letra no disponible")
                warning = f"Audio descargado; no se pudo añadir la letra: {detail[:500]}"
        except subprocess.TimeoutExpired:
            warning = "Audio descargado; la consulta de la letra superó 60 segundos."
        except Exception as exc:
            warning = f"Audio descargado; no se pudo consultar la letra: {exc}"
        subtitles = [path for path in related_files(job, song) if path.suffix.lower() in {".vtt", ".srt"}]
        if not subtitles and not job.cancel_event.is_set():
            # Many songs have no captions on YouTube but do have lyrics on YouTube Music.
            fallback_lyrics = fetch_youtube_music_lyrics(
                str(song.get("id") or ""),
                title=str(song.get("title") or ""),
                artist=str(song.get("artist") or ""),
            ) or None
            if fallback_lyrics:
                warning = ""
        if warning:
            with job.lock:
                job.warnings.append({"song": song, "warning": warning})
    finally:
        # The downloaded audio must always be renamed, even if the job was cancelled.
        embed_lyrics_and_cleanup(job, song, success=True, fallback_lyrics=fallback_lyrics)


def _timed_lyrics_payload(lyrics_obj) -> dict | None:
    """Normalize ytmusicapi lyrics (timed or plain) into a JSON-friendly dict."""
    raw = lyrics_obj.get("lyrics") if isinstance(lyrics_obj, dict) else getattr(lyrics_obj, "lyrics", None)
    if isinstance(raw, list):
        lines: list[dict] = []
        for item in raw:
            if isinstance(item, dict):
                text = str(item.get("text") or "")
                start = item.get("start_time")
                end = item.get("end_time")
            else:
                text = str(getattr(item, "text", "") or "")
                start = getattr(item, "start_time", None)
                end = getattr(item, "end_time", None)
            try:
                start_s = float(start) / 1000.0 if start is not None else None
            except (TypeError, ValueError):
                start_s = None
            try:
                end_s = float(end) / 1000.0 if end is not None else None
            except (TypeError, ValueError):
                end_s = None
            if start_s is None:
                continue
            lines.append({"text": text, "start": start_s, "end": end_s})
        if lines:
            return {
                "lines": lines,
                "synced": True,
                "lyrics": "\n".join(line["text"] for line in lines if line["text"]).strip(),
            }
        return None
    if isinstance(raw, str) and raw.strip():
        text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        return {"lines": [], "synced": False, "lyrics": text}
    return None


def fetch_youtube_music_timed_lyrics(video_id: str, title: str = "", artist: str = "", timeout: float = 20.0) -> dict:
    """Look up YouTube Music lyrics with timestamps when available.

    Returns {"lines": [{"text", "start", "end"}], "synced": bool, "lyrics": str}
    or {} when nothing is found. Falls back to plain lyrics if the song has no
    timed version.
    """
    return _fetch_ytmusic_payload(video_id, title, artist, timeout, timed=True)
