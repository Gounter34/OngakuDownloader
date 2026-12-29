import io
import json
import tempfile
import time
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch

import app as music_app
from ongaku import jobs as jobs_module
from ongaku import lyrics as lyrics_module
from ongaku import webapp as webapp_module
from mutagen import File as MutagenFile
from mutagen.id3 import ID3


class MusicDownloaderTests(unittest.TestCase):
    def setUp(self):
        webapp_module.TRACK_DETAILS_CACHE.clear()

    def test_safe_folder_name_removes_windows_reserved_characters(self):
        self.assertEqual(music_app.safe_folder_name('Rock: 80/90? *hits*'), "Rock 80 90 hits")

    def test_vtt_to_text_removes_timestamps_and_repeated_lines(self):
        raw = """WEBVTT

00:00:01.000 --> 00:00:03.000
<c>Hola mundo</c>

00:00:03.000 --> 00:00:05.000
Hola mundo

00:00:05.000 --> 00:00:07.000
Otra línea
"""
        self.assertEqual(music_app.vtt_to_text(raw), "Hola mundo\nOtra línea")

    def test_quality_levels_are_rendered_from_single_source(self):
        import re
        from ongaku import quality

        html = music_app.app.test_client().get("/").get_data(as_text=True)
        select = re.search(r'<select id="qualitySelect".*?</select>', html, re.S)
        self.assertIsNotNone(select)
        values = re.findall(r'value="([^"]+)"', select.group(0))
        self.assertEqual(values, list(quality.QUALITY_LEVELS))
        self.assertEqual(quality.DEFAULT_QUALITY, "max")

    def test_health_and_validation_endpoints(self):
        client = music_app.app.test_client()
        self.assertEqual(client.get("/api/health").status_code, 200)
        self.assertEqual(client.post("/api/playlist", json={"url": "not-a-url"}).status_code, 400)
        self.assertEqual(client.post("/api/downloads", json={"songs": []}).status_code, 400)

    def test_music_playlist_url_is_normalized(self):
        source = "https://music.youtube.com/playlist?list=PL123&si=tracking"
        self.assertEqual(music_app.normalize_youtube_url(source), "https://www.youtube.com/playlist?list=PL123")

    def test_ansi_codes_are_removed_from_errors(self):
        self.assertEqual(music_app.clean_error_text("\x1b[31mERROR:\x1b[0m cookies"), "ERROR: cookies")
        self.assertEqual(music_app.clean_error_text("ERROR: ERROR: DPAPI"), "ERROR: DPAPI")

    def test_build_command_uses_requested_quality_without_fixed_bitrate(self):
        song = {"id": "abc", "index": 7, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        with tempfile.TemporaryDirectory() as temp_dir:
            job = music_app.DownloadJob(
                "job", [song], Path(temp_dir),
                {"format": "mp3", "cover": True, "cover_size": 500, "lyrics": True, "concurrency": 4, "timeout_minutes": 15},
            )
            joined = " ".join(music_app.build_command(job, song))
        self.assertIn("--audio-quality 160", joined)
        self.assertNotIn("320", joined)
        self.assertIn("--convert-thumbnails jpg", joined)
        self.assertIn("scale=500:500", joined)
        self.assertIn("--concurrent-fragments 1", joined)
        self.assertIn("--sleep-requests 0.1", joined)
        self.assertNotIn("--sleep-interval", joined)
        self.assertNotIn("--max-sleep-interval", joined)
        self.assertIn("--remote-components ejs:github", joined)
        self.assertIn("youtube:player_client=default,mweb", joined)
        self.assertNotIn("%(id)s", joined)
        self.assertNotIn("0007 -", joined)
        self.assertIn(".__musicdl_0007_abc__", joined)
        self.assertNotIn("--write-subs", joined)
        self.assertNotIn("--write-thumbnail", joined)

    def test_fast_aac_postprocessor_flag_only_applies_to_m4a_when_enabled(self):
        song = {"id": "abc", "index": 1, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            fast_m4a = music_app.DownloadJob("job", [song], root, {"format": "m4a", "fast_aac": True, "lyrics": False})
            normal_m4a = music_app.DownloadJob("job", [song], root, {"format": "m4a", "lyrics": False})
            fast_mp3 = music_app.DownloadJob("job", [song], root, {"format": "mp3", "fast_aac": True, "lyrics": False})
            fast_cmd = music_app.build_command(fast_m4a, song)
            normal_cmd = music_app.build_command(normal_m4a, song)
            mp3_cmd = music_app.build_command(fast_mp3, song)
        self.assertIn("ExtractAudio:-aac_coder fast", " ".join(fast_cmd))
        self.assertNotIn("ExtractAudio:-aac_coder fast", " ".join(normal_cmd))
        self.assertNotIn("ExtractAudio:-aac_coder fast", " ".join(mp3_cmd))

    def test_quality_tiers_select_lower_source_and_cap_output_bitrate(self):
        song = {"id": "abc", "index": 1, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        expected_tiers = {
            "max": ("160", None),
            "medium_high": ("128", "abr<=140"),
            "medium": ("96", "abr<=100"),
            "medium_low": ("64", "abr<=80"),
            "low": ("48", "abr<=64"),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for quality, (expected_bitrate, selector_marker) in expected_tiers.items():
                with self.subTest(quality=quality):
                    job = music_app.DownloadJob("job", [song], root, {"format": "mp3", "quality": quality, "lyrics": False})
                    command = music_app.build_command(job, song)
                    self.assertEqual(command[command.index("--audio-quality") + 1], expected_bitrate)
                    selector = command[command.index("--format") + 1]
                    if selector_marker:
                        self.assertIn(selector_marker, selector)
        self.assertIn("abr<=140", music_app.format_selector("opus", "medium_high"))
        self.assertIn("abr<=100", music_app.format_selector("opus", "medium"))
        self.assertIn("abr<=80", music_app.format_selector("opus", "medium_low"))
        self.assertIn("abr<=64", music_app.format_selector("opus", "low"))
        self.assertIn("abr<=112", music_app.format_selector("m4a", "medium_high"))
        self.assertIn("abr<=80", music_app.format_selector("m4a", "medium"))
        self.assertIn("abr<=64", music_app.format_selector("m4a", "medium_low"))
        self.assertEqual(music_app.format_selector("opus", "max"), "bestaudio[acodec^=opus]/bestaudio/best")
        self.assertEqual(music_app.normalize_quality("raro"), "max")

    def test_lyrics_are_a_separate_best_effort_request(self):
        song = {"id": "abc", "index": 7, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        with tempfile.TemporaryDirectory() as temp_dir:
            job = music_app.DownloadJob("job", [song], Path(temp_dir), {"lyrics": True})
            joined = " ".join(music_app.build_lyrics_command(job, song))
        self.assertIn("--skip-download", joined)
        self.assertIn("--write-subs", joined)
        self.assertIn("--write-auto-subs", joined)

    def test_token_errors_get_visionos_and_android_fallbacks(self):
        profiles = music_app.retry_profiles_for_error(
            "mweb client https formats require a GVS PO Token which was not provided; HTTP Error 403"
        )
        self.assertEqual(profiles, ["visionos", "web_embedded,android_vr"])

    def test_rate_limit_gets_alternate_client(self):
        self.assertEqual(
            music_app.retry_profiles_for_error("HTTP Error 429: Too Many Requests"),
            ["visionos"],
        )

    def test_unavailable_video_gets_alternate_client_probe(self):
        self.assertEqual(
            music_app.retry_profiles_for_error("ERROR: Video unavailable"),
            ["web_embedded,android_vr"],
        )

    def test_build_command_accepts_a_retry_client_profile(self):
        song = {"id": "abc", "index": 1, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        with tempfile.TemporaryDirectory() as temp_dir:
            job = music_app.DownloadJob("job", [song], Path(temp_dir), {"format": "opus"})
            joined = " ".join(music_app.build_command(job, song, "visionos"))
        self.assertIn("youtube:player_client=visionos", joined)

    def test_failed_download_cleanup_removes_auxiliary_files(self):
        song = {"id": "abc", "index": 2, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            thumbnail = root / "0002 - Demo [abc].jpg"
            subtitles = root / "0002 - Demo [abc].es.vtt"
            thumbnail.write_bytes(b"temporary")
            subtitles.write_text("WEBVTT", encoding="utf-8")
            job = music_app.DownloadJob("job", [song], root, {"lyrics": True})
            music_app.embed_lyrics_and_cleanup(job, song, success=False)
            self.assertFalse(thumbnail.exists())
            self.assertFalse(subtitles.exists())

    def test_existing_video_ids_are_removed_from_filenames(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            old_file = root / "0048 - Ojos Marrones [6Pkw_7uW2ng].opus"
            old_file.write_bytes(b"audio")
            renamed = music_app.remove_video_ids_from_filenames(root)
            self.assertEqual(renamed, 1)
            self.assertFalse(old_file.exists())
            self.assertTrue((root / "Ojos Marrones.opus").exists())

    def test_final_names_have_no_order_and_keep_duplicate_titles(self):
        song = {"id": "abcdefghijk", "index": 12, "title": "Demo"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / ".__musicdl_0012_abcdefghijk__ Demo.opus"
            first.write_bytes(b"audio")
            (root / "Demo.opus").write_bytes(b"existing")
            job = music_app.DownloadJob("job", [song], root, {"lyrics": False})
            music_app.embed_lyrics_and_cleanup(job, song, success=True)
            self.assertFalse(first.exists())
            self.assertTrue((root / "Demo.opus").exists())
            self.assertTrue((root / "Demo (2).opus").exists())

    @unittest.skipUnless(music_app.ffmpeg_available(), "FFmpeg is required")
    def test_lyrics_are_embedded_in_mp3_m4a_and_opus(self):
        formats = {
            "mp3": ["-c:a", "libmp3lame"],
            "m4a": ["-c:a", "aac"],
            "opus": ["-c:a", "libopus"],
        }
        for extension, codec_args in formats.items():
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                audio_path = root / f".__musicdl_0001_abcdefghijk__ Demo.{extension}"
                subprocess.run([
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.1",
                    *codec_args, str(audio_path),
                ], check=True)
                (root / ".__musicdl_0001_abcdefghijk__ Demo.es.vtt").write_text(
                    "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nLetra de prueba\n",
                    encoding="utf-8",
                )
                song = {"id": "abcdefghijk", "index": 1, "title": "Demo"}
                job = music_app.DownloadJob("job", [song], root, {"lyrics": True})
                music_app.embed_lyrics_and_cleanup(job, song, success=True)
                audio_path = root / f"Demo.{extension}"
                if extension == "mp3":
                    self.assertTrue(ID3(audio_path).getall("USLT"))
                elif extension == "m4a":
                    self.assertIn("©lyr", MutagenFile(audio_path).tags)
                else:
                    self.assertIn("LYRICS", MutagenFile(audio_path).tags)

    def test_preflight_uses_ejs_without_downloading_or_cookies(self):
        song = {"url": "https://youtube.com/watch?v=abc"}
        command = music_app.build_preflight_command({"format": "opus"}, song)
        joined = " ".join(command)
        self.assertIn("--simulate --get-url", joined)
        self.assertIn("--remote-components ejs:github", joined)
        self.assertIn("youtube:player_client=default,mweb", joined)
        self.assertNotIn("--cookies-from-browser", joined)

    def test_download_commands_never_use_browser_cookies(self):
        song = {"id": "abc", "index": 1, "title": "Demo", "url": "https://youtube.com/watch?v=abc"}
        with tempfile.TemporaryDirectory() as temp_dir:
            job = music_app.DownloadJob("job", [song], Path(temp_dir), {"format": "opus", "auth_browser": "firefox", "lyrics": True})
            commands = [
                music_app.build_command(job, song),
                music_app.build_lyrics_command(job, song),
                music_app.build_preflight_command({"format": "opus", "auth_browser": "firefox"}, song),
            ]
        for command in commands:
            self.assertNotIn("--cookies-from-browser", " ".join(command))

    def test_private_playlist_error_explains_sessions_are_not_supported(self):
        message = webapp_module.playlist_loader_module._friendly_error("This playlist is private")
        self.assertIn("públicas o no listadas", message)
        self.assertNotIn("Firefox", message)
        self.assertNotIn("Chrome", message)

    def test_playlist_rate_limit_and_bot_errors_are_not_reported_as_private(self):
        for raw in (
            "ERROR: HTTP Error 429: Too Many Requests",
            "ERROR: Sign in to confirm you're not a bot. Use --cookies-from-browser",
        ):
            with self.subTest(raw=raw):
                message = webapp_module.playlist_loader_module._friendly_error(raw)
                self.assertIn("limitó temporalmente", message)
                self.assertIn("HTTP 429", message)
                self.assertNotIn("playlist parece privada", message)

    @patch.object(music_app.ytdlp, "ensure_pot_provider", return_value=True)
    @patch.object(music_app.subprocess, "run")
    def test_unavailable_first_song_does_not_block_the_whole_queue(self, run_mock, _provider_mock):
        run_mock.return_value.returncode = 1
        run_mock.return_value.stdout = ""
        run_mock.return_value.stderr = "ERROR: Video unavailable"
        ok, detail = music_app.preflight_download(
            {"format": "opus", "auth_browser": "none"},
            {"url": "https://youtube.com/watch?v=missing"},
        )
        self.assertTrue(ok)
        self.assertIn("Video unavailable", detail)

    @patch.object(music_app.ytdlp, "ensure_pot_provider", return_value=True)
    @patch.object(music_app.subprocess, "run")
    def test_rate_limited_first_song_does_not_block_the_whole_queue(self, run_mock, _provider_mock):
        run_mock.return_value.returncode = 1
        run_mock.return_value.stdout = ""
        run_mock.return_value.stderr = (
            "WARNING: HTTP Error 429: Too Many Requests\n"
            "WARNING: Only images are available for download\n"
            "ERROR: Requested format is not available"
        )
        ok, detail = music_app.preflight_download(
            {"format": "opus", "auth_browser": "none"},
            {"url": "https://youtube.com/watch?v=rate-limited"},
        )
        self.assertTrue(ok)
        self.assertIn("429", detail)

    def test_choose_caption_prefers_vtt_over_json3(self):
        info = {"automatic_captions": {"es": [
            {"ext": "json3", "url": "https://example.test/json3"},
            {"ext": "srv3", "url": "https://example.test/srv3"},
            {"ext": "vtt", "url": "https://example.test/vtt"},
        ]}}
        self.assertEqual(music_app.choose_caption(info), ("https://example.test/vtt", "es", "vtt"))

    def test_caption_to_text_parses_json3_and_srv3(self):
        raw_json3 = json.dumps({"events": [
            {"segs": [{"utf8": "Hola"}, {"utf8": " mundo"}]},
            {"segs": [{"utf8": "\n"}]},
            {"segs": [{"utf8": "Hola mundo"}]},
            {"segs": [{"utf8": "Otra línea"}]},
        ]})
        self.assertEqual(music_app.caption_to_text(raw_json3, "json3"), "Hola mundo\nOtra línea")
        raw_srv3 = "<timedtext><body><p><s>Hola</s><s> mundo</s></p><p><s>Otra</s></p></body></timedtext>"
        self.assertEqual(music_app.caption_to_text(raw_srv3, "srv3"), "Hola mundo\nOtra")

    def test_vtt_to_text_ignores_note_style_and_region_blocks(self):
        raw = (
            "WEBVTT\n\nNOTE comentario interno\nno debe salir\n\n"
            "STYLE\n::cue { color: red }\n\n"
            "REGION\nid:top\n\n"
            "00:00:01.000 --> 00:00:02.000\nHola\n"
        )
        self.assertEqual(music_app.vtt_to_text(raw), "Hola")

    def _track_details_client(self, caption_bytes=None, urlopen_error=None):
        class FakeYDL:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=False):
                return {
                    "thumbnail": "https://i.ytimg.com/vi/abcdefghijk/hq.jpg",
                    "automatic_captions": {"es": [
                        {"ext": "json3", "url": "https://www.youtube.com/api/timedtext?fmt=json3"},
                        {"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?fmt=vtt"},
                    ]},
                }

        return FakeYDL

    def test_track_details_returns_vtt_lyrics_as_text(self):
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nLetra de prueba\n".encode("utf-8")
        fake_ydl = self._track_details_client()
        client = music_app.app.test_client()
        with patch.object(music_app.yt_dlp, "YoutubeDL", fake_ydl), \
                patch.object(webapp_module, "urlopen", return_value=io.BytesIO(vtt)) as opened:
            response = client.post("/api/track-details", json={
                "url": "https://www.youtube.com/watch?v=abcdefghijk", "include_lyrics": True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["lyrics"], "Letra de prueba")
        self.assertIn("fmt=vtt", opened.call_args[0][0].full_url)

    def test_track_details_are_cached_between_requests(self):
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nLetra cacheada\n".encode("utf-8")
        fake_ydl = self._track_details_client()
        created = []

        class CountingYDL(fake_ydl):
            def __init__(self, *args, **kwargs):
                created.append(1)
                super().__init__(*args, **kwargs)

        client = music_app.app.test_client()
        payload = {"url": "https://www.youtube.com/watch?v=abcdefghijk", "include_lyrics": True}
        with patch.object(music_app.yt_dlp, "YoutubeDL", CountingYDL), \
                patch.object(webapp_module, "urlopen", side_effect=lambda *a, **k: io.BytesIO(vtt)):
            first = client.post("/api/track-details", json=payload)
            second = client.post("/api/track-details", json=payload)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.get_json()["lyrics"], "Letra cacheada")
        self.assertTrue(second.get_json().get("cached"))
        self.assertEqual(len(created), 1)

    def test_track_details_keeps_details_when_caption_download_fails(self):
        fake_ydl = self._track_details_client()
        client = music_app.app.test_client()
        with patch.object(music_app.yt_dlp, "YoutubeDL", fake_ydl), \
                patch.object(webapp_module, "urlopen", side_effect=OSError("sin conexión")), \
                patch.object(webapp_module, "fetch_youtube_music_lyrics", return_value=""):
            response = client.post("/api/track-details", json={
                "url": "https://www.youtube.com/watch?v=abcdefghijk", "include_lyrics": True,
            })
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["lyrics_available"])
        self.assertIn("sin conexión", data["lyrics_error"])
        self.assertNotIn("lyrics", data)

    @patch.object(webapp_module, "ffmpeg_available", return_value=True)
    def test_invalid_numeric_options_return_json_400(self, _ffmpeg):
        client = music_app.app.test_client()
        song = {"id": "abcdefghijk", "index": 1, "title": "Demo", "url": "https://www.youtube.com/watch?v=abcdefghijk"}
        for field in ("cover_size", "concurrency", "timeout_minutes"):
            with self.subTest(field=field):
                response = client.post("/api/downloads", json={"songs": [song], "format": "opus", field: "abc"})
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())

    def test_valid_download_request_starts_run_job_thread(self):
        import threading as threading_module

        saved_jobs = dict(webapp_module.jobs)
        started = {}

        class FakeThread:
            def __init__(self, target=None, args=(), daemon=None, name=None):
                started["target"] = target
                started["args"] = args

            def start(self):
                started["started"] = True

        song = {"id": "jNQXAC9IVRw", "index": 1, "title": "Demo", "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}
        client = music_app.app.test_client()
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(webapp_module, "ffmpeg_available", return_value=True), \
                patch.object(webapp_module, "preflight_download", return_value=(True, "")), \
                patch.object(webapp_module, "save_pending_job"), \
                patch.object(webapp_module.threading, "Thread", FakeThread):
            response = client.post("/api/downloads", json={
                "songs": [song], "download_root": temp_dir, "job_id": "probe-job-1234",
            })
            try:
                self.assertEqual(response.status_code, 202)
                self.assertTrue(started.get("started"))
                self.assertIs(started["target"], webapp_module.run_job)
                job = webapp_module.jobs.get("probe-job-1234")
                self.assertIsNotNone(job)
                self.assertEqual(job.options["fast_aac"], True)
                self.assertEqual(job.options["concurrency"], 4)
                self.assertEqual(started["args"], (job,))
            finally:
                webapp_module.jobs.pop("probe-job-1234", None)
                webapp_module.jobs.clear()
                webapp_module.jobs.update(saved_jobs)

    def test_oversized_api_body_returns_json_413(self):
        client = music_app.app.test_client()
        big = json.dumps({"padding": "x" * (5 * 1024 * 1024)})
        response = client.post("/api/downloads", data=big, content_type="application/json")
        self.assertEqual(response.status_code, 413)
        self.assertIn("demasiado grande", response.get_json().get("error", ""))

    def test_concurrency_accepts_6_and_8_and_warns_low_disk_space(self):
        import collections
        import threading as threading_module

        class FakeThread:
            def __init__(self, target=None, args=(), daemon=None, name=None):
                pass

            def start(self):
                pass

        usage = collections.namedtuple("usage", "total used free")
        song = {"id": "jNQXAC9IVRw", "index": 1, "title": "Demo", "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}
        client = music_app.app.test_client()
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(webapp_module, "ffmpeg_available", return_value=True), \
                patch.object(webapp_module, "preflight_download", return_value=(True, "")), \
                patch.object(webapp_module, "save_pending_job"), \
                patch.object(webapp_module.threading, "Thread", FakeThread), \
                patch.object(webapp_module.shutil, "disk_usage", return_value=usage(1, 1, 10)):
            try:
                response = client.post("/api/downloads", json={
                    "songs": [song], "download_root": temp_dir, "job_id": "probe-job-5678",
                    "concurrency": 8,
                })
                self.assertEqual(response.status_code, 202)
                self.assertEqual(webapp_module.jobs["probe-job-5678"].options["concurrency"], 8)
                self.assertIn("poco espacio", response.get_json()["disk_warning"])
            finally:
                webapp_module.jobs.pop("probe-job-5678", None)

    def test_public_job_copies_active_entries(self):
        job = music_app.DownloadJob("job", [], Path("."), {})
        job.active["a:1"] = {"id": "a:1", "title": "Demo"}
        snapshot = music_app.public_job(job)
        job.active["a:1"]["attempt"] = 2
        self.assertNotIn("attempt", snapshot["active"][0])

    def test_duplicate_video_ids_get_unique_song_keys(self):
        first = music_app.song_key_for({"id": "abcdefghijk", "index": 1})
        second = music_app.song_key_for({"id": "abcdefghijk", "index": 2})
        self.assertNotEqual(first, second)

    def test_cancelled_lyrics_task_still_finalizes_audio(self):
        song = {"id": "abcdefghijk", "index": 3, "title": "Demo"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            temp_audio = root / ".__musicdl_0003_abcdefghijk__ Demo.opus"
            temp_audio.write_bytes(b"audio")
            job = music_app.DownloadJob("job", [song], root, {"lyrics": True})
            job.cancel_event.set()
            music_app.fetch_lyrics_best_effort(job, song)
            self.assertFalse(temp_audio.exists())
            self.assertTrue((root / "Demo.opus").exists())

    def test_clean_download_filename_keeps_real_titles(self):
        self.assertEqual(music_app.clean_download_filename("2024 - Canción.opus"), "2024 - Canción.opus")
        self.assertEqual(
            music_app.clean_download_filename("0048 - Ojos Marrones [6Pkw_7uW2ng].opus"),
            "Ojos Marrones.opus",
        )
        self.assertEqual(
            music_app.clean_download_filename(".__musicdl_0012_abcdefghijk__ Demo.opus"),
            "Demo.opus",
        )

    def test_related_files_ignores_plain_numbered_files(self):
        song = {"id": "abcdefghijk", "index": 2, "title": "Demo"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "0002 - Canción real.opus").write_bytes(b"keep")
            (root / "0002 - Demo [abc].jpg").write_bytes(b"old")
            job = music_app.DownloadJob("job", [song], root, {})
            names = {path.name for path in music_app.related_files(job, song)}
            self.assertEqual(names, {"0002 - Demo [abc].jpg"})

    @patch.object(webapp_module, "ffmpeg_available", return_value=True)
    def test_cancel_during_preflight_does_not_start_job(self, _ffmpeg):
        def fake_preflight(options, song, cancel_event=None):
            cancel_event.set()
            return True, ""

        client = music_app.app.test_client()
        payload = {
            "job_id": "test-job-1234",
            "songs": [{"id": "abcdefghijk", "index": 1, "title": "Demo", "url": "https://www.youtube.com/watch?v=abcdefghijk"}],
            "format": "opus", "lyrics": False, "playlist_name": "Preflight",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            payload["download_root"] = temp_dir
            with patch.object(webapp_module, "preflight_download", side_effect=fake_preflight):
                response = client.post("/api/downloads", json=payload)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.get_json().get("cancelled"))
        self.assertNotIn("test-job-1234", music_app.jobs)

    def test_track_details_falls_back_to_youtube_music_lyrics(self):
        class FakeYDL:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=False):
                return {
                    "id": "ZKvvsEgNz1Q", "title": "Blue Zone", "artist": "Don Omar",
                    "thumbnail": "https://i.ytimg.com/vi/ZKvvsEgNz1Q/hq.jpg",
                }

        client = music_app.app.test_client()
        with patch.object(music_app.yt_dlp, "YoutubeDL", FakeYDL), \
                patch.object(webapp_module, "fetch_youtube_music_lyrics", return_value="Bartender, otro Blue") as fallback:
            response = client.post("/api/track-details", json={
                "url": "https://www.youtube.com/watch?v=ZKvvsEgNz1Q", "include_lyrics": True,
            })
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["lyrics"], "Bartender, otro Blue")
        self.assertEqual(data["lyrics_source"], "youtube-music")
        self.assertTrue(data["lyrics_available"])
        fallback.assert_called_once_with("ZKvvsEgNz1Q", title="Blue Zone", artist="Don Omar")

    def test_timed_lyrics_payload_normalizes_synced_and_plain(self):
        synced = lyrics_module._timed_lyrics_payload({
            "lyrics": [{"text": "Hola", "start_time": 1000, "end_time": 2500}, {"text": "Mundo", "start_time": 2500}]
        })
        self.assertTrue(synced["synced"])
        self.assertEqual(synced["lines"][0], {"text": "Hola", "start": 1.0, "end": 2.5})
        self.assertEqual(synced["lyrics"], "Hola\nMundo")
        plain = lyrics_module._timed_lyrics_payload({"lyrics": "Línea 1\r\nLínea 2"})
        self.assertFalse(plain["synced"])
        self.assertEqual(plain["lines"], [])
        self.assertEqual(plain["lyrics"], "Línea 1\nLínea 2")
        self.assertIsNone(lyrics_module._timed_lyrics_payload({"lyrics": []}))

    def test_player_lyrics_endpoint_returns_synced_lines_and_caches(self):
        client = music_app.app.test_client()
        webapp_module.LYRICS_CACHE.clear()
        payload = {"url": "https://www.youtube.com/watch?v=abcdefghijk", "title": "Demo", "artist": "Artista"}
        fake = {"lines": [{"text": "Hola", "start": 1.0, "end": 2.0}], "synced": True, "lyrics": "Hola"}
        with patch.object(lyrics_module, "fetch_youtube_music_timed_lyrics", return_value=fake) as fetch:
            first = client.post("/api/lyrics", json=payload)
            second = client.post("/api/lyrics", json=payload)
        self.assertEqual(first.status_code, 200)
        data = first.get_json()
        self.assertTrue(data["synced"])
        self.assertEqual(data["lines"][0]["start"], 1.0)
        self.assertEqual(data["source"], "youtube-music")
        self.assertTrue(second.get_json()["cached"])
        fetch.assert_called_once_with("abcdefghijk", title="Demo", artist="Artista")
        self.assertEqual(client.post("/api/lyrics", json={"url": "not-a-url"}).status_code, 400)

    def test_video_id_from_url(self):
        self.assertEqual(music_app.video_id_from_url("https://www.youtube.com/watch?v=ZKvvsEgNz1Q"), "ZKvvsEgNz1Q")
        self.assertEqual(music_app.video_id_from_url("https://youtu.be/ZKvvsEgNz1Q?t=10"), "ZKvvsEgNz1Q")
        self.assertEqual(music_app.video_id_from_url("https://www.youtube.com/playlist?list=PL123"), "")

    def test_fetch_lyrics_uses_youtube_music_when_there_are_no_captions(self):
        song = {"id": "ZKvvsEgNz1Q", "index": 1, "title": "Blue Zone"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job = music_app.DownloadJob("job", [song], root, {"lyrics": True})
            fake = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            with patch.object(music_app.subprocess, "run", return_value=fake), \
                    patch.object(lyrics_module, "fetch_youtube_music_lyrics", return_value="Letra YT Music") as fallback:
                music_app.fetch_lyrics_best_effort(job, song)
        fallback.assert_called_once_with("ZKvvsEgNz1Q", title="Blue Zone", artist="")
        self.assertEqual(job.warnings, [])

    def test_youtube_music_lyrics_falls_back_to_search_by_title_and_artist(self):
        import sys
        import types

        class FakeClient:
            def __init__(self):
                self.looked_up = []

            def get_watch_playlist(self, video_id):
                self.looked_up.append(video_id)
                if video_id == "RKeJ5-Ovtps":
                    return {"lyrics": None}
                return {"lyrics": "BROWSE_2"}

            def get_lyrics(self, browse_id):
                return {"lyrics": "No, no fue falta de amor"}

            def search(self, query, filter=None, limit=None):
                self.query = query
                return [{"videoId": "RKeJ5-Ovtps"}, {"videoId": "abcdefghijk"}]

        client = FakeClient()
        fake_module = types.ModuleType("ytmusicapi")
        fake_module.YTMusic = lambda: client
        with patch.dict(sys.modules, {"ytmusicapi": fake_module}):
            text = lyrics_module.fetch_youtube_music_lyrics("RKeJ5-Ovtps", title="No Fue Falta de Amor", artist="Nasa Histoires")
        self.assertEqual(text, "No, no fue falta de amor")
        self.assertEqual(client.looked_up, ["RKeJ5-Ovtps", "abcdefghijk"])
        self.assertEqual(client.query, "No Fue Falta de Amor Nasa Histoires")

    @unittest.skipUnless(music_app.ffmpeg_available(), "FFmpeg is required")
    def test_fallback_lyrics_are_embedded_in_opus(self):
        song = {"id": "ZKvvsEgNz1Q", "index": 4, "title": "Blue Zone"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            audio_path = root / ".__musicdl_0004_ZKvvsEgNz1Q__ Blue Zone.opus"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.1",
                "-c:a", "libopus", str(audio_path),
            ], check=True)
            job = music_app.DownloadJob("job", [song], root, {"lyrics": True})
            music_app.embed_lyrics_and_cleanup(job, song, success=True, fallback_lyrics="Bartender, otro Blue")
            final = root / "Blue Zone.opus"
            tags = MutagenFile(final).tags
            value = tags["LYRICS"]
            self.assertIn("Bartender, otro Blue", " ".join(value if isinstance(value, list) else [str(value)]))

    def test_playlist_manifest_records_and_merges_completed_songs(self):
        song1 = {"id": "abcdefghijk", "index": 1, "title": "Uno", "artist": "A", "url": "https://www.youtube.com/watch?v=abcdefghijk"}
        song2 = {"id": "lmnopqrstuv", "index": 2, "title": "Dos", "artist": "B", "url": "https://www.youtube.com/watch?v=lmnopqrstuv"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job = music_app.DownloadJob("job", [song1], root, {"format": "opus", "playlist_name": "Regueton"})
            job.results.append({"song": song1, "status": "completed"})
            job.results.append({"song": song2, "status": "failed", "error": "x"})
            music_app.update_playlist_manifest(job)
            manifest = music_app.read_playlist_manifest(root)
            self.assertEqual(manifest["playlist_title"], "Regueton")
            self.assertEqual(music_app.manifest_song_ids(manifest), {"abcdefghijk"})
            response = music_app.manifest_response(manifest)
            self.assertEqual(response["failed_ids"], ["lmnopqrstuv"])
            self.assertEqual(response["failed_entries"][0]["error"], "x")
            first_at = manifest["first_downloaded_at"]

            job2 = music_app.DownloadJob("job2", [song2], root, {"format": "mp3", "playlist_name": "Regueton"})
            job2.results.append({"song": song2, "status": "completed"})
            music_app.update_playlist_manifest(job2)
            manifest = music_app.read_playlist_manifest(root)
            self.assertEqual(music_app.manifest_song_ids(manifest), {"abcdefghijk", "lmnopqrstuv"})
            self.assertEqual(music_app.manifest_failed_entries(manifest), [])
            self.assertEqual(manifest["first_downloaded_at"], first_at)
            self.assertEqual(len(manifest["downloaded"]), 2)
            formats = {item["id"]: item["format"] for item in manifest["downloaded"]}
            self.assertEqual(formats, {"abcdefghijk": "opus", "lmnopqrstuv": "mp3"})

            job3 = music_app.DownloadJob("job3", [song2], root, {"playlist_name": "Regueton"})
            job3.results.append({"song": song2, "status": "failed", "error": "x"})
            music_app.update_playlist_manifest(job3)
            self.assertEqual(len(music_app.read_playlist_manifest(root)["downloaded"]), 2)

    def test_read_playlist_manifest_rejects_foreign_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / music_app.PLAYLIST_MANIFEST_NAME).write_text('{"app": "Otra", "downloaded": []}', encoding="utf-8")
            self.assertEqual(music_app.read_playlist_manifest(root), {})
            (root / music_app.PLAYLIST_MANIFEST_NAME).write_text("no es json", encoding="utf-8")
            self.assertEqual(music_app.read_playlist_manifest(root), {})

    def test_manifest_inspect_and_check_endpoints(self):
        client = music_app.app.test_client()
        self.assertEqual(client.post("/api/manifest/inspect", json={"content": "no es json"}).status_code, 400)
        foreign = client.post("/api/manifest/inspect", json={"content": json.dumps({"app": "Otra", "downloaded": []})})
        self.assertEqual(foreign.status_code, 400)

        manifest = {
            "app": "OngakuDownloader", "version": 1, "playlist_title": "Regueton",
            "updated_at": "2026-12-28T15:00:00-03:00",
            "downloaded": [{"id": "abcdefghijk", "title": "Uno"}],
        }
        good = client.post("/api/manifest/inspect", json={"content": json.dumps(manifest)})
        self.assertEqual(good.status_code, 200)
        data = good.get_json()
        self.assertTrue(data["found"])
        self.assertEqual(data["downloaded_ids"], ["abcdefghijk"])
        self.assertEqual(data["playlist_title"], "Regueton")
        self.assertEqual(data["failed_entries"], [])

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir) / "Regueton"
            folder.mkdir()
            (folder / music_app.PLAYLIST_MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
            check = client.post("/api/manifest/check", json={"download_root": temp_dir, "playlist_name": "Regueton"})
            self.assertEqual(check.status_code, 200)
            self.assertEqual(check.get_json()["downloaded_ids"], ["abcdefghijk"])
            empty = client.post("/api/manifest/check", json={"download_root": temp_dir, "playlist_name": "Otra"})
            self.assertFalse(empty.get_json()["found"])

    def test_pending_job_is_saved_and_cleared(self):
        song = {"id": "abcdefghijk", "index": 1, "title": "Demo", "url": "https://www.youtube.com/watch?v=abcdefghijk"}
        with tempfile.TemporaryDirectory() as temp_dir:
            pending = Path(temp_dir) / "pending-job.json"
            job = music_app.DownloadJob("job-pending-1", [song], Path(temp_dir), {"format": "opus", "lyrics": False})
            with patch.object(jobs_module, "PENDING_JOB_FILE", pending):
                music_app.jobs_module_ref.save_pending_job(job)
                self.assertEqual(json.loads(pending.read_text(encoding="utf-8"))["job_id"], "job-pending-1")
                music_app.jobs_module_ref.clear_pending_job("otro-trabajo")
                self.assertTrue(pending.exists())
                music_app.jobs_module_ref.clear_pending_job(job.id)
                self.assertFalse(pending.exists())

    def test_resume_pending_job_skips_downloaded_songs(self):
        first = {"id": "abcdefghijk", "index": 1, "title": "Uno", "url": "https://www.youtube.com/watch?v=abcdefghijk"}
        second = {"id": "lmnopqrstuv", "index": 2, "title": "Dos", "url": "https://www.youtube.com/watch?v=lmnopqrstuv"}
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            folder = root / "Regueton"
            folder.mkdir()
            pending = root / "pending-job.json"
            manifest = {"app": "OngakuDownloader", "version": 1, "downloaded": [{"id": "abcdefghijk"}]}
            (folder / music_app.PLAYLIST_MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
            pending.write_text(json.dumps({
                "job_id": "resume-job-1", "songs": [first, second], "download_path": str(folder),
                "options": {"format": "opus", "lyrics": False, "concurrency": 1},
            }), encoding="utf-8")
            try:
                with patch.object(jobs_module, "PENDING_JOB_FILE", pending):
                    job = jobs_module.resume_pending_job(start_thread=False)
                    self.assertIsNotNone(job)
                    self.assertEqual([song["id"] for song in job.songs], ["lmnopqrstuv"])
                    self.assertTrue(pending.exists())
            finally:
                with jobs_module.jobs_lock:
                    jobs_module.jobs.pop("resume-job-1", None)

    def test_download_progress_regex_parses_yt_dlp_output(self):
        match = jobs_module.DOWNLOAD_PROGRESS.match("[download]  42.5% of  3.20MiB at  1.00MiB/s ETA 00:02")
        self.assertIsNotNone(match)
        self.assertEqual(float(match.group(1)), 42.5)
        self.assertIsNone(jobs_module.DOWNLOAD_PROGRESS.match("[ExtractAudio] Destination: Demo.opus"))

    def test_playlist_count_is_not_overwritten_by_manifest_info(self):
        class FakeYDL:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=False, process=True):
                entries = [
                    {"id": "RKeJ5-Ovtps", "title": "No Fue Falta de Amor", "duration": 233,
                     "thumbnails": [{"url": "https://i.ytimg.com/vi/RKeJ5-Ovtps/hq.jpg"}]},
                    {"id": "abcdefghijk", "title": "Otra", "duration": 120},
                ]
                return {"title": "clasicas", "uploader": "Jhon Qug", "entries": (item for item in entries)}

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir) / "clasicas"
            folder.mkdir()
            manifest = {"app": "OngakuDownloader", "version": 1, "downloaded": [{"id": "RKeJ5-Ovtps"}]}
            (folder / music_app.PLAYLIST_MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
            client = music_app.app.test_client()
            with patch.object(webapp_module.playlist_loader_module.yt_dlp, "YoutubeDL", FakeYDL):
                response = client.post("/api/playlist", json={
                    "url": "https://www.youtube.com/playlist?list=PL123", "download_root": temp_dir,
                })
                self.assertEqual(response.status_code, 202)
                load_id = response.get_json()["load_id"]
                for _ in range(50):
                    status = client.get(f"/api/playlist/loads/{load_id}?since=0").get_json()
                    if status["status"] != "loading":
                        break
                    time.sleep(0.02)
        self.assertEqual(status["status"], "done")
        self.assertEqual(status["title"], "clasicas")
        self.assertEqual(status["count"], 2)
        self.assertEqual([song["id"] for song in status["songs"]], ["RKeJ5-Ovtps", "abcdefghijk"])
        self.assertTrue(status["songs"][0]["downloaded"])
        self.assertFalse(status["songs"][1]["downloaded"])
        self.assertEqual(status["downloaded_count"], 1)
        self.assertEqual(status["downloaded_ids"], ["RKeJ5-Ovtps"])
        self.assertIn("failed_entries", status)
        self.assertNotIn("timestamp", status["songs"][0])
        incremental = client.get(f"/api/playlist/loads/{load_id}?since=2").get_json()
        self.assertEqual(incremental["songs"], [])
        self.assertNotIn("downloaded_ids", incremental)
        self.assertNotIn("failed_entries", incremental)
        self.assertEqual(client.get("/api/playlist/loads/no-existe").status_code, 404)

    def test_preview_endpoint_extracts_url_and_caches_it(self):
        import time as time_module
        webapp_module.PREVIEW_CACHE.clear()
        client = music_app.app.test_client()
        song_url = "https://www.youtube.com/watch?v=RKeJ5-Ovtps"
        stream = "https://rr1---sn-test.googlevideo.com/videoplayback?expire=1"
        with patch.object(webapp_module.ytdlp_module, "extract_audio_url", return_value=stream) as extractor:
            first = client.post("/api/preview", json={"url": song_url})
            second = client.post("/api/preview", json={"url": song_url})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.get_json()["audio_url"], stream)
        self.assertTrue(second.get_json()["cached"])
        extractor.assert_called_once()
        self.assertEqual(client.post("/api/preview", json={"url": "https://evil.example/x"}).status_code, 400)
        with patch.object(webapp_module.ytdlp_module, "extract_audio_url", return_value="https://other.googlevideo.com/x"):
            webapp_module.PREVIEW_CACHE.clear()
            with patch.object(webapp_module.time, "time", return_value=time_module.time() + 10_000):
                result = client.post("/api/preview", json={"url": "https://www.youtube.com/watch?v=abcdefghijk"})
        self.assertEqual(result.status_code, 200)

    def test_preview_extraction_prefers_fast_client_and_falls_back_in_process(self):
        profiles = []

        def fake_extract(song, profile):
            profiles.append(profile)
            if len(profiles) == 1:
                raise RuntimeError("fallo temporal")
            return "https://rr1---sn-test.googlevideo.com/videoplayback?expire=1"

        song = {"url": "https://www.youtube.com/watch?v=abcdefghijk"}
        with patch.object(webapp_module.ytdlp_module, "ensure_pot_provider", return_value=True), \
                patch.object(webapp_module.ytdlp_module, "_extract_preview_url_inprocess", side_effect=fake_extract), \
                patch.object(webapp_module.ytdlp_module.time, "sleep"):
            result = webapp_module.ytdlp_module.extract_audio_url(song)
        self.assertTrue(result.startswith("https://rr1---sn-test.googlevideo.com/"))
        self.assertEqual(profiles, ["android_vr", "default,mweb"])
        self.assertEqual(
            webapp_module.ytdlp_module._preview_url_from_info({"url": "https://evil.example/x"}), ""
        )
        self.assertEqual(
            webapp_module.ytdlp_module._preview_url_from_info(
                {"url": "https://rr1---sn-test.googlevideo.com/videoplayback?expire=1"}
            ),
            "https://rr1---sn-test.googlevideo.com/videoplayback?expire=1",
        )

    def test_preview_endpoint_reports_extraction_errors(self):
        webapp_module.PREVIEW_CACHE.clear()
        client = music_app.app.test_client()
        with patch.object(webapp_module.ytdlp_module, "extract_audio_url", side_effect=RuntimeError("sin formato")):
            response = client.post("/api/preview", json={"url": "https://www.youtube.com/watch?v=abcdefghijk"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("sin formato", response.get_json()["error"])

    def test_select_folder_uses_native_dialog(self):
        client = music_app.app.test_client()
        with tempfile.TemporaryDirectory() as initial_dir, \
                patch.object(webapp_module, "pick_folder", return_value="C:\\Users\\jhonq\\Music") as picker:
            response = client.post("/api/select-folder", json={"initial": initial_dir})
            picker.assert_called_once_with(str(Path(initial_dir)))
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["path"], "C:\\Users\\jhonq\\Music")
        self.assertFalse(data["cancelled"])

    def test_select_folder_cancel_and_error(self):
        client = music_app.app.test_client()
        with patch.object(webapp_module, "pick_folder", return_value=""):
            response = client.post("/api/select-folder", json={"initial": "C:\\Users\\jhonq"})
        self.assertTrue(response.get_json()["cancelled"])
        self.assertEqual(response.get_json()["path"], "")
        with patch.object(webapp_module, "pick_folder", side_effect=OSError("fallo del diálogo")):
            response = client.post("/api/select-folder", json={"initial": "C:\\Users\\jhonq"})
        self.assertEqual(response.status_code, 500)
        self.assertIn("fallo del diálogo", response.get_json()["error"])

    def test_diagnostics_log_endpoint(self):
        client = music_app.app.test_client()
        response = client.get("/api/diagnostics/log")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertIn("path", data)
        self.assertIsInstance(data["lines"], list)

    def test_finished_old_jobs_are_purged(self):
        old = music_app.DownloadJob("old-job", [], Path("."), {}, status="completed", created_at=time.time() - 7200)
        recent = music_app.DownloadJob("recent-job", [], Path("."), {}, status="completed")
        active = music_app.DownloadJob("active-job", [], Path("."), {}, status="downloading", created_at=time.time() - 7200)
        with music_app.jobs_lock:
            music_app.jobs.update({"old-job": old, "recent-job": recent, "active-job": active})
        try:
            music_app.purge_old_jobs()
            with music_app.jobs_lock:
                self.assertNotIn("old-job", music_app.jobs)
                self.assertIn("recent-job", music_app.jobs)
                self.assertIn("active-job", music_app.jobs)
        finally:
            with music_app.jobs_lock:
                for job_id in ("old-job", "recent-job", "active-job"):
                    music_app.jobs.pop(job_id, None)


if __name__ == "__main__":
    unittest.main()
