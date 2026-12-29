"""Download jobs, per-track retries, lyrics queue and pending-job recovery."""
from __future__ import annotations

import concurrent.futures
import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .core import APP_DIR, DATA_DIR, append_app_log, clean_error_text, is_youtube_url, normalize_youtube_url, terminate_process_tree
from .lyrics import embed_lyrics_and_cleanup, fetch_lyrics_best_effort
from .manifest import manifest_song_ids, read_playlist_manifest, update_playlist_manifest
from .ytdlp import build_command, invalidate_pot_cache, retry_profiles_for_error

jobs: dict[str, "DownloadJob"] = {}
jobs_lock = threading.Lock()
TERMINAL_JOB_STATUSES = {"completed", "completed_with_errors", "cancelled", "blocked"}
JOB_RETENTION_SECONDS = 3600
PENDING_JOB_FILE = DATA_DIR / "pending-job.json"
DOWNLOAD_PROGRESS = re.compile(r"^\[download\]\s+(\d+(?:\.\d+)?)%")
QUALITY_LINE = re.compile(r"^\[ongaku-quality\]\s+(.+)$")
RATE_LIMIT_MARKERS = ("http error 429", "too many requests", "rate limit exceeded")
RATE_LIMIT_COOLDOWN_SECONDS = 30
RATE_LIMIT_MAX_COOLDOWN_SECONDS = 60
MAX_RATE_LIMIT_RETRIES = 3
MANIFEST_SAVE_INTERVAL_SECONDS = 2.0



def public_job(job: "DownloadJob") -> dict:
    with job.lock:
        return {
            "id": job.id,
            "status": job.status,
            "total": job.total,
            "finished": job.finished,
            "succeeded": job.succeeded,
            "failed": job.failed,
            "cancelled_count": job.cancelled_count,
            "active": [dict(item) for item in job.active.values()],
            "errors": list(job.errors),
            "results": list(job.results),
            "warnings": list(job.warnings),
            "fatal_error": job.fatal_error,
            "download_path": str(job.download_path),
            "cancel_requested": job.cancel_event.is_set(),
            "created_at": job.created_at,
            "started_at": job.started_at,
            "concurrency_limit": job.concurrency_limit,
            "rate_limit_until": job.rate_limit_until,
            "rate_limit_events": job.rate_limit_events,
            "cooldown_active": float(job.rate_limit_until or 0.0) > time.time(),
        }


@dataclass
class DownloadJob:
    id: str
    songs: list[dict]
    download_path: Path
    options: dict
    status: str = "queued"
    finished: int = 0
    succeeded: int = 0
    failed: int = 0
    cancelled_count: int = 0
    errors: list[dict] = field(default_factory=list)
    results: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    fatal_error: str = ""
    active: dict[str, dict] = field(default_factory=dict)
    processes: dict[str, subprocess.Popen] = field(default_factory=dict)
    lyrics_futures: list[tuple[dict, concurrent.futures.Future]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    last_manifest_save: float = 0.0
    manifest_lock: threading.Lock = field(default_factory=threading.Lock)
    concurrency_limit: int = 0
    active_attempts: int = 0
    rate_limit_until: float = 0.0
    rate_limit_events: int = 0
    cancel_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def total(self) -> int:
        return len(self.songs)


def save_pending_job(job: DownloadJob) -> None:
    """Persist the queue so an interrupted download resumes on next launch."""
    spec = {
        "job_id": job.id,
        "songs": job.songs,
        "download_path": str(job.download_path),
        "options": job.options,
    }
    try:
        PENDING_JOB_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = PENDING_JOB_FILE.with_name(PENDING_JOB_FILE.name + ".tmp")
        temporary.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        temporary.replace(PENDING_JOB_FILE)
    except OSError:
        pass


def clear_pending_job(job_id: str | None = None) -> None:
    try:
        if job_id is not None:
            data = json.loads(PENDING_JOB_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("job_id") != job_id:
                return
        PENDING_JOB_FILE.unlink(missing_ok=True)
    except (OSError, ValueError):
        try:
            PENDING_JOB_FILE.unlink(missing_ok=True)
        except OSError:
            pass


def resume_pending_job(start_thread: bool = True) -> DownloadJob | None:
    """Requeue an interrupted job, skipping songs already in the manifest."""
    try:
        data = json.loads(PENDING_JOB_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        clear_pending_job()
        return None
    job_id = str(data.get("job_id") or "")
    songs = data.get("songs")
    options = data.get("options")
    download_path = str(data.get("download_path") or "")
    valid = (
        re.fullmatch(r"[A-Za-z0-9_-]{8,64}", job_id)
        and isinstance(songs, list) and isinstance(options, dict) and download_path
    )
    folder = Path(download_path) if valid else None
    if not valid or folder is None or not folder.is_dir():
        clear_pending_job()
        return None
    done_ids = manifest_song_ids(read_playlist_manifest(folder))
    remaining = []
    for song in songs:
        if not isinstance(song, dict):
            continue
        url = normalize_youtube_url(str(song.get("url") or ""))
        if not is_youtube_url(url) or str(song.get("id") or "") in done_ids:
            continue
        remaining.append({**song, "url": url})
    if not remaining:
        clear_pending_job()
        return None
    with jobs_lock:
        if job_id in jobs:
            return jobs[job_id]
        job = DownloadJob(job_id, remaining, folder, options)
        jobs[job_id] = job
    if start_thread:
        threading.Thread(target=run_job, args=(job,), daemon=True, name=f"job-{job_id[:8]}").start()
    return job


def song_key_for(song: dict) -> str:
    """Unique key per playlist entry, even when a video appears twice."""
    identity = str(song.get("id") or "track")
    index = song.get("index")
    position = str(index) if index not in (None, "") else uuid.uuid4().hex
    return f"{identity}:{position}"


def is_rate_limit_error(text: str) -> bool:
    lowered = str(text or "").lower()
    return any(marker in lowered for marker in RATE_LIMIT_MARKERS)


def save_playlist_manifest_throttled(job: DownloadJob, force: bool = False) -> None:
    """Write the playlist manifest at most once every few seconds mid-job."""
    now = time.time()
    with job.lock:
        if not force and now - job.last_manifest_save < MANIFEST_SAVE_INTERVAL_SECONDS:
            return
        job.last_manifest_save = now
    with job.manifest_lock:
        update_playlist_manifest(job)


def trigger_rate_limit_cooldown(job: DownloadJob) -> tuple[float, int]:
    """Pause the queue and halve the effective concurrency after a 429."""
    with job.lock:
        job.rate_limit_events += 1
        current_limit = int(job.concurrency_limit or job.options.get("concurrency", 4) or 1)
        job.concurrency_limit = max(1, current_limit // 2)
        delay = min(
            RATE_LIMIT_MAX_COOLDOWN_SECONDS,
            RATE_LIMIT_COOLDOWN_SECONDS * (2 ** min(job.rate_limit_events - 1, 1)),
        )
        job.rate_limit_until = max(float(job.rate_limit_until or 0.0), time.time() + delay)
        return delay, job.concurrency_limit


def wait_for_cooldown(job: DownloadJob) -> None:
    while True:
        if job.cancel_event.is_set():
            raise InterruptedError("Cancelada por el usuario")
        with job.lock:
            remaining = float(job.rate_limit_until or 0.0) - time.time()
        if remaining <= 0:
            return
        if job.cancel_event.wait(min(remaining, 0.5)):
            raise InterruptedError("Cancelada por el usuario")


def acquire_attempt_slot(job: DownloadJob) -> None:
    """Gate concurrent attempts by the dynamic (reducible) concurrency limit."""
    while True:
        if job.cancel_event.is_set():
            raise InterruptedError("Cancelada por el usuario")
        with job.lock:
            limit = max(1, int(job.concurrency_limit or job.options.get("concurrency", 4) or 1))
            cooldown_left = float(job.rate_limit_until or 0.0) - time.time()
            if cooldown_left <= 0 and job.active_attempts < limit:
                job.active_attempts += 1
                return
        if job.cancel_event.wait(0.1):
            raise InterruptedError("Cancelada por el usuario")


def release_attempt_slot(job: DownloadJob) -> None:
    with job.lock:
        job.active_attempts = max(0, int(job.active_attempts or 0) - 1)


def download_one(
    job: DownloadJob,
    song: dict,
    lyrics_executor: concurrent.futures.ThreadPoolExecutor | None = None,
) -> None:
    song_key = song_key_for(song)
    if job.cancel_event.is_set():
        with job.lock:
            job.cancelled_count += 1
            job.finished += 1
        return

    started = time.time()
    creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = None
    completed_successfully = False
    lyrics_scheduled = False
    try:
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"
        deadline = started + int(job.options.get("timeout_minutes", 15)) * 60
        profiles = ["default,mweb"]
        attempted_profiles: list[str] = []
        final_error = ""
        quality_note = ""
        attempt_index = 0
        rate_limit_retries = 0

        while attempt_index < len(profiles):
            profile = profiles[attempt_index]
            attempted_profiles.append(profile)
            acquire_attempt_slot(job)
            try:
                wait_for_cooldown(job)
                with job.lock:
                    job.active[song_key] = {
                        "id": song_key,
                        "title": song.get("title", "Canción"),
                        "started_at": started,
                        "progress": 0.0,
                        "attempt": len(attempted_profiles),
                        "profile": profile,
                    }
                process = subprocess.Popen(
                    build_command(job, song, profile),
                    cwd=str(APP_DIR),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creation_flags,
                    start_new_session=(os.name != "nt"),
                    env=child_env,
                )
                with job.lock:
                    job.processes[song_key] = process

                output_lines: list[str] = []
                output_queue: queue.Queue[str | None] = queue.Queue()

                def read_output(current_process: subprocess.Popen = process) -> None:
                    if current_process.stdout:
                        for captured_line in iter(current_process.stdout.readline, ""):
                            output_queue.put(captured_line)
                    output_queue.put(None)

                threading.Thread(target=read_output, daemon=True, name=f"output-{song_key[:8]}-{len(attempted_profiles)}").start()
                while process.poll() is None:
                    if job.cancel_event.is_set():
                        terminate_process_tree(process)
                        raise InterruptedError("Cancelada por el usuario")
                    if time.time() > deadline:
                        terminate_process_tree(process)
                        raise TimeoutError(f"Superó el límite de {job.options.get('timeout_minutes', 15)} minutos")
                    try:
                        line = output_queue.get(timeout=0.2)
                        if line:
                            stripped = line.rstrip()
                            output_lines.append(stripped)
                            output_lines = output_lines[-40:]
                            match = DOWNLOAD_PROGRESS.match(stripped)
                            if match:
                                with job.lock:
                                    if song_key in job.active:
                                        job.active[song_key]["progress"] = min(100.0, float(match.group(1)))
                            quality_match = QUALITY_LINE.match(stripped)
                            if quality_match:
                                quality_note = quality_match.group(1).strip()
                                with job.lock:
                                    if song_key in job.active:
                                        job.active[song_key]["quality"] = quality_note
                    except queue.Empty:
                        pass
                while True:
                    try:
                        line = output_queue.get_nowait()
                        if line:
                            stripped = line.rstrip()
                            output_lines.append(stripped)
                            quality_match = QUALITY_LINE.match(stripped)
                            if quality_match:
                                quality_note = quality_match.group(1).strip()
                    except queue.Empty:
                        break
            finally:
                release_attempt_slot(job)
                with job.lock:
                    job.active.pop(song_key, None)

            if process.returncode == 0:
                final_error = ""
                break

            meaningful = [line for line in output_lines if line.strip()]
            final_error = clean_error_text("\n".join(meaningful[-12:])) or f"yt-dlp terminó con código {process.returncode}"
            lowered_error = final_error.lower()
            auth_blocked_now = "sign in to confirm" in lowered_error and "not a bot" in lowered_error
            if is_rate_limit_error(final_error) and not auth_blocked_now and rate_limit_retries < MAX_RATE_LIMIT_RETRIES:
                delay, new_limit = trigger_rate_limit_cooldown(job)
                append_app_log(
                    f"[límite] YouTube 429 en «{song.get('title', 'Canción')}»: pausa automática de {int(delay)} s, concurrencia {new_limit}."
                )
                embed_lyrics_and_cleanup(job, song, success=False)
                wait_for_cooldown(job)
                rate_limit_retries += 1
                profiles = ["default,mweb"]
                attempt_index = 0
                final_error = ""
                with job.lock:
                    if song_key in job.active:
                        job.active[song_key]["cooldown_retry"] = rate_limit_retries
                continue
            fallbacks = retry_profiles_for_error(final_error)
            for fallback in fallbacks:
                if fallback not in profiles:
                    profiles.append(fallback)
            if attempt_index + 1 >= len(profiles):
                break

            if "403" in final_error or "po token" in final_error.lower():
                invalidate_pot_cache()
            embed_lyrics_and_cleanup(job, song, success=False)
            time.sleep(min(5, 2 + attempt_index))
            attempt_index += 1

        if final_error:
            tried = ", ".join(attempted_profiles)
            if "video unavailable" in final_error.lower():
                raise RuntimeError(
                    f"El video original ya no está disponible en YouTube. Se probaron otros clientes ({tried}) sin éxito.\n{final_error}"
                )
            raise RuntimeError(f"Falló después de probar estos clientes: {tried}.\n{final_error}")

        if job.options.get("lyrics") and lyrics_executor is not None:
            lyrics_future = lyrics_executor.submit(fetch_lyrics_best_effort, job, song)
            with job.lock:
                job.lyrics_futures.append((song, lyrics_future))
            lyrics_scheduled = True
        if quality_note:
            append_app_log(f"[calidad] {song.get('title', 'Canción')}: {quality_note}")
        with job.lock:
            job.succeeded += 1
            result = {
                "song": song,
                "status": "completed",
                "profile": attempted_profiles[-1],
                "attempts": len(attempted_profiles),
            }
            if quality_note:
                result["quality"] = quality_note
            if len(attempted_profiles) > 1:
                result["recovered_after_retry"] = True
                job.warnings.append({
                    "song": song,
                    "warning": f"Descarga recuperada automáticamente tras {len(attempted_profiles)} intentos.",
                })
            job.results.append(result)
        save_playlist_manifest_throttled(job)
        completed_successfully = True
    except InterruptedError as exc:
        with job.lock:
            job.cancelled_count += 1
            job.results.append({"song": song, "status": "cancelled", "error": str(exc)})
    except Exception as exc:
        error_text = clean_error_text(str(exc))[:4000]
        with job.lock:
            job.failed += 1
            job.errors.append({"song": song, "error": error_text})
            job.results.append({"song": song, "status": "failed", "error": error_text})
            lowered_error = error_text.lower()
            auth_blocked = "sign in to confirm" in lowered_error and "not a bot" in lowered_error
            # Un fallo de EJS/"page needs to be reloaded" puede ser transitorio
            # en una sola canción: se registra como error individual y no se
            # cancela toda la cola. Solo el bloqueo explícito de sesión/bot
            # detiene el trabajo completo.
            if auth_blocked:
                job.fatal_error = (
                    "YouTube pidió iniciar sesión o confirmar que no eres un bot. Esta aplicación no usa sesiones ni cookies: solo admite contenido público o no listado. Inténtalo de nuevo más tarde o desde otra conexión."
                )
                job.cancel_event.set()
        save_playlist_manifest_throttled(job)
    finally:
        if not completed_successfully or not lyrics_scheduled:
            embed_lyrics_and_cleanup(job, song, completed_successfully)
        with job.lock:
            job.active.pop(song_key, None)
            job.processes.pop(song_key, None)
            job.finished += 1


def run_job(job: DownloadJob) -> None:
    workers = max(1, min(8, int(job.options.get("concurrency", 4))))
    with job.lock:
        job.status = "downloading"
        if job.started_at is None:
            job.started_at = time.time()
        job.concurrency_limit = workers
        job.active_attempts = 0
    # La consulta de subtítulos sigue serializada con lyrics_lock, pero dos
    # workers permiten que la búsqueda de respaldo en YouTube Music de una
    # canción se solape con la siguiente y evitan una cola larga al final.
    lyrics_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="lyrics")
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="track") as executor:
            futures = [executor.submit(download_one, job, song, lyrics_executor) for song in job.songs]
            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except Exception:
                    pass
        with job.lock:
            if job.options.get("lyrics") and not job.cancel_event.is_set():
                job.status = "adding_lyrics"
    finally:
        lyrics_executor.shutdown(wait=True, cancel_futures=job.cancel_event.is_set())
        # Pending lyric tasks cancelled on shutdown never run their own
        # cleanup, so finalize the audio files of those songs here.
        for song, future in list(job.lyrics_futures):
            if future.cancelled():
                embed_lyrics_and_cleanup(job, song, success=True)
        save_playlist_manifest_throttled(job, force=True)
    with job.lock:
        job.status = "blocked" if job.fatal_error else ("cancelled" if job.cancel_event.is_set() else ("completed_with_errors" if job.failed else "completed"))
    clear_pending_job(job.id)


def taskbar_states() -> dict[str, dict]:
    """Snapshot of job progress for the Windows taskbar button."""
    states: dict[str, dict] = {}
    with jobs_lock:
        snapshot = list(jobs.items())
    for job_id, job in snapshot:
        with job.lock:
            status = job.status
            total = job.total
            finished = job.finished
            failed = job.failed
            active_progress = 0.0
            for item in job.active.values():
                try:
                    value = float(item.get("progress", 0.0))
                except (TypeError, ValueError):
                    value = 0.0
                if value == value:
                    active_progress += max(0.0, min(100.0, value)) / 100.0
        percent = min(100.0, (finished + active_progress) / total * 100.0) if total > 0 else 0.0
        if status == "queued":
            states[job_id] = {"status": "queued", "progress": 0.0}
        elif status in {"downloading", "adding_lyrics", "cancelling"}:
            if status == "adding_lyrics" and total > 0:
                percent = max(percent, 99.0)
            states[job_id] = {"status": "running", "progress": percent}
        elif status in {"completed_with_errors", "blocked"} or failed:
            states[job_id] = {"status": "error", "progress": 100.0}
        else:
            states[job_id] = {"status": "done", "progress": 100.0}
    return states


def purge_old_jobs() -> None:
    """Forget finished jobs after an hour so long sessions do not grow forever."""
    cutoff = time.time() - JOB_RETENTION_SECONDS
    with jobs_lock:
        for job_id, job in list(jobs.items()):
            if job.status in TERMINAL_JOB_STATUSES and job.created_at < cutoff:
                jobs.pop(job_id, None)
