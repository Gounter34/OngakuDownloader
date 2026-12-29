"""Flask application: local HTTP API, routes and security headers."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.request import Request, urlopen

import yt_dlp
from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from . import core, lyrics as lyrics_module, playlist_loader as playlist_loader_module, updater as updater_module, ytdlp as ytdlp_module
from .core import (
    DEFAULT_DOWNLOAD_DIR,
    clean_error_text,
    ensure_pot_provider,
    ffmpeg_available,
    is_network_path,
    is_youtube_url,
    normalize_youtube_url,
    pot_provider_ready,
    remove_video_ids_from_filenames,
    safe_folder_name,
    terminate_process_tree,
)
from .jobs import (
    DownloadJob,
    jobs,
    jobs_lock,
    public_job,
    purge_old_jobs,
    run_job,
    save_pending_job,
)
from .lyrics import (
    caption_to_text,
    choose_caption,
    fetch_youtube_music_lyrics,
    last_lyrics_error,
    video_id_from_url,
)
from .folder_dialog import pick_folder
from .manifest import folder_manifest_info, manifest_response
from .quality import DEFAULT_QUALITY, QUALITY_OPTIONS, normalize_quality
from .ytdlp import preflight_download

RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
app = Flask(__name__, template_folder=str(RESOURCE_DIR / "templates"), static_folder=str(RESOURCE_DIR / "static"))
app.config.update(TRUSTED_HOSTS=["127.0.0.1", "localhost"], MAX_CONTENT_LENGTH=4 * 1024 * 1024)



@app.before_request
def protect_local_service():
    if request.remote_addr not in {"127.0.0.1", "::1"}:
        return jsonify({"error": "Solo se permiten conexiones locales."}), 403
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        return jsonify({"error": "Solicitud desde otro sitio bloqueada."}), 403
    origin = request.headers.get("Origin")
    if origin and origin != request.host_url.rstrip("/"):
        return jsonify({"error": "Origen no permitido."}), 403
    if request.method == "POST":
        if not request.is_json:
            return jsonify({"error": "Se requiere application/json."}), 415
        if not isinstance(request.get_json(silent=True), dict):
            return jsonify({"error": "El cuerpo JSON debe ser un objeto."}), 400


@app.errorhandler(HTTPException)
def api_http_error(error: HTTPException):
    if request.path.startswith("/api/"):
        if error.code == 413:
            message = "La solicitud es demasiado grande (máximo 4 MB)."
        else:
            message = error.description or f"Error {error.code}"
        return jsonify({"error": message}), error.code
    return error


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; media-src 'self' https:; connect-src 'self'; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index():
    return render_template("index.html", quality_options=QUALITY_OPTIONS, default_quality=DEFAULT_QUALITY)


@app.get("/api/health")
def health():
    return jsonify({
        "ok": True,
        "ffmpeg": ffmpeg_available(),
        "yt_dlp": yt_dlp.version.__version__,
        "version": updater_module.current_version(),
        "pot_provider": pot_provider_ready(),
        "default_download_path": str(DEFAULT_DOWNLOAD_DIR),
    })


@app.post("/api/playlist")
def playlist():
    payload = request.get_json(silent=True) or {}
    url = normalize_youtube_url(str(payload.get("url", "")).strip())
    if not is_youtube_url(url):
        return jsonify({"error": "Pega una URL válida de YouTube o YouTube Music."}), 400
    download_root = str(payload.get("download_root") or "").strip()
    load_id = playlist_loader_module.start_playlist_load(url, download_root)
    return jsonify({"load_id": load_id}), 202


@app.get("/api/playlist/loads/<load_id>")
def playlist_load_status(load_id: str):
    try:
        since = int(request.args.get("since", "0"))
    except ValueError:
        since = 0
    status = playlist_loader_module.playlist_load_status(load_id, since)
    if status is None:
        return jsonify({"error": "Carga de playlist no encontrada."}), 404
    return jsonify(status)


@app.post("/api/playlist/loads/<load_id>/cancel")
def playlist_load_cancel(load_id: str):
    if not playlist_loader_module.cancel_playlist_load(load_id):
        return jsonify({"error": "Carga de playlist no encontrada."}), 404
    return jsonify({"ok": True})


@app.post("/api/manifest/check")
def manifest_check():
    payload = request.get_json(silent=True) or {}
    root_value = str(payload.get("download_root") or DEFAULT_DOWNLOAD_DIR).strip()
    playlist_name = str(payload.get("playlist_name") or "Playlist")
    if is_network_path(root_value):
        return jsonify({"error": "Selecciona una carpeta de una unidad local."}), 400
    try:
        folder = Path(root_value).expanduser().resolve() / safe_folder_name(playlist_name)
        return jsonify(folder_manifest_info(folder))
    except (OSError, RuntimeError, ValueError) as exc:
        return jsonify({"error": f"No se pudo comprobar la carpeta: {exc}"}), 400


@app.post("/api/manifest/inspect")
def manifest_inspect():
    payload = request.get_json(silent=True) or {}
    content = payload.get("content")
    if not isinstance(content, str) or len(content) > 2_000_000:
        return jsonify({"error": "El archivo de registro no es válido."}), 400
    try:
        manifest = json.loads(content)
    except ValueError:
        return jsonify({"error": "El archivo no contiene un JSON válido."}), 400
    if (not isinstance(manifest, dict) or manifest.get("app") != "OngakuDownloader"
            or not isinstance(manifest.get("downloaded"), list)):
        return jsonify({"error": "El archivo no es un registro de playlist de OngakuDownloader."}), 400
    return jsonify(manifest_response(manifest))


TRACK_DETAILS_CACHE: dict[str, tuple[float, dict]] = {}
TRACK_DETAILS_TTL = 3600
TRACK_DETAILS_LOCK = threading.Lock()


@app.post("/api/track-details")
def track_details():
    payload = request.get_json(silent=True) or {}
    url = str(payload.get("url", "")).strip()
    include_lyrics = bool(payload.get("include_lyrics", False))
    if not is_youtube_url(url):
        return jsonify({"error": "URL de canción inválida."}), 400
    video_key = video_id_from_url(url) or url
    cache_key = f"{video_key}:{1 if include_lyrics else 0}"
    now = time.time()
    with TRACK_DETAILS_LOCK:
        cached = TRACK_DETAILS_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return jsonify({**cached[1], "cached": True})
    options = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 15, "retries": 1}
    ensure_pot_provider()
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
        caption_url, language, caption_format = choose_caption(info)
        response = {
            "lyrics_available": bool(caption_url),
            "lyrics_language": language,
            "thumbnail": info.get("thumbnail") or "",
        }
        if include_lyrics:
            lyrics_text = ""
            lyrics_error = ""
            if caption_url:
                try:
                    req = Request(caption_url, headers={"User-Agent": "Mozilla/5.0"})
                    with urlopen(req, timeout=15) as remote:
                        raw = remote.read(2_000_000).decode("utf-8", errors="replace")
                    lyrics_text = caption_to_text(raw, caption_format or "vtt")
                except Exception as exc:
                    # A caption download failure must not hide the track details.
                    lyrics_error = f"No se pudo descargar la letra: {clean_error_text(str(exc))[:300]}"
            if not lyrics_text:
                video_id = str(info.get("id") or "") or video_key
                fallback = fetch_youtube_music_lyrics(
                    video_id,
                    title=str(info.get("title") or ""),
                    artist=str(info.get("artist") or info.get("uploader") or info.get("channel") or ""),
                )
                if fallback:
                    lyrics_text = fallback
                    response["lyrics_source"] = "youtube-music"
                    lyrics_error = ""
            if lyrics_text:
                response["lyrics"] = lyrics_text
                response["lyrics_available"] = True
            elif lyrics_error:
                response["lyrics_error"] = lyrics_error
            elif last_lyrics_error():
                response["lyrics_error"] = f"No se pudo consultar YouTube Music: {last_lyrics_error()[:300]}"
            else:
                response["lyrics_available"] = False
        with TRACK_DETAILS_LOCK:
            if len(TRACK_DETAILS_CACHE) >= 80:
                for key in [key for key, value in TRACK_DETAILS_CACHE.items() if value[0] <= now]:
                    TRACK_DETAILS_CACHE.pop(key, None)
                if len(TRACK_DETAILS_CACHE) >= 80:
                    oldest = min(TRACK_DETAILS_CACHE, key=lambda key: TRACK_DETAILS_CACHE[key][0])
                    TRACK_DETAILS_CACHE.pop(oldest, None)
            TRACK_DETAILS_CACHE[cache_key] = (now + TRACK_DETAILS_TTL, dict(response))
        return jsonify(response)
    except Exception as exc:
        return jsonify({"error": f"No se pudieron consultar los detalles: {clean_error_text(str(exc))[:500]}"}), 502


@app.post("/api/downloads")
def start_download():
    payload = request.get_json(silent=True) or {}
    songs = payload.get("songs") or []
    if not isinstance(songs, list) or not songs:
        return jsonify({"error": "Selecciona al menos una canción."}), 400
    if len(songs) > 5000:
        return jsonify({"error": "El límite es de 5000 canciones por trabajo."}), 400
    if any(not isinstance(song, dict) or not is_youtube_url(song.get("url", "")) for song in songs):
        return jsonify({"error": "Todas las canciones deben tener una URL HTTPS de YouTube."}), 400
    if not ffmpeg_available():
        return jsonify({"error": "FFmpeg no está disponible. Instálalo o añádelo al PATH antes de descargar."}), 503

    fmt = str(payload.get("format", "opus")).lower()
    if fmt not in {"opus", "m4a", "mp3"}:
        return jsonify({"error": "Formato no permitido."}), 400
    quality = normalize_quality(payload.get("quality"))
    try:
        cover_size = int(payload.get("cover_size", 500))
        concurrency = int(payload.get("concurrency", 4))
        timeout_minutes = int(payload.get("timeout_minutes", 15))
    except (TypeError, ValueError):
        return jsonify({"error": "Los valores de portada, descargas simultáneas y tiempo máximo deben ser numéricos."}), 400
    if cover_size not in {320, 500, 1000}:
        cover_size = 500

    root_value = str(payload.get("download_root") or DEFAULT_DOWNLOAD_DIR).strip()
    if is_network_path(root_value):
        return jsonify({"error": "Selecciona una carpeta de una unidad local."}), 400
    root = Path(root_value).expanduser().resolve()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return jsonify({"error": f"No se puede usar la carpeta de destino: {exc}"}), 400
    playlist_dir = root / safe_folder_name(str(payload.get("playlist_name") or "Playlist"))
    try:
        playlist_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return jsonify({"error": f"No se puede crear la carpeta de la playlist: {exc}"}), 400
    remove_video_ids_from_filenames(playlist_dir)
    disk_warning = ""
    try:
        free_bytes = shutil.disk_usage(root).free
        estimated_bytes = len(songs) * 4 * 1024 * 1024
        if free_bytes < estimated_bytes:
            disk_warning = (
                f"Queda poco espacio en disco: {free_bytes / 1024 ** 3:.2f} GB libres; "
                f"se estiman ~{estimated_bytes / 1024 ** 3:.2f} GB para {len(songs)} canciones."
            )
    except OSError:
        pass

    requested_id = str(payload.get("job_id") or "")
    job_id = requested_id if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", requested_id) else str(uuid.uuid4())
    options = {
        "format": fmt,
        "quality": quality,
        "cover": bool(payload.get("cover", True)),
        "cover_size": cover_size,
        "lyrics": bool(payload.get("lyrics", True)),
        "fast_aac": bool(payload.get("fast_aac", True)),
        "concurrency": max(1, min(8, concurrency)),
        "timeout_minutes": max(2, min(60, timeout_minutes)),
        "playlist_name": str(payload.get("playlist_name") or "Playlist"),
    }

    # Register the job before the preflight so /cancel can abort it while the
    # access test is still running.
    purge_old_jobs()
    job = DownloadJob(job_id, songs, playlist_dir, options)
    with jobs_lock:
        if job_id in jobs:
            return jsonify({"error": "Ese trabajo ya existe."}), 409
        jobs[job_id] = job

    access_ok, access_error = preflight_download(options, songs[0], job.cancel_event)
    if job.cancel_event.is_set():
        with jobs_lock:
            jobs.pop(job_id, None)
        return jsonify({"error": "Prueba previa cancelada.", "cancelled": True}), 409
    if not access_ok:
        with jobs_lock:
            jobs.pop(job_id, None)
        return jsonify({
            "error": "La prueba previa falló; no se inició la cola completa. " + access_error,
            "preflight_failed": True,
        }), 422
    with job.lock:
        job.status = "queued"
    save_pending_job(job)
    threading.Thread(target=run_job, args=(job,), daemon=True, name=f"job-{job_id[:8]}").start()
    return jsonify({"job_id": job_id, "download_path": str(playlist_dir), "disk_warning": disk_warning}), 202


@app.get("/api/downloads/<job_id>")
def download_status(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Trabajo no encontrado."}), 404
    return jsonify(public_job(job))


@app.post("/api/downloads/<job_id>/cancel")
def cancel_download(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Trabajo no encontrado."}), 404
    job.cancel_event.set()
    with job.lock:
        job.status = "cancelling"
        running = list(job.processes.values())
    for process in running:
        terminate_process_tree(process)
    return jsonify({"ok": True, "status": "cancelling"})


@app.post("/api/open-folder")
def open_folder():
    payload = request.get_json(silent=True) or {}
    path_value = str(payload.get("path") or DEFAULT_DOWNLOAD_DIR)
    if is_network_path(path_value):
        return jsonify({"error": "Selecciona una carpeta de una unidad local."}), 400
    path = Path(path_value).resolve()
    if not path.exists() or not path.is_dir():
        return jsonify({"error": "La carpeta no existe."}), 404
    try:
        if os.name == "nt":
            os.startfile(str(path))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return jsonify({"ok": True})
    except OSError as exc:
        return jsonify({"error": str(exc)}), 500


@app.post("/api/select-folder")
def select_folder():
    payload = request.get_json(silent=True) or {}
    initial_value = str(payload.get("initial") or DEFAULT_DOWNLOAD_DIR)
    if is_network_path(initial_value):
        return jsonify({"error": "Selecciona una carpeta de una unidad local."}), 400
    initial = Path(initial_value).expanduser()
    if not initial.is_dir():
        initial = DEFAULT_DOWNLOAD_DIR
    try:
        selected = pick_folder(str(initial))
        return jsonify({"path": selected or "", "cancelled": not bool(selected)})
    except Exception as exc:
        return jsonify({"error": f"No se pudo abrir el selector de carpetas: {exc}"}), 500


@app.get("/api/update/check")
def update_check():
    try:
        return jsonify(updater_module.check_for_updates(force=request.args.get("force") == "1"))
    except ValueError as exc:
        return jsonify({"error": str(exc), "update_available": False}), 502


@app.post("/api/update/install")
def update_install():
    try:
        return jsonify(updater_module.install_update()), 202
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/diagnostics/log")
def diagnostics_log():
    path = core.DATA_DIR / "logs" / "app.log"
    lines: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-250:]
    except OSError:
        pass
    return jsonify({"path": str(path), "exists": path.is_file(), "lines": lines})


PREVIEW_CACHE: dict[str, tuple[float, str]] = {}
PREVIEW_CACHE_TTL = 3600
PREVIEW_LOCK = threading.Lock()


@app.post("/api/preview")
def preview_track():
    payload = request.get_json(silent=True) or {}
    url = str(payload.get("url") or "").strip()
    if not is_youtube_url(url):
        return jsonify({"error": "URL de canción inválida."}), 400
    video_id = video_id_from_url(url) or url
    force = bool(payload.get("force"))
    cache_key = video_id
    now = time.time()
    with PREVIEW_LOCK:
        if force:
            PREVIEW_CACHE.pop(cache_key, None)
        cached = PREVIEW_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return jsonify({"audio_url": cached[1], "cached": True})
    try:
        audio_url = ytdlp_module.extract_audio_url({"url": url, "id": video_id}, {})
    except Exception as exc:
        return jsonify({"error": f"No se pudo preparar la vista previa: {clean_error_text(str(exc))[:400]}"}), 502
    with PREVIEW_LOCK:
        if len(PREVIEW_CACHE) >= 40:
            for key in [k for k, value in PREVIEW_CACHE.items() if value[0] <= now]:
                PREVIEW_CACHE.pop(key, None)
            if len(PREVIEW_CACHE) >= 40:
                oldest = min(PREVIEW_CACHE, key=lambda key: PREVIEW_CACHE[key][0])
                PREVIEW_CACHE.pop(oldest, None)
        PREVIEW_CACHE[cache_key] = (now + PREVIEW_CACHE_TTL, audio_url)
    return jsonify({"audio_url": audio_url})


LYRICS_CACHE: dict[str, tuple[float, dict]] = {}
LYRICS_CACHE_TTL = 3600
LYRICS_LOCK = threading.Lock()


@app.post("/api/lyrics")
def timed_lyrics():
    payload = request.get_json(silent=True) or {}
    url = str(payload.get("url") or "").strip()
    if not is_youtube_url(url):
        return jsonify({"error": "URL de canción inválida."}), 400
    video_id = video_id_from_url(url)
    if not video_id:
        return jsonify({"error": "No se pudo identificar la canción."}), 400
    now = time.time()
    with LYRICS_LOCK:
        cached = LYRICS_CACHE.get(video_id)
        if cached and cached[0] > now:
            return jsonify({**cached[1], "cached": True})
    data = lyrics_module.fetch_youtube_music_timed_lyrics(
        video_id, title=str(payload.get("title") or ""), artist=str(payload.get("artist") or "")
    )
    response = {
        "lines": data.get("lines") or [],
        "synced": bool(data.get("synced")),
        "lyrics": data.get("lyrics") or "",
        "source": "youtube-music" if (data.get("lyrics") or data.get("lines")) else "",
    }
    if data.get("error"):
        response["lyrics_error"] = str(data["error"])[:300]
    with LYRICS_LOCK:
        if response["lyrics"] or response["lines"]:
            if len(LYRICS_CACHE) >= 60:
                oldest = min(LYRICS_CACHE, key=lambda key: LYRICS_CACHE[key][0])
                LYRICS_CACHE.pop(oldest, None)
            LYRICS_CACHE[video_id] = (now + LYRICS_CACHE_TTL, response)
    return jsonify(response)
