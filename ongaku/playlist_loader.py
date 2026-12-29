"""Carga progresiva de playlists (streaming de páginas de YouTube).

yt-dlp con ``extract_info(..., process=False)`` devuelve la primera página en
~1-2 s y entrega el resto mediante un generador. Aquí se recorre en un hilo y
la interfaz va recibiendo las canciones por tandas mientras siguen llegando.
Las playlists planas no necesitan PO tokens, así que no se arranca el
proveedor para cargarlas.
"""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path

import yt_dlp

from .core import DEFAULT_DOWNLOAD_DIR, clean_error_text, is_network_path, safe_folder_name
from .manifest import folder_manifest_info

MAX_PLAYLIST_ENTRIES = 5000
LOAD_RETENTION_SECONDS = 1800

_loads: dict[str, dict] = {}
_loads_lock = threading.Lock()


def _friendly_error(raw: str) -> str:
    detail = clean_error_text(raw)
    lowered = detail.lower()
    if "10013" in detail or "socket no permitido" in lowered:
        detail = ("Windows bloqueó la conexión de Python a YouTube. Cierra otras instancias, "
                  "inicia la aplicación con start.bat y permite Python en el Firewall de Windows si aparece el aviso.")
    elif ("http error 429" in lowered or "too many requests" in lowered or "rate limit" in lowered
            or "not a bot" in lowered or ("confirm you" in lowered and "sign in" in lowered)):
        detail = ("YouTube limitó temporalmente las peticiones o pidió confirmar que no eres un bot (HTTP 429). "
                  "Espera unos minutos antes de volver a cargar la playlist.")
    elif ("private" in lowered or "sign in" in lowered or "login" in lowered
            or "members-only" in lowered):
        detail = ("La playlist parece privada o requiere iniciar sesión. Esta aplicación solo admite playlists "
                  "públicas o no listadas (no usa sesiones ni cookies de navegador).")
    return f"No se pudo leer la playlist. {detail}"


def _purge_old_loads(now: float) -> None:
    with _loads_lock:
        expired = [
            load_id for load_id, load in _loads.items()
            if load.get("status") != "loading" and now - float(load.get("updated_at") or 0) > LOAD_RETENTION_SECONDS
        ]
        for load_id in expired:
            _loads.pop(load_id, None)
        if len(_loads) > 60:
            finished = sorted(
                (load_id for load_id, load in _loads.items() if load.get("status") != "loading"),
                key=lambda load_id: _loads[load_id].get("updated_at") or 0,
            )
            for load_id in finished[:len(_loads) - 60]:
                _loads.pop(load_id, None)


def _song_from_entry(entry: dict, index: int, downloaded_ids: set[str]) -> dict:
    video_id = str(entry.get("id") or "")
    track_url = entry.get("webpage_url") or entry.get("url") or ""
    if video_id and not str(track_url).startswith(("http://", "https://")):
        track_url = f"https://www.youtube.com/watch?v={video_id}"
    thumbnails = entry.get("thumbnails") or []
    thumbnail = entry.get("thumbnail") or (thumbnails[-1].get("url") if thumbnails and isinstance(thumbnails[-1], dict) else "")
    song_id = video_id or f"item-{index}"
    return {
        "id": song_id,
        "index": index,
        "title": entry.get("title") or "Título desconocido",
        "artist": entry.get("artist") or entry.get("uploader") or entry.get("channel") or "Artista desconocido",
        "duration": entry.get("duration"),
        "thumbnail": thumbnail,
        "url": track_url,
        "downloaded": song_id in downloaded_ids,
    }


def _run_load(load_id: str, url: str, download_root: str) -> None:
    options = {
        "extract_flat": "in_playlist",
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": False,
        "socket_timeout": 20,
        "retries": 2,
        "playlistend": MAX_PLAYLIST_ENTRIES,
    }
    entries = None
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
            if not info:
                raise RuntimeError("YouTube no devolvió información para ese enlace.")
            title = str(info.get("title") or "Playlist")
            uploader = str(info.get("uploader") or info.get("channel") or "")
            total_value = info.get("playlist_count") or info.get("n_entries")
            try:
                total = int(total_value) if total_value else None
            except (TypeError, ValueError):
                total = None

            manifest_info: dict = {}
            try:
                root_value = str(download_root or DEFAULT_DOWNLOAD_DIR).strip()
                if root_value and not is_network_path(root_value):
                    folder = Path(root_value).expanduser().resolve() / safe_folder_name(title)
                    manifest_info = folder_manifest_info(folder)
            except (OSError, RuntimeError, ValueError):
                manifest_info = {}
            downloaded_ids = set(manifest_info.get("downloaded_ids") or [])

            with _loads_lock:
                load = _loads.get(load_id)
                if not load:
                    return
                thumbnails = info.get("thumbnails") or []
                playlist_thumbnail = info.get("thumbnail") or (
                    thumbnails[-1].get("url") if thumbnails and isinstance(thumbnails[-1], dict) else ""
                )
                load.update({
                    "title": title,
                    "uploader": uploader,
                    "total": total,
                    "thumbnail": playlist_thumbnail,
                    "downloaded_ids": sorted(downloaded_ids),
                    "manifest_info": manifest_info,
                    "updated_at": time.time(),
                })

            entries = info.get("entries")
            if entries is None:
                entries = [info]
            position = 0
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                with _loads_lock:
                    load = _loads.get(load_id)
                    if not load or load["cancel_event"].is_set():
                        break
                song = _song_from_entry(entry, position + 1, downloaded_ids)
                position += 1
                with _loads_lock:
                    load = _loads.get(load_id)
                    if not load:
                        break
                    load["songs"].append(song)
                    if not load.get("thumbnail") and song.get("thumbnail"):
                        load["thumbnail"] = song["thumbnail"]
                    load["updated_at"] = time.time()
            with _loads_lock:
                load = _loads.get(load_id)
                if load:
                    load["status"] = "cancelled" if load["cancel_event"].is_set() else "done"
                    load["updated_at"] = time.time()
            if position == 0:
                with _loads_lock:
                    load = _loads.get(load_id)
                    if load and load["status"] == "done":
                        load["status"] = "error"
                        load["error"] = "La playlist no contiene canciones accesibles."
    except Exception as exc:
        with _loads_lock:
            load = _loads.get(load_id)
            if load:
                load["status"] = "error"
                load["error"] = _friendly_error(str(exc))
                load["updated_at"] = time.time()
    finally:
        close = getattr(entries, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def start_playlist_load(url: str, download_root: str = "") -> str:
    load_id = str(uuid.uuid4())
    now = time.time()
    _purge_old_loads(now)
    with _loads_lock:
        _loads[load_id] = {
            "id": load_id,
            "status": "loading",
            "title": "",
            "uploader": "",
            "thumbnail": "",
            "total": None,
            "songs": [],
            "error": "",
            "downloaded_ids": [],
            "manifest_info": {},
            "cancel_event": threading.Event(),
            "created_at": now,
            "updated_at": now,
        }
    thread = threading.Thread(
        target=_run_load, args=(load_id, url, download_root),
        daemon=True, name=f"playlist-load-{load_id[:8]}",
    )
    thread.start()
    return load_id


def playlist_load_status(load_id: str, since: int = 0) -> dict | None:
    with _loads_lock:
        load = _loads.get(load_id)
        if not load:
            return None
        songs = load["songs"]
        since = max(0, min(int(since), len(songs)))
        first_request = since == 0
        new_songs = [dict(song) for song in songs[since:]]
        manifest_info = load.get("manifest_info") or {}
        response = {
            "id": load_id,
            "status": load["status"],
            "title": load["title"],
            "uploader": load["uploader"],
            "thumbnail": load.get("thumbnail") or "",
            "total": load["total"],
            "error": load["error"],
            "songs": new_songs,
            "count": len(songs),
            "next_offset": len(songs),
            "found": bool(manifest_info.get("found")),
            "downloaded_count": manifest_info.get("downloaded_count", 0),
            "updated_at": manifest_info.get("updated_at"),
            "playlist_title": manifest_info.get("playlist_title"),
            "folder": manifest_info.get("folder"),
        }
        if first_request:
            # Listas pesadas solo en la primera consulta; en los polls
            # incrementales el frontend ya las conserva y no se reenvían.
            response["downloaded_ids"] = list(load["downloaded_ids"])
            response["failed_entries"] = manifest_info.get("failed_entries") or []
        return response


def cancel_playlist_load(load_id: str) -> bool:
    with _loads_lock:
        load = _loads.get(load_id)
        if not load:
            return False
        load["cancel_event"].set()
        return True
