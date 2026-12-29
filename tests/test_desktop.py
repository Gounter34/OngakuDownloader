import contextlib
import io
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as music_app
import desktop
import yt_dlp


ROOT = Path(__file__).resolve().parents[1]


class DesktopPackagingTests(unittest.TestCase):
    def test_packaging_files_exist(self):
        for relative in ("VERSION", "desktop.py", "requirements-build.txt", "construir-instalador.ps1",
                         "packaging/OngakuDownloader.spec", "packaging/OngakuDownloader.iss",
                         "packaging/app.ico", "tools/prepare_tools.ps1", "tools/version_info.py"):
            with self.subTest(relative=relative):
                self.assertTrue((ROOT / relative).is_file(), relative)

    def test_version_file_is_semver(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        parts = version.split(".")
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(part.isdigit() for part in parts))

    def test_frozen_app_uses_bundled_yt_dlp_entrypoint(self):
        with patch.object(music_app.core, "FROZEN", True):
            self.assertEqual(music_app.yt_dlp_base_command(), [sys.executable, "--yt-dlp"])
        with patch.object(music_app.core, "FROZEN", False):
            self.assertEqual(music_app.yt_dlp_base_command(), [sys.executable, "-m", "ongaku.ytdlp_cli"])

    def test_build_command_uses_frozen_prefix(self):
        song = {"id": "abc", "index": 1, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        with tempfile.TemporaryDirectory() as temp_dir:
            job = music_app.DownloadJob("job", [song], Path(temp_dir), {"format": "opus"})
            with patch.object(music_app.core, "FROZEN", True):
                command = music_app.build_command(job, song)
        self.assertEqual(command[:2], [sys.executable, "--yt-dlp"])

    def test_desktop_yt_dlp_passthrough_reports_version(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = desktop.run_yt_dlp(["--version"])
        self.assertEqual(code, 0)
        self.assertIn(yt_dlp.version.__version__, output.getvalue())

    def test_server_ready_is_false_on_unused_port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.assertFalse(desktop.server_ready(port, timeout=0.3))

    def test_frozen_data_dir_uses_localappdata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"LOCALAPPDATA": temp_dir}), patch.object(desktop, "is_frozen", return_value=True):
                self.assertEqual(desktop.data_dir(), Path(temp_dir) / "OngakuDownloader")

    def test_frozen_node_prefers_bundled_then_downloaded_copy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data = root / "data"
            tools = root / "tools"
            with patch.object(music_app.core, "FROZEN", True), \
                    patch.object(music_app.core, "TOOLS_DIR", tools), \
                    patch.object(music_app.core, "DATA_DIR", data), \
                    patch.object(music_app.core, "system_node", return_value=None):
                self.assertIsNone(music_app.core.node_executable())
                downloaded = data / "tools" / "node" / "node.exe"
                downloaded.parent.mkdir(parents=True)
                downloaded.write_bytes(b"node")
                self.assertEqual(music_app.core.node_executable(), str(downloaded))
                bundled = tools / "node" / "node.exe"
                bundled.parent.mkdir(parents=True)
                bundled.write_bytes(b"node")
                self.assertEqual(music_app.core.node_executable(), str(bundled))

    def test_frozen_app_reuses_system_node_when_no_bundled_copy_exists(self):
        system = r"C:\Program Files\nodejs\node.exe"
        with patch.object(music_app.core, "FROZEN", True), \
                patch.object(music_app.core, "TOOLS_DIR", Path("Z:/no-existe-tools")), \
                patch.object(music_app.core, "DATA_DIR", Path("Z:/no-existe-data")), \
                patch.object(music_app.core, "system_node", return_value=system):
            self.assertEqual(music_app.core.node_executable(), system)
            self.assertEqual(music_app.core.node_candidates(), [system])

    def test_system_node_requires_version_22_or_newer(self):
        fake = r"C:\fake\node.exe"
        with patch.object(music_app.core.shutil, "which", return_value=fake), \
                patch.object(music_app.core, "_node_version", return_value=(20, 11, 0)):
            self.assertIsNone(music_app.core.system_node())
        with patch.object(music_app.core.shutil, "which", return_value=fake), \
                patch.object(music_app.core, "_node_version", return_value=(24, 11, 1)):
            self.assertEqual(music_app.core.system_node(), fake)
        with patch.object(music_app.core.shutil, "which", return_value=None):
            self.assertIsNone(music_app.core.system_node())

    def test_download_node_runtime_verifies_sha_and_extracts_node_exe(self):
        import hashlib
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("node-v24.22.0-win-x64/node.exe", b"fake-node-binary")
        payload = buffer.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as temp_dir:
            data = Path(temp_dir)
            with patch.object(music_app.core, "DATA_DIR", data), \
                    patch.object(music_app.core, "NODE_DOWNLOAD_SHA256", digest), \
                    patch.object(music_app.core, "urlopen", return_value=io.BytesIO(payload)):
                path = music_app.core.download_node_runtime()
                self.assertEqual(Path(path).read_bytes(), b"fake-node-binary")
                self.assertFalse((data / "tools" / "node" / music_app.core.NODE_ARCHIVE_NAME).exists())
            bad = data / "bad"
            with patch.object(music_app.core, "DATA_DIR", bad), \
                    patch.object(music_app.core, "NODE_DOWNLOAD_SHA256", "0" * 64), \
                    patch.object(music_app.core, "urlopen", return_value=io.BytesIO(payload)), \
                    self.assertRaises(ValueError):
                music_app.core.download_node_runtime()
            self.assertFalse((bad / "tools" / "node" / "node.exe").exists())

    def test_spec_bundles_ytmusicapi_locales_for_packaged_lyrics(self):
        content = (ROOT / "packaging" / "OngakuDownloader.spec").read_text(encoding="utf-8")
        self.assertIn('collect_data_files("ytmusicapi")', content)

    def test_iss_declares_expected_outputs(self):
        content = (ROOT / "packaging" / "OngakuDownloader.iss").read_text(encoding="utf-8")
        self.assertIn("OngakuDownloader-Setup-{#MyAppVersion}", content)
        self.assertIn("dist\\OngakuDownloader\\*", content)
        self.assertIn("PrivilegesRequired=lowest", content)


if __name__ == "__main__":
    unittest.main()
