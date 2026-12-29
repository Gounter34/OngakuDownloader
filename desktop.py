"""OngakuDownloader desktop launcher: local server plus a native window.

Run with ``python desktop.py`` during development (needs the build
requirements for pywebview). Use ``--browser`` to open the interface in the
default browser instead of the WebView2 window. The packaged executable uses
this same entry point, and ``--yt-dlp`` forwards its arguments to yt-dlp so
downloads run in a separate process even when Python is bundled in the .exe.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "OngakuDownloader"
DEFAULT_PORT = 8766
LAST_SERVER_ERROR: str | None = None

SPLASH_HTML = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><title>OngakuDownloader</title>
<style>
html,body{height:100%;margin:0;background:#0b0d10;color:#f5f7fa;font-family:Inter,"Segoe UI",sans-serif}
body{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:18px}
.mark{width:74px;height:74px;border-radius:22px;background:linear-gradient(145deg,#ff3d58,#ff6b4a);
display:flex;justify-content:center;align-items:flex-end;gap:6px;padding-bottom:19px;box-shadow:0 18px 45px #ff3d5838}
.mark span{width:7px;border-radius:5px;background:#fff;animation:pulse 1.8s ease-in-out infinite}
.mark span:nth-child(1){height:19px}.mark span:nth-child(2){height:36px;animation-delay:-.4s}.mark span:nth-child(3){height:27px;animation-delay:-.8s}
@keyframes pulse{50%{transform:scaleY(.6);opacity:.7}}
h1{font-size:1.5rem;margin:0;letter-spacing:-.03em}
p{color:#94a0ad;margin:0;font-size:.9rem}
</style></head><body>
<div class="mark" aria-hidden="true"><span></span><span></span><span></span></div>
<h1>OngakuDownloader</h1><p>Iniciando la aplicación…</p>
</body></html>"""

ERROR_HTML = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><title>OngakuDownloader</title>
<style>
html,body{height:100%;margin:0;background:#0b0d10;color:#f5f7fa;font-family:Inter,"Segoe UI",sans-serif}
body{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;padding:24px;text-align:center}
h1{font-size:1.3rem;margin:0}p{color:#ffadba;max-width:620px;line-height:1.5;white-space:pre-wrap}
</style></head><body>
<h1>No se pudo iniciar OngakuDownloader</h1>
<p>__MESSAGE__</p>
</body></html>"""


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if is_frozen() and base:
        return Path(base) / APP_NAME
    return Path(__file__).resolve().parent / "data"


def log_error(message: str) -> None:
    """Write to the app log even when the windowed build has no console."""
    text = str(message).rstrip() + "\n"
    try:
        log_dir = data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "app.log").open("a", encoding="utf-8") as stream:
            stream.write(text)
    except OSError:
        pass
    try:
        if not is_frozen() and sys.stderr is not None:
            sys.stderr.write(text)
            sys.stderr.flush()
    except Exception:
        pass


def log_startup(message: str, started: float) -> None:
    log_error(f"[inicio +{time.monotonic() - started:.2f}s] {message}")


def prepare_environment() -> None:
    """Keep a log file when the windowed build has no console."""
    log_dir = data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    if not is_frozen() and sys.stdout is not None and sys.stderr is not None:
        return
    log_path = log_dir / "app.log"
    try:
        if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
            log_path.replace(log_dir / "app.log.1")
    except OSError:
        pass
    try:
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    if is_frozen() or sys.stdout is None:
        sys.stdout = stream
    if is_frozen() or sys.stderr is None:
        sys.stderr = stream
    try:
        print(f"\n=== {APP_NAME} iniciado {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
    except Exception:
        log_error(f"=== {APP_NAME} iniciado {time.strftime('%Y-%m-%d %H:%M:%S')} ===")


def run_yt_dlp(argv: list[str]) -> int:
    """Run yt-dlp's CLI (or the adaptive download mode) inside the app."""
    from ongaku.ytdlp_cli import run_cli

    return run_cli(argv)


def server_ready(port: int, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as response:
            if response.status != 200:
                return False
            data = json.loads(response.read().decode("utf-8"))
            return bool(isinstance(data, dict) and data.get("ok"))
    except Exception:
        return False


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def focus_existing_window(timeout: float = 3.0) -> bool:
    """Bring an already-open OngakuDownloader window to the front."""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hwnd = user32.FindWindowW(None, APP_NAME)
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                return True
            time.sleep(0.15)
    except Exception as exc:
        log_error(f"No se pudo enfocar la ventana existente: {exc}")
    return False


def begin_server_start(port: int, started: float | None = None) -> list[Exception]:
    """Start the local server in a background thread without waiting.

    The PO token provider is no longer started here: it launches lazily the
    first time YouTube is needed, so the window and health endpoint are ready
    almost immediately.
    """
    global LAST_SERVER_ERROR
    from waitress import serve

    from ongaku.core import ffmpeg_available
    from ongaku.jobs import resume_pending_job
    from ongaku.webapp import app as flask_app

    errors: list[Exception] = []
    started = started or time.monotonic()

    def launch() -> None:
        global LAST_SERVER_ERROR
        try:
            log_startup("arrancando servidor local", started)
            if not ffmpeg_available():
                log_error("Aviso: FFmpeg/FFprobe no está disponible en el PATH del proceso.")
            resume_pending_job()
            serve(flask_app, host="127.0.0.1", port=port, threads=8, _quiet=True)
        except Exception as exc:
            errors.append(exc)
            LAST_SERVER_ERROR = f"{type(exc).__name__}: {exc}"
            log_error(f"No se pudo iniciar el servidor en el puerto {port}: {exc}\n{traceback.format_exc()}")

    threading.Thread(target=launch, name="ongaku-server", daemon=True).start()
    return errors


def wait_for_server(port: int, errors: list[Exception], timeout: float = 75.0, started: float | None = None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server_ready(port):
            if started is not None:
                log_startup("servidor local listo", started)
            return True
        if errors:
            return False
        time.sleep(0.1)
    return False


def open_window(
    url: str,
    storage: Path,
    port: int | None = None,
    errors: list[Exception] | None = None,
    started: float | None = None,
) -> bool:
    """Show the app in a native WebView2 window. Returns False if it fails.

    When ``port`` is given the window opens immediately with a splash screen
    while the local server finishes starting in parallel.
    """
    try:
        import webview
    except Exception as exc:
        log_error(f"No se pudo importar webview: {exc}")
        return False
    started = started or time.monotonic()
    try:
        try:
            storage.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        options = dict(width=1280, height=860, min_size=(960, 640), text_select=True)
        if port is not None:
            window = webview.create_window(APP_NAME, html=SPLASH_HTML, **options)
        else:
            window = webview.create_window(APP_NAME, url, **options)

        def loader() -> None:
            if port is None:
                return
            if wait_for_server(port, errors or [], started=started):
                log_startup("cargando la interfaz en la ventana", started)
                try:
                    window.load_url(url)
                except Exception as exc:
                    log_error(f"No se pudo cargar la interfaz: {exc}")
                return
            message = f"No se pudo iniciar el servidor local en el puerto {port}."
            if LAST_SERVER_ERROR:
                message = f"{message}\n\n{LAST_SERVER_ERROR}"
            try:
                window.load_html(ERROR_HTML.replace("__MESSAGE__", _html_escape(message)))
            except Exception as exc:
                log_error(f"No se pudo mostrar el error en la ventana: {exc}")

        if port is not None:
            threading.Thread(target=loader, name="ongaku-loader", daemon=True).start()

        watcher = None
        try:
            from ongaku.jobs import taskbar_states
            from ongaku.taskbar import TaskbarWatcher

            watcher = TaskbarWatcher(window, taskbar_states)
            # Read the native handle on the GUI thread once the window is shown;
            # COM taskbar calls then stay on the watcher thread.
            try:
                window.events.shown += watcher.capture_handle
            except Exception:
                pass
            watcher.start()
        except Exception as exc:
            log_error(f"No se pudo iniciar el progreso en la barra de tareas: {exc}")
        try:
            webview.start(private_mode=False, storage_path=str(storage))
        finally:
            if watcher is not None:
                try:
                    watcher.stop()
                except Exception as exc:
                    log_error(f"No se pudo limpiar el progreso en la barra de tareas: {exc}")
        return True
    except Exception as exc:  # WebView2 runtime missing or window creation failed
        log_error(f"No se pudo abrir la ventana: {exc}")
        return False


def _html_escape(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def run_self_test() -> int:
    """Start the server on a free port, report health as JSON and stop."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    started = time.monotonic()
    errors = begin_server_start(port, started)
    result: dict = {"server": wait_for_server(port, errors, started=started)}
    if result["server"]:
        try:
            from ongaku.core import ensure_pot_provider
            result["provider_started"] = ensure_pot_provider()
        except Exception as exc:
            result["provider_error"] = str(exc)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as response:
                health = json.loads(response.read().decode("utf-8"))
            if isinstance(health, dict):
                result.update(health)
        except Exception as exc:
            result["health_error"] = str(exc)
    try:
        from app import stop_pot_provider
        stop_pot_provider()
    except Exception as exc:
        result["stop_error"] = str(exc)
    result["ok"] = bool(result.get("ok") and result.get("ffmpeg") and result.get("pot_provider"))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


def notify(message: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x40)
            return
        except Exception:
            pass
    log_error(message)


def keep_alive_until_interrupt() -> int:
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


def main(argv: list[str] | None = None) -> int:
    global LAST_SERVER_ERROR
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "--yt-dlp":
        return run_yt_dlp(arguments[1:])

    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--browser", action="store_true", help="Abrir en el navegador en vez de la ventana propia")
    parser.add_argument("--self-test", action="store_true", help="Iniciar el servidor, comprobar el estado y salir")
    parser.add_argument("--lyrics-test", metavar="VIDEO_ID", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(arguments)
    if args.self_test:
        return run_self_test()
    if args.lyrics_test:
        from ongaku.lyrics import fetch_youtube_music_lyrics, last_lyrics_error
        text = fetch_youtube_music_lyrics(args.lyrics_test)
        print(json.dumps({"lyrics_len": len(text), "error": last_lyrics_error(), "sample": text[:100]}, ensure_ascii=False))
        return 0 if text else 1
    prepare_environment()
    started = time.monotonic()
    port = args.port

    already_running = server_ready(port)
    if already_running and focus_existing_window():
        return 0
    errors: list[Exception] | None = None
    if not already_running:
        if port_in_use(port):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not server_ready(port):
                time.sleep(0.2)
            already_running = server_ready(port)
        if not already_running:
            errors = begin_server_start(port, started)

    url = f"http://127.0.0.1:{port}"
    temporary_storage = None
    storage = data_dir() / "webview"
    if already_running:
        temporary_storage = Path(tempfile.mkdtemp(prefix="ongaku-webview-"))
        storage = temporary_storage
    opened = False
    if not args.browser:
        opened = open_window(url, storage, port=port if errors is not None else None, errors=errors or [], started=started)
        if not opened and errors is not None:
            # WebView2 is missing or failed: retry with a clean temporary profile.
            temporary_storage = Path(tempfile.mkdtemp(prefix="ongaku-webview-"))
            opened = open_window(url, temporary_storage, port=port, errors=errors, started=started)
    try:
        if opened:
            log_startup("ventana cerrada; saliendo", started)
            return 0
        if errors is not None and not wait_for_server(port, errors, started=started):
            message = f"No se pudo iniciar {APP_NAME} en el puerto {port}."
            if LAST_SERVER_ERROR:
                message = f"{message}\n\n{LAST_SERVER_ERROR}"
            log_error(message)
            notify(message)
            return 1
        if not args.browser:
            notify(
                "No se pudo abrir la ventana propia. OngakuDownloader se abrirá en el navegador. "
                'Para cerrarlo, finaliza "OngakuDownloader" desde el Administrador de tareas.'
            )
        webbrowser.open(url)
        return keep_alive_until_interrupt()
    finally:
        if temporary_storage is not None:
            shutil.rmtree(temporary_storage, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
