import unittest
from unittest.mock import patch

import app as music_app
from ongaku import updater


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        updater.CACHE.update({"at": 0.0, "value": None})

    def test_parse_version_orders_semver(self):
        self.assertGreater(updater.parse_version("1.10.0"), updater.parse_version("1.9.9"))
        self.assertGreater(updater.parse_version("1.2.0"), updater.parse_version("1.2.0-beta.1"))
        self.assertIsNone(updater.parse_version("no-es-version"))

    def test_expected_checksum_matches_exact_filename(self):
        digest = "a" * 64
        text = f"{digest}  OngakuDownloader-Setup-1.2.0.exe\n{'b' * 64}  OngakuDownloader-Portable-1.2.0.zip\n"
        self.assertEqual(updater.expected_checksum(text, "OngakuDownloader-Setup-1.2.0.exe"), digest)
        self.assertEqual(updater.expected_checksum(text, "no-existe.exe"), "")

    def test_check_release_detects_available_windows_installer(self):
        release = {
            "tag_name": "v9.9.9", "name": "v9.9.9",
            "html_url": "https://github.com/Gounter34/OngakuDownloader/releases/tag/v9.9.9",
            "assets": [
                {"name": "OngakuDownloader-Setup-9.9.9.exe", "size": 123,
                 "browser_download_url": "https://github.com/Gounter34/OngakuDownloader/releases/download/v9.9.9/OngakuDownloader-Setup-9.9.9.exe"},
                {"name": "SHA256SUMS.txt", "size": 80,
                 "browser_download_url": "https://github.com/Gounter34/OngakuDownloader/releases/download/v9.9.9/SHA256SUMS.txt"},
            ],
        }
        with patch.object(updater, "current_version", return_value="1.0.0"):
            info = updater._check_release(release)
        self.assertTrue(info["available"])
        self.assertEqual(info["latest_version"], "9.9.9")
        self.assertEqual(info["asset_name"], "OngakuDownloader-Setup-9.9.9.exe")
        self.assertTrue(info["installer_published"])
        self.assertTrue(info["checksum_url"].endswith("SHA256SUMS.txt"))
        self.assertFalse(info["can_install"])  # la suite no corre como app congelada

    def test_check_release_ignores_older_version(self):
        from ongaku import updater as module
        with patch.object(module, "current_version", return_value="2.0.0"):
            info = module._check_release({"tag_name": "v1.5.0", "assets": []})
        self.assertFalse(info["available"])

    def test_check_for_updates_uses_cache(self):
        release = {"tag_name": "v0.0.1", "assets": []}
        with patch.object(updater, "_fetch_release", return_value=release) as fetch, \
                patch.object(updater, "current_version", return_value="1.0.0"):
            first = updater.check_for_updates(force=True)
            second = updater.check_for_updates()
        self.assertEqual(fetch.call_count, 1)
        self.assertFalse(first["update_available"])
        self.assertFalse(second["update_available"])

    def test_install_update_rejected_outside_frozen_app(self):
        with self.assertRaises(ValueError):
            updater.install_update()

    def test_update_check_endpoint_reports_errors_as_json(self):
        client = music_app.app.test_client()
        with patch.object(updater, "check_for_updates", side_effect=ValueError("sin conexión")):
            response = client.get("/api/update/check")
        self.assertEqual(response.status_code, 502)
        self.assertIn("sin conexión", response.get_json()["error"])

    def test_update_install_endpoint_reports_errors_as_json(self):
        client = music_app.app.test_client()
        with patch.object(updater, "install_update", side_effect=ValueError("solo app instalada")):
            response = client.post("/api/update/install", json={})
        self.assertEqual(response.status_code, 400)
        self.assertIn("solo app instalada", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
