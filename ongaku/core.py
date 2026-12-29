"""Shared paths, portable tools, name helpers and PO token provider control."""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import webbrowser
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

APP_NAME = "OngakuDownloader"

FROZEN = bool(getattr(sys, "frozen", False))

APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent

TOOLS_DIR = APP_DIR / "tools" if FROZEN else APP_DIR / ".tools"


DEFAULT_DOWNLOAD_DIR = (Path.home() / "Music" / "OngakuDownloader") if FROZEN else APP_DIR / "downloads"


RUNTIME_DIR = Path(os.environ.get("MUSIC_LIBRARY_RUNTIME", tempfile.gettempdir())) / "MiBibliotecaMusical"


POT_PROVIDER_ENTRY = (
    TOOLS_DIR / "provider" / "build" / "main.js"
    if FROZEN
    else RUNTIME_DIR / "bgutil-ytdlp-pot-provider-2.0.2" / "server" / "build" / "main.js"
)


NODE_VERSION = "24.22.0"
NODE_ARCHIVE_NAME = f"node-v{NODE_VERSION}-win-x64.zip"
NODE_DOWNLOAD_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ARCHIVE_NAME}"
NODE_DOWNLOAD_SHA256 = "f9683a19877e12a9b167305c8db71040d812876359de21f0d2e97c3f321f80c3"
NODE_EXECUTABLE = str(TOOLS_DIR / "node" / "node.exe") if FROZEN else "node"

POT_PROVIDER_URL = "http://127.0.0.1:4416"
PROVIDER_ERROR = ""

DEFAULT_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

if FROZEN:
    bundled_ffmpeg = str(TOOLS_DIR / "ffmpeg")
    if Path(bundled_ffmpeg).is_dir() and bundled_ffmpeg not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = bundled_ffmpeg + os.pathsep + os.environ.get("PATH", "")

ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


VIDEO_ID_IN_FILENAME = re.compile(r" \[[A-Za-z0-9_-]{11}\](?=\.)")


LEGACY_ORDER_IN_FILENAME = re.compile(r"^\d{4}\s+-\s+")


WORK_FILE_PREFIX = re.compile(r"^\.__musicdl_\d{4}_[A-Za-z0-9_-]+__\s*")


pot_provider_process: subprocess.Popen | None = None



pot_provider_lock = threading.Lock()



def pot_provider_ready(timeout: float = 1.0) -> bool:
    try:
        with urlopen(f"{POT_PROVIDER_URL}/ping", timeout=timeout) as response:
            return response.status == 200 and json.load(response).get("version") == "2.0.2"
    except Exception:
        return False


def _node_version(node_path: str) -> tuple[int, int, int] | None:
    try:
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        result = subprocess.run(
            [node_path, "--version"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=5, check=False, creationflags=creation_flags,
        )
        if result.returncode != 0:
            return None
        match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+).*", (result.stdout or "").strip())
        return tuple(int(part) for part in match.groups()) if match else None
    except Exception:
        return None


def system_node() -> str | None:
    """Node.js 22+ already installed on the system (PATH), if any."""
    candidate = shutil.which("node")
    if not candidate:
        return None
    version = _node_version(candidate)
    if version is None or version < (22, 0, 0):
        return None
    return candidate


def node_candidates() -> list[str]:
    """Node.js candidates in order: bundled, downloaded once, system Node 22+."""
    if not FROZEN:
        node = shutil.which("node")
        return [node] if node else []
    candidates: list[str] = []
    for candidate in (TOOLS_DIR / "node" / "node.exe", DATA_DIR / "tools" / "node" / "node.exe"):
        if candidate.is_file():
            candidates.append(str(candidate))
    system = system_node()
    if system and system not in candidates:
        candidates.append(system)
    return candidates


def node_executable() -> str | None:
    """First usable Node.js: bundled, downloaded copy or system installation."""
    candidates = node_candidates()
    return candidates[0] if candidates else None


def download_node_runtime(timeout: float = 120.0) -> str:
    """Download node.exe once from nodejs.org, verifying the pinned SHA-256."""
    target = DATA_DIR / "tools" / "node" / "node.exe"
    if target.is_file():
        return str(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    archive = target.parent / NODE_ARCHIVE_NAME
    partial_archive = archive.with_name(archive.name + ".part")
    partial_exe = target.with_name(target.name + ".part")
    try:
        request = Request(NODE_DOWNLOAD_URL, headers={"User-Agent": APP_NAME})
        digest = hashlib.sha256()
        with urlopen(request, timeout=timeout) as response, partial_archive.open("wb") as stream:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                digest.update(chunk)
                stream.write(chunk)
        if digest.hexdigest().lower() != NODE_DOWNLOAD_SHA256:
            raise ValueError("El archivo de Node.js descargado no coincide con la suma SHA-256 esperada.")
        with zipfile.ZipFile(partial_archive) as bundle:
            member = next((name for name in bundle.namelist() if name.replace("\\", "/").endswith("/node.exe")), None)
            if not member:
                raise ValueError("El archivo de Node.js no contiene node.exe.")
            with bundle.open(member) as source, partial_exe.open("wb") as output:
                shutil.copyfileobj(source, output, length=1024 * 256)
        partial_exe.replace(target)
        return str(target)
    finally:
        for leftover in (partial_archive, partial_exe):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass


def start_pot_provider() -> bool:
    global pot_provider_process, PROVIDER_ERROR
    if pot_provider_ready():
        return True
    PROVIDER_ERROR = ""
    if not POT_PROVIDER_ENTRY.is_file():
        PROVIDER_ERROR = "Falta el proveedor de tokens de YouTube en la instalación."
        return False
    candidates = node_candidates()
    downloaded_target = DATA_DIR / "tools" / "node" / "node.exe"
    download_attempted = False
    attempted: list[str] = []
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    while True:
        if not candidates:
            # Reuse system Node when present; only download as a last resort.
            if FROZEN and not download_attempted and not downloaded_target.is_file():
                download_attempted = True
                try:
                    candidates.append(download_node_runtime())
                except Exception as exc:
                    PROVIDER_ERROR = f"No se pudo descargar Node.js (necesario para YouTube): {exc}"
                    try:
                        print(f"[node] {PROVIDER_ERROR}", file=sys.stderr)
                    except Exception:
                        pass
                    return False
            else:
                break
        node = candidates.pop(0)
        if node in attempted:
            continue
        attempted.append(node)
        if FROZEN:
            try:
                print(f"[node] usando {node}", file=sys.stderr)
            except Exception:
                pass
        try:
            pot_provider_process = subprocess.Popen(
                [node, str(POT_PROVIDER_ENTRY), "--host", "127.0.0.1"],
                cwd=str(POT_PROVIDER_ENTRY.parent.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
        except OSError as exc:
            PROVIDER_ERROR = f"No se pudo ejecutar Node.js ({node}): {exc}"
            pot_provider_process = None
            continue
        # First start can be slow while Windows scans node_modules.
        deadline = time.time() + 45
        started = False
        while time.time() < deadline:
            if pot_provider_ready():
                started = True
                break
            if pot_provider_process.poll() is not None:
                break
            time.sleep(0.25)
        if started:
            PROVIDER_ERROR = ""
            return True
        stop_pot_provider()
    if not attempted:
        PROVIDER_ERROR = "No se encontró Node.js 22+ en el PATH."
    elif not PROVIDER_ERROR:
        names = " / ".join(dict.fromkeys(Path(item).name for item in attempted))
        PROVIDER_ERROR = f"El proveedor de tokens no respondió usando {names}."
    return False


def stop_pot_provider() -> None:
    global pot_provider_process
    if pot_provider_process and pot_provider_process.poll() is None:
        pot_provider_process.terminate()
        try:
            pot_provider_process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pot_provider_process.kill()
    pot_provider_process = None



def ensure_pot_provider() -> bool:
    """Start the PO token provider the first time YouTube is needed."""
    if pot_provider_ready():
        return True
    with pot_provider_lock:
        if pot_provider_ready():
            return True
        return start_pot_provider()


atexit.register(stop_pot_provider)



def safe_folder_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "Playlist")
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return (value[:120] or "Playlist")


def clean_download_filename(name: str) -> str:
    """Remove identifiers used by older and current downloader versions.

    Only files carrying a YouTube video ID (or the temporary work prefix) are
    rewritten, so unrelated files such as "2024 - Cancion.opus" are left alone.
    """
    if VIDEO_ID_IN_FILENAME.search(name):
        name = VIDEO_ID_IN_FILENAME.sub("", name)
        name = LEGACY_ORDER_IN_FILENAME.sub("", name)
    return WORK_FILE_PREFIX.sub("", name)


def has_legacy_video_marker(name: str) -> bool:
    """True for old-format files like "0048 - Title [videoid].opus"."""
    return bool(re.match(r"^\d{4}\s+-\s+.* \[[^\]]+\]\.", name))


def available_destination(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 2
    while True:
        candidate = path.with_name(f"{path.stem} ({counter}){path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def remove_video_ids_from_filenames(folder: Path) -> int:
    renamed = 0
    if not folder.is_dir():
        return renamed
    for source in folder.iterdir():
        if not source.is_file():
            continue
        clean_name = clean_download_filename(source.name)
        if clean_name == source.name:
            continue
        destination = available_destination(source.with_name(clean_name))
        try:
            source.rename(destination)
            renamed += 1
        except OSError:
            pass
    return renamed


def clean_error_text(value: str) -> str:
    cleaned = ANSI_ESCAPE.sub("", value).replace("\r", "").strip()
    return re.sub(r"^(?:ERROR:\s*)+", "ERROR: ", cleaned, flags=re.I)


def append_app_log(message: str) -> None:
    """Append a line to the diagnostics log shown in the app."""
    try:
        log_dir = DATA_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with (log_dir / "app.log").open("a", encoding="utf-8") as stream:
            stream.write(f"[{stamp}] {str(message).rstrip()}\n")
    except OSError:
        pass


def is_youtube_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
        return (
            parsed.scheme == "https"
            and parsed.hostname in {"youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
            and parsed.port in {None, 443}
            and parsed.username is None and parsed.password is None
        )
    except (ValueError, TypeError, AttributeError):
        return False


def is_network_path(value: str) -> bool:
    return value.replace("/", "\\").startswith("\\\\")


def normalize_youtube_url(value: str) -> str:
    """Use YouTube's canonical playlist URL and discard tracking parameters."""
    parsed = urlparse(value.strip())
    host = parsed.netloc.lower().split(":", 1)[0]
    if host not in {"youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com"}:
        return value.strip()
    query = parse_qs(parsed.query)
    playlist_id = (query.get("list") or [""])[0]
    if not playlist_id:
        return value.strip()
    return urlunparse(("https", "www.youtube.com", "/playlist", "", urlencode({"list": playlist_id}), ""))


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def related_files(job: DownloadJob, song: dict) -> list[Path]:
    prefix = work_file_prefix(song)
    legacy_prefix = f"{max(1, int(song.get('index') or 1)):04d} - "
    try:
        return [
            path for path in job.download_path.iterdir()
            if path.is_file() and (
                path.name.startswith(prefix)
                or (path.name.startswith(legacy_prefix) and has_legacy_video_marker(path.name))
            )
        ]
    except OSError:
        return []


def work_file_prefix(song: dict) -> str:
    index = max(1, int(song.get("index") or 1))
    identity = re.sub(r"[^A-Za-z0-9_-]", "", str(song.get("id") or "track"))[:24] or "track"
    return f".__musicdl_{index:04d}_{identity}__ "


def output_template(job: DownloadJob, song: dict) -> str:
    return str(job.download_path / f"{work_file_prefix(song)}%(title).160B.%(ext)s")


def finalize_audio_filenames(job: DownloadJob, audio_files: list[Path]) -> None:
    for source in audio_files:
        if not source.exists():
            continue
        destination = source.with_name(clean_download_filename(source.name))
        with job.lock:
            destination = available_destination(destination)
            try:
                source.rename(destination)
            except OSError as exc:
                job.warnings.append({
                    "song": {"title": source.stem},
                    "warning": f"Se descargó el audio, pero no se pudo limpiar su nombre: {exc}",
                })


def terminate_process_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except Exception:
        process.kill()


def yt_dlp_base_command() -> list[str]:
    """Command prefix that runs the yt-dlp CLI, including in the frozen app."""
    if FROZEN:
        return [sys.executable, "--yt-dlp"]
    return [sys.executable, "-m", "ongaku.ytdlp_cli"]


def open_local_app() -> None:
    url = "http://127.0.0.1:8766"
    if os.name == "nt":
        chrome_candidates = [
            Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ]
        chrome = next((path for path in chrome_candidates if str(path) and path.is_file()), None)
        if chrome:
            # Chrome reuses the currently active window and opens a new tab.
            # If Chrome is closed, it will start a window normally.
            subprocess.Popen([str(chrome), url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        edge_candidates = [
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
        ]
        edge = next((path for path in edge_candidates if str(path) and path.is_file()), None)
        if edge:
            subprocess.Popen([str(edge), url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    webbrowser.open(url)



DATA_DIR = (Path(os.environ['LOCALAPPDATA']) / APP_NAME if FROZEN and os.environ.get('LOCALAPPDATA') else APP_DIR / 'data')



try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

