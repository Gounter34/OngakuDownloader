#!/usr/bin/env python3
"""Prueba de estres controlada para OngakuDownloader.

Descarga las primeras canciones de una playlist (o una lista de URLs/IDs) con
distintos niveles de concurrencia usando exactamente el mismo pipeline
(``DownloadJob`` + ``build_command`` + adaptativo) que la aplicacion. Se detiene
en cuanto detecta un limite de YouTube (429, "too many requests", bot/login...)
para no insistir sobre un bloqueo temporal.

Uso (desde la raiz del repo, con el entorno de desarrollo):
  .venv\\Scripts\\python.exe tools\\stress_test.py --playlist URL --songs 6 --levels 2,3,4
  .venv\\Scripts\\python.exe tools\\stress_test.py --urls jNQXAC9IVRw,ScMzIvxBSi4 --levels 1,2

Los archivos se descargan en una carpeta temporal que se borra tras cada nivel.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ongaku import jobs as jobs_module  # noqa: E402
from ongaku.core import ffmpeg_available  # noqa: E402
from ongaku.quality import DEFAULT_QUALITY, QUALITY_LEVELS  # noqa: E402

RATE_LIMIT_MARKERS = (
    "http error 429",
    "too many requests",
    "http error 403",
    "sign in to confirm",
    "not a bot",
    "page needs to be reloaded",
    "confirm you",
)


def ensure_dev_ffmpeg() -> None:
    if ffmpeg_available():
        return
    candidates = sorted((ROOT / ".tools").glob("ffmpeg*/**/bin/ffmpeg.exe"), reverse=True)
    if candidates and candidates[0].is_file():
        import os
        os.environ["PATH"] = str(candidates[0].parent) + os.pathsep + os.environ.get("PATH", "")


def songs_from_playlist(url: str, limit: int) -> list[dict]:
    import yt_dlp

    options = {
        "extract_flat": "in_playlist",
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "playlistend": limit,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    songs: list[dict] = []
    for index, entry in enumerate((info or {}).get("entries") or [], start=1):
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        video_id = str(entry.get("id"))
        track_url = entry.get("webpage_url") or entry.get("url") or f"https://www.youtube.com/watch?v={video_id}"
        if not str(track_url).startswith(("http://", "https://")):
            track_url = f"https://www.youtube.com/watch?v={video_id}"
        songs.append({
            "id": video_id,
            "index": index,
            "title": entry.get("title") or video_id,
            "artist": entry.get("artist") or entry.get("uploader") or "",
            "url": track_url,
        })
        if len(songs) >= limit:
            break
    return songs


def songs_from_urls(values: list[str], limit: int) -> list[dict]:
    songs: list[dict] = []
    for index, raw in enumerate(values, start=1):
        value = raw.strip()
        if not value:
            continue
        url = value if value.startswith(("http://", "https://")) else f"https://www.youtube.com/watch?v={value}"
        video_id = value.rstrip("/").split("v=")[-1].split("&")[0] if "v=" in value else value
        songs.append({
            "id": video_id[:64] or f"item-{index}",
            "index": index,
            "title": value,
            "artist": "",
            "url": url,
        })
        if len(songs) >= limit:
            break
    return songs


def run_level(songs: list[dict], concurrency: int, options: dict) -> tuple[object, float, list[float]]:
    with tempfile.TemporaryDirectory(prefix="ongaku-stress-") as temp_dir:
        job = jobs_module.DownloadJob(f"stress-{concurrency}", songs, Path(temp_dir), options)
        durations: list[float] = []

        def one(song: dict) -> None:
            started = time.perf_counter()
            jobs_module.download_one(job, song, None)
            durations.append(time.perf_counter() - started)

        started = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="stress") as pool:
            futures = [pool.submit(one, song) for song in songs]
            for future in futures:
                try:
                    future.result()
                except Exception as exc:  # download_one ya registra sus errores
                    with job.lock:
                        job.errors.append({"song": {"title": "stress"}, "error": f"{type(exc).__name__}: {exc}"})
        wall = time.perf_counter() - started
        return job, wall, durations


def error_text(job) -> str:
    parts = [getattr(job, "fatal_error", "") or ""]
    for item in job.errors:
        parts.append(str(item.get("error", "")))
    return "\n".join(parts).lower()


def main() -> int:
    parser = argparse.ArgumentParser(description="Prueba de estres de descargas de OngakuDownloader")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--playlist", help="URL de una playlist publica o no listada de YouTube/YouTube Music")
    source.add_argument("--urls", help="IDs o URLs separados por coma")
    parser.add_argument("--songs", type=int, default=8, help="Cantidad de canciones a descargar por nivel (default 8)")
    parser.add_argument("--levels", default="2,3,4,6,8", help="Niveles de concurrencia a probar, ej. 2,3,4,6,8 (default)")
    parser.add_argument("--format", choices=("opus", "mp3", "m4a"), default="opus")
    parser.add_argument("--quality", default=DEFAULT_QUALITY, choices=QUALITY_LEVELS)
    parser.add_argument("--timeout-minutes", type=int, default=5)
    parser.add_argument("--cover", action="store_true", help="Incluir portada (como la app)")
    parser.add_argument("--fast-aac", action="store_true", help="Usar AAC rapido al convertir a M4A")
    parser.add_argument("--pause", type=float, default=5.0, help="Segundos de pausa entre niveles (default 5)")
    parser.add_argument("--no-stop", action="store_true", help="No detenerse al detectar un limite de YouTube")
    args = parser.parse_args()

    ensure_dev_ffmpeg()
    if not ffmpeg_available():
        print("FFmpeg no esta disponible en PATH.", file=sys.stderr)
        return 2
    try:
        levels = [max(1, min(8, int(part.strip()))) for part in args.levels.split(",") if part.strip()]
    except ValueError:
        print("--levels debe ser una lista numerica, por ejemplo 2,3,4", file=sys.stderr)
        return 2
    if not levels:
        print("Indica al menos un nivel de concurrencia.", file=sys.stderr)
        return 2

    if args.playlist:
        print(f"Cargando playlist: {args.playlist}")
        songs = songs_from_playlist(args.playlist, max(1, args.songs))
    else:
        songs = songs_from_urls(args.urls.split(","), max(1, args.songs))
    if not songs:
        print("No se encontraron canciones para probar.", file=sys.stderr)
        return 1
    print(f"Prueba: {len(songs)} canciones, formato {args.format}, calidad {args.quality}")
    print("Canciones:")
    for song in songs:
        print(f"  #{song['index']:02d} {song['title'][:70]}")
    print("Nota: cada nivel repite las mismas canciones; se detiene al primer limite detectado.\n")

    base_options = {
        "format": args.format,
        "quality": args.quality,
        "cover": args.cover,
        "cover_size": 500,
        "lyrics": False,
        "fast_aac": args.fast_aac,
        "timeout_minutes": max(1, args.timeout_minutes),
    }
    for position, concurrency in enumerate(levels):
        print(f"== Concurrencia {concurrency} ==")
        options = {**base_options, "concurrency": concurrency}
        job, wall, durations = run_level(songs, concurrency, options)
        total = len(songs)
        rate_limited = any(marker in error_text(job) for marker in RATE_LIMIT_MARKERS)
        average = wall / total if total else 0.0
        throughput = total / wall * 60 if wall > 0 else 0.0
        print(
            f"  OK: {job.succeeded}/{total} | fallidas: {job.failed} | canceladas: {job.cancelled_count} | "
            f"total: {wall:.1f}s | promedio: {average:.2f}s/pista | {throughput:.1f} pistas/min"
        )
        if job.fatal_error:
            print(f"  Aviso fatal: {job.fatal_error[:300]}")
        for item in job.errors[:3]:
            title = (item.get("song") or {}).get("title", "?")
            print(f"  Error [{title[:40]}]: {str(item.get('error', ''))[:300]}")
        if rate_limited:
            print("  >>> LIMITE/BLOQUEO DE YOUTUBE DETECTADO (429, login/bot, 403 o EJS).")
            if not args.no_stop:
                print("  Deteniendo la prueba para no agravar el bloqueo temporal.")
                break
        if position + 1 < len(levels) and args.pause > 0:
            print(f"  Esperando {args.pause:.0f}s antes del siguiente nivel...")
            time.sleep(args.pause)
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
