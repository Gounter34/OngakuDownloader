"""Playlist download registry (ongaku-playlist.json)."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

PLAYLIST_MANIFEST_NAME = "ongaku-playlist.json"
MANIFEST_VERSION = 1



def read_playlist_manifest(folder: Path) -> dict:
    """Read the JSON registry that lists the songs already downloaded."""
    try:
        data = json.loads((folder / PLAYLIST_MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("app") != "OngakuDownloader":
        return {}
    if not isinstance(data.get("downloaded"), list):
        return {}
    return data


def manifest_song_ids(manifest: dict) -> set[str]:
    ids: set[str] = set()
    for item in manifest.get("downloaded") or []:
        if isinstance(item, dict) and item.get("id"):
            ids.add(str(item["id"]))
    return ids


def manifest_failed_entries(manifest: dict) -> list[dict]:
    entries: list[dict] = []
    for item in manifest.get("failed") or []:
        if isinstance(item, dict) and item.get("id"):
            entries.append(item)
    return entries


def manifest_response(manifest: dict, folder: Path | None = None) -> dict:
    ids = sorted(manifest_song_ids(manifest)) if manifest else []
    failed = manifest_failed_entries(manifest) if manifest else []
    return {
        "found": bool(manifest),
        "downloaded_ids": ids,
        "downloaded_count": len(ids),
        "failed_entries": failed,
        "failed_ids": sorted({str(item["id"]) for item in failed}),
        "updated_at": manifest.get("updated_at") if manifest else None,
        "first_downloaded_at": manifest.get("first_downloaded_at") if manifest else None,
        "playlist_title": manifest.get("playlist_title") if manifest else None,
        "folder": str(folder) if folder is not None else None,
    }


def folder_manifest_info(folder: Path) -> dict:
    return manifest_response(read_playlist_manifest(folder), folder)


def update_playlist_manifest(job: "DownloadJob") -> None:
    """Record every song that finished downloading in the playlist folder."""
    with job.lock:
        results_snapshot = list(job.results)
    completed = [
        result["song"] for result in results_snapshot
        if result.get("status") == "completed" and isinstance(result.get("song"), dict)
    ]
    failed = [
        result for result in results_snapshot
        if result.get("status") == "failed" and isinstance(result.get("song"), dict)
    ]
    if not completed and not failed:
        return
    folder = job.download_path
    manifest = read_playlist_manifest(folder)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    entries = {
        str(item["id"]): item for item in manifest.get("downloaded") or []
        if isinstance(item, dict) and item.get("id")
    }
    failed_entries = {
        str(item["id"]): item for item in manifest_failed_entries(manifest)
    }
    for song in completed:
        video_id = str(song.get("id") or "")
        if not video_id:
            continue
        entries[video_id] = {
            "id": video_id,
            "title": str(song.get("title") or ""),
            "artist": str(song.get("artist") or ""),
            "format": str(job.options.get("format") or ""),
            "downloaded_at": now,
        }
        failed_entries.pop(video_id, None)
    for result in failed:
        song = result["song"]
        video_id = str(song.get("id") or "")
        if not video_id:
            continue
        if video_id in entries:
            failed_entries.pop(video_id, None)
            continue
        failed_entries[video_id] = {
            "id": video_id,
            "title": str(song.get("title") or ""),
            "artist": str(song.get("artist") or ""),
            "error": str(result.get("error") or "")[:500],
            "failed_at": now,
        }
    updated = {
        "app": "OngakuDownloader",
        "version": MANIFEST_VERSION,
        "playlist_title": str(manifest.get("playlist_title") or job.options.get("playlist_name") or folder.name),
        "first_downloaded_at": manifest.get("first_downloaded_at") or now,
        "updated_at": now,
        "downloaded": sorted(entries.values(), key=lambda item: str(item.get("downloaded_at") or "")),
        "failed": sorted(failed_entries.values(), key=lambda item: str(item.get("failed_at") or "")),
    }
    path = folder / PLAYLIST_MANIFEST_NAME
    try:
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        with job.lock:
            job.warnings.append({
                "song": {"title": "Registro de la playlist"},
                "warning": f"No se pudo guardar el registro de canciones descargadas: {exc}",
            })
