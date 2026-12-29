"""Comprobación e instalación de actualizaciones desde GitHub Releases.

La comprobación se hace en segundo plano desde la interfaz y nunca bloquea el
arranque. La instalación solo se permite en la app instalada de Windows y con
un instalador publicado en el release oficial del repositorio, verificado con
la suma SHA-256 publicada en SHA256SUMS.txt.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

GITHUB_REPO = "Gounter34/OngakuDownloader"
RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_LIST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=10"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
UPDATE_DIR_NAME = "updates"
CACHE_SECONDS = 600
REQUEST_TIMEOUT = 8
DOWNLOAD_TIMEOUT = 60
CACHE: dict = {"at": 0.0, "value": None}
CACHE_LOCK = threading.Lock()
DOWNLOAD_LOCK = threading.Lock()


def current_version() -> str:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)) / "VERSION")
        candidates.append(Path(sys.executable).resolve().parent / "VERSION")
    candidates.append(Path(__file__).resolve().parent.parent / "VERSION")
    for candidate in candidates:
        try:
            text = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            return text.lstrip("vV")
    return "0.0.0"


def user_agent() -> str:
    return f"OngakuDownloader-Updater/{current_version()}"


def parse_version(value: str):
    """Return a comparable tuple for semantic versions such as 1.2.0-beta.1."""
    text = str(value or "").strip().lstrip("vV")
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?", text)
    if not match:
        return None
    core = tuple(int(part) for part in match.groups()[:3])
    prerelease = match.group(4)
    if prerelease is None:
        return (core, (1,))
    parts = []
    for part in prerelease.split("."):
        parts.append((0, int(part)) if part.isdigit() else (1, part.lower()))
    return (core, (0, tuple(parts)))


def _headers() -> dict:
    return {"User-Agent": user_agent(), "Accept": "application/vnd.github+json"}


def _fetch_json(url: str, timeout: int = REQUEST_TIMEOUT):
    request = Request(url, headers=_headers())
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _fetch_release():
    try:
        return _fetch_json(RELEASES_API)
    except HTTPError as exc:
        if exc.code == 404:
            # Repositories with only pre-releases return 404 from /latest.
            try:
                releases = _fetch_json(RELEASES_LIST_API)
            except HTTPError as list_exc:
                if list_exc.code == 404:
                    raise ValueError("El repositorio de actualizaciones no está disponible públicamente en GitHub.") from list_exc
                raise ValueError(f"GitHub respondió con error {list_exc.code}.") from list_exc
            candidates = [item for item in (releases if isinstance(releases, list) else [])
                          if isinstance(item, dict) and not item.get("draft")]
            candidates.sort(key=lambda item: parse_version(item.get("tag_name")) or ((0, 0, 0), (0,)), reverse=True)
            if candidates:
                return candidates[0]
            raise ValueError("Todavía no hay versiones publicadas en GitHub.") from exc
        if exc.code == 403:
            raise ValueError("GitHub limitó temporalmente las comprobaciones. Inténtalo más tarde.") from exc
        raise ValueError(f"GitHub respondió con error {exc.code}.") from exc
    except URLError as exc:
        raise ValueError("No se pudo conectar con GitHub. Comprueba tu conexión a internet.") from exc
    except (TimeoutError, OSError) as exc:
        raise ValueError("La comprobación de actualizaciones tardó demasiado.") from exc
    except (UnicodeError, ValueError) as exc:
        raise ValueError("GitHub devolvió una respuesta no válida.") from exc


def _release_asset(release: dict, pattern: str, names: tuple[str, ...] = ()):
    for asset in release.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        if re.fullmatch(pattern, name, re.IGNORECASE) or name.lower() in names:
            url = str(asset.get("browser_download_url") or "")
            if url.startswith("https://"):
                return {"name": Path(name).name, "url": url, "size": int(asset.get("size") or 0)}
    return None


def _check_release(release: dict) -> dict:
    current = current_version()
    tag = str(release.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or str(release.get("name") or "").strip().lstrip("vV")
    current_parsed = parse_version(current)
    latest_parsed = parse_version(latest)
    available = bool(latest_parsed and current_parsed and latest_parsed > current_parsed)
    installer = _release_asset(release, r"OngakuDownloader-Setup-[0-9A-Za-z._-]+\.exe")
    checksum = _release_asset(release, r"$^", ("sha256sums.txt", "sha256sums"))
    frozen_windows = os.name == "nt" and bool(getattr(sys, "frozen", False))
    return {
        "current_version": current,
        "latest_version": latest,
        "tag_name": tag,
        "available": available,
        "name": str(release.get("name") or tag or f"v{latest}"),
        "notes": str(release.get("body") or ""),
        "published_at": str(release.get("published_at") or ""),
        "html_url": str(release.get("html_url") or RELEASES_PAGE),
        "asset_name": installer["name"] if installer else "",
        "asset_url": installer["url"] if installer else "",
        "asset_size": installer["size"] if installer else 0,
        "checksum_url": checksum["url"] if checksum else "",
        "can_install": bool(available and installer and frozen_windows),
        "installer_published": bool(installer),
    }


def check_for_updates(force: bool = False) -> dict:
    now = time.time()
    with CACHE_LOCK:
        cached = CACHE.get("value")
        if not force and cached is not None and now - CACHE.get("at", 0) < CACHE_SECONDS:
            return copy.deepcopy(cached)
    release = _fetch_release()
    if not isinstance(release, dict):
        raise ValueError("GitHub devolvió una respuesta no válida.")
    result = _check_release(release)
    result["update_available"] = result.pop("available")
    result["checked_at"] = int(now)
    with CACHE_LOCK:
        CACHE["at"] = now
        CACHE["value"] = copy.deepcopy(result)
    return result


def _download_file(url: str, destination: Path, expected_size: int = 0) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"):
        raise ValueError("La dirección de descarga de la actualización no es válida.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    try:
        request = Request(url, headers={"User-Agent": user_agent(), "Accept": "application/octet-stream"})
        with urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response, temporary.open("wb") as stream:
            expected = int(response.headers.get("Content-Length") or expected_size or 0)
            written = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                stream.write(chunk)
                written += len(chunk)
            if expected and written != expected:
                raise ValueError("La descarga de la actualización se interrumpió antes de terminar.")
        temporary.replace(destination)
    except ValueError:
        temporary.unlink(missing_ok=True)
        raise
    except URLError as exc:
        temporary.unlink(missing_ok=True)
        raise ValueError("No se pudo descargar la actualización desde GitHub.") from exc
    except (TimeoutError, OSError) as exc:
        temporary.unlink(missing_ok=True)
        raise ValueError("La descarga de la actualización tardó demasiado o falló.") from exc


def _fetch_text(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise ValueError("La dirección de comprobación de la actualización no es válida.")
    request = Request(url, headers={"User-Agent": user_agent(), "Accept": "text/plain"})
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return response.read().decode("utf-8", errors="replace")
    except (URLError, TimeoutError, OSError) as exc:
        raise ValueError("No se pudo comprobar la integridad de la actualización.") from exc


def expected_checksum(text: str, filename: str) -> str:
    target = Path(filename).name
    for line in str(text or "").splitlines():
        match = re.fullmatch(r"\s*([a-fA-F0-9]{64})\s+\*?(.+?)\s*", line)
        if match and Path(match.group(2)).name == target:
            return match.group(1).lower()
    return ""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _active_jobs():
    from . import jobs as jobs_module
    try:
        with jobs_module.jobs_lock:
            return [job for job in jobs_module.jobs.values() if job.status not in jobs_module.TERMINAL_JOB_STATUSES]
    except Exception:
        return []


def _launch_installer(path: Path) -> None:
    if os.name != "nt":
        raise ValueError("La actualización automática solo está disponible en Windows.")
    import ctypes
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                      ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    result = shell32.ShellExecuteW(
        None, "open", str(path), "/CLOSEAPPLICATIONS /NORESTART", str(path.parent), 1)
    if not result or int(result) <= 32:
        raise ValueError("No se pudo iniciar el instalador de la actualización. Ciérrala y vuelve a intentarlo.")


def _exit_soon() -> None:
    time.sleep(1.8)
    os._exit(0)


def install_update() -> dict:
    if os.name != "nt" or not getattr(sys, "frozen", False):
        raise ValueError("La actualización automática solo está disponible en la app instalada de Windows.")
    with DOWNLOAD_LOCK:
        info = check_for_updates(force=True)
        if not info.get("update_available"):
            raise ValueError("No hay una actualización disponible.")
        if not info.get("can_install") or not info.get("asset_url"):
            raise ValueError("Esta versión no incluye un instalador para Windows. Descárgala desde GitHub.")
        if _active_jobs():
            raise ValueError("Hay descargas activas. Espera a que terminen antes de actualizar.")
        from .core import DATA_DIR
        destination = DATA_DIR / UPDATE_DIR_NAME / Path(info["asset_name"]).name
        _download_file(info["asset_url"], destination, int(info.get("asset_size") or 0))
        if info.get("checksum_url"):
            expected = expected_checksum(_fetch_text(info["checksum_url"]), destination.name)
            if not expected:
                destination.unlink(missing_ok=True)
                raise ValueError("El release no publica la suma SHA-256 del instalador; actualización cancelada.")
            if file_sha256(destination) != expected:
                destination.unlink(missing_ok=True)
                raise ValueError("El archivo descargado no coincide con la suma de comprobación publicada.")
        else:
            destination.unlink(missing_ok=True)
            raise ValueError("El release no publica SHA256SUMS.txt; actualización cancelada.")
        _launch_installer(destination)
        threading.Thread(target=_exit_soon, name="ongaku-updater-exit", daemon=True).start()
        return {"started": True, "version": info["latest_version"], "installer": destination.name}
