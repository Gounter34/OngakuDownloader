import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ongaku import jobs as jobs_module
from ongaku import manifest as manifest_module

FAKE_DOWNLOAD = r'''
import pathlib, sys, time
out = pathlib.Path(sys.argv[1])
state = pathlib.Path(sys.argv[2])
mode = sys.argv[3]
count = int(state.read_text()) + 1 if state.exists() else 1
state.write_text(str(count))
if mode == "retry" and count == 1:
    print("ERROR: HTTP Error 403: Forbidden", flush=True)
    sys.exit(1)
if mode == "retry3" and count == 1:
    print("ERROR: HTTP Error 403: Forbidden", flush=True)
    sys.exit(1)
if mode == "retry3" and count == 2:
    print("ERROR: error desconocido de prueba", flush=True)
    sys.exit(1)
if mode == "429once" and count == 1:
    print("ERROR: HTTP Error 429: Too Many Requests", flush=True)
    sys.exit(1)
if mode == "fail":
    print("ERROR: Video unavailable", flush=True)
    sys.exit(1)
if mode == "hang":
    time.sleep(30)
    sys.exit(0)
print("[ongaku-quality] Opus 160 kbps -> Opus 160 kbps", flush=True)
print("[download] 50.0%", flush=True)
print("[download] 100.0%", flush=True)
out.write_bytes(b"fake-audio")
sys.exit(0)
'''


def fake_build_command(job, song, profile="default,mweb"):
    out = Path(job.download_path) / f".__musicdl_{song['index']:04d}_{song['id']}__ {song['title']}.opus"
    state = Path(job.download_path) / f".state-{song['id']}.txt"
    return [sys.executable, "-c", FAKE_DOWNLOAD, str(out), str(state), song.get("_mode", "ok")]


def make_song(mode):
    return {
        "id": "abcdefghijk",
        "index": 1,
        "title": "Demo",
        "url": "https://www.youtube.com/watch?v=abcdefghijk",
        "_mode": mode,
    }


def make_job(root, mode, options=None):
    opts = {"format": "opus", "quality": "max", "cover": False, "lyrics": False, "concurrency": 1, "timeout_minutes": 15}
    if options:
        opts.update(options)
    return jobs_module.DownloadJob(f"flow-{mode}", [make_song(mode)], Path(root), opts)


class JobsFlowTests(unittest.TestCase):
    def test_success_writes_manifest_logs_quality_and_finalizes_name(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command), \
                patch.object(jobs_module, "append_app_log") as log_mock:
            job = make_job(temp_dir, "ok")
            jobs_module.run_job(job)
            files = sorted(path.name for path in Path(temp_dir).iterdir())
            manifest = Path(temp_dir) / "ongaku-playlist.json"
            self.assertEqual(job.status, "completed")
            self.assertEqual(job.succeeded, 1)
            self.assertIn("Demo.opus", files)
            self.assertTrue(manifest.is_file())
            self.assertEqual(job.results[0].get("quality"), "Opus 160 kbps -> Opus 160 kbps")
            self.assertTrue(job.started_at)
            log_mock.assert_called_once()
            self.assertIn("Opus 160 kbps", log_mock.call_args[0][0])

    def test_403_failure_retries_with_visionos(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command), \
                patch.object(jobs_module.time, "sleep", return_value=None), \
                patch.object(jobs_module, "append_app_log"):
            job = make_job(temp_dir, "retry")
            jobs_module.run_job(job)
            state = (Path(temp_dir) / ".state-abcdefghijk.txt").read_text()
            self.assertEqual(state, "2")
            self.assertEqual(job.status, "completed")
            self.assertEqual(job.succeeded, 1)
            self.assertEqual(job.results[0].get("profile"), "visionos")
            self.assertTrue(job.results[0].get("recovered_after_retry"))
            self.assertEqual(len(job.warnings), 1)

    def test_prescheduled_fallback_profiles_are_tried_even_on_unknown_error(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command), \
                patch.object(jobs_module.time, "sleep", return_value=None), \
                patch.object(jobs_module, "append_app_log"):
            job = make_job(temp_dir, "retry3")
            jobs_module.run_job(job)
            state = (Path(temp_dir) / ".state-abcdefghijk.txt").read_text()
            self.assertEqual(state, "3")
            self.assertEqual(job.succeeded, 1)
            self.assertEqual(job.results[0].get("profile"), "web_embedded,android_vr")

    def test_unavailable_video_is_song_error_not_fatal(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command), \
                patch.object(jobs_module.time, "sleep", return_value=None):
            job = make_job(temp_dir, "fail")
            jobs_module.run_job(job)
            self.assertEqual(job.status, "completed_with_errors")
            self.assertEqual(job.failed, 1)
            self.assertEqual(job.succeeded, 0)
            self.assertIn("ya no está disponible", job.errors[0]["error"])
            self.assertEqual(job.fatal_error, "")
            self.assertFalse(job.cancel_event.is_set())
            manifest = manifest_module.read_playlist_manifest(Path(temp_dir))
            self.assertEqual([item["id"] for item in manifest_module.manifest_failed_entries(manifest)], ["abcdefghijk"])

    def test_http_429_triggers_cooldown_lowers_concurrency_and_retries(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command), \
                patch.object(jobs_module, "append_app_log") as log_mock, \
                patch.object(jobs_module, "RATE_LIMIT_COOLDOWN_SECONDS", 0.05), \
                patch.object(jobs_module, "RATE_LIMIT_MAX_COOLDOWN_SECONDS", 0.1), \
                patch.object(jobs_module, "MAX_RATE_LIMIT_RETRIES", 2):
            started = time.perf_counter()
            job = make_job(temp_dir, "429once", {"concurrency": 4})
            jobs_module.run_job(job)
            elapsed = time.perf_counter() - started
            state = (Path(temp_dir) / ".state-abcdefghijk.txt").read_text()
            self.assertEqual(state, "2")
            self.assertEqual(job.status, "completed")
            self.assertEqual(job.succeeded, 1)
            self.assertEqual(job.rate_limit_events, 1)
            self.assertEqual(job.concurrency_limit, 2)
            self.assertEqual(job.results[0].get("attempts"), 2)
            self.assertTrue(job.results[0].get("recovered_after_retry"))
            self.assertLess(elapsed, 5)
            log_mock.assert_called()
            self.assertTrue(any("[límite]" in call.args[0] for call in log_mock.call_args_list))

    def test_cooldown_sequence_reduces_concurrency_from_4_to_2_to_1(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job = make_job(temp_dir, "ok", {"concurrency": 4})
            job.concurrency_limit = 4
            delay1, limit1 = jobs_module.trigger_rate_limit_cooldown(job)
            delay2, limit2 = jobs_module.trigger_rate_limit_cooldown(job)
            delay3, limit3 = jobs_module.trigger_rate_limit_cooldown(job)
            self.assertEqual((delay1, limit1), (30, 2))
            self.assertEqual((delay2, limit2), (60, 1))
            self.assertEqual((delay3, limit3), (60, 1))
            self.assertEqual(job.rate_limit_events, 3)
            self.assertGreaterEqual(job.rate_limit_until, time.time() + 59)

    def test_bot_challenge_detection_handles_replacement_apostrophe(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command):
            job = make_job(temp_dir, "ok")
            job.options["timeout_minutes"] = 15
            with patch.object(jobs_module, "build_command", return_value=[
                sys.executable, "-c",
                "import sys; print('ERROR: [youtube] x: Sign in to confirm you\\ufffdre not a bot.', flush=True); sys.exit(1)",
            ]), patch.object(jobs_module.time, "sleep", return_value=None):
                jobs_module.run_job(job)
            self.assertEqual(job.status, "blocked")
            self.assertIn("iniciar sesión", job.fatal_error)
            self.assertTrue(job.cancel_event.is_set())
            self.assertEqual(job.rate_limit_events, 0)

    def test_timeout_kills_track_and_marks_failed(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command):
            started = time.perf_counter()
            job = make_job(temp_dir, "hang", {"timeout_minutes": 0})
            jobs_module.run_job(job)
            elapsed = time.perf_counter() - started
            self.assertEqual(job.status, "completed_with_errors")
            self.assertEqual(job.failed, 1)
            self.assertIn("límite", job.errors[0]["error"])
            self.assertLess(elapsed, 8)

    def test_manifest_is_saved_incrementally_while_other_songs_are_running(self):
        song_ok = {"id": "abcdefghijk", "index": 1, "title": "Primera", "url": "https://www.youtube.com/watch?v=abcdefghijk", "_mode": "ok"}
        song_hang = {"id": "lmnopqrstuv", "index": 2, "title": "Segunda", "url": "https://www.youtube.com/watch?v=lmnopqrstuv", "_mode": "hang"}
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command):
            job = jobs_module.DownloadJob(
                "flow-incremental", [song_ok, song_hang], Path(temp_dir),
                {"format": "opus", "quality": "max", "cover": False, "lyrics": False, "concurrency": 2, "timeout_minutes": 15},
            )
            thread = threading.Thread(target=jobs_module.run_job, args=(job,))
            thread.start()
            manifest_path = Path(temp_dir) / "ongaku-playlist.json"
            deadline = time.time() + 6
            manifest = {}
            while time.time() < deadline:
                if manifest_path.is_file():
                    try:
                        manifest = jobs_module.read_playlist_manifest(Path(temp_dir))
                    except Exception:
                        manifest = {}
                    if manifest:
                        break
                time.sleep(0.05)
            self.assertEqual([item["id"] for item in manifest.get("downloaded") or []], ["abcdefghijk"])
            self.assertTrue(thread.is_alive())
            job.cancel_event.set()
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())

    def test_cancel_terminates_running_process(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(jobs_module, "build_command", side_effect=fake_build_command):
            job = make_job(temp_dir, "hang")
            thread = threading.Thread(target=jobs_module.run_job, args=(job,))
            thread.start()
            deadline = time.time() + 5
            while not job.processes and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(job.processes, "El proceso falso no llegó a iniciarse")
            job.cancel_event.set()
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(job.status, "cancelled")
            self.assertEqual(job.cancelled_count, 1)
            self.assertEqual(job.failed, 0)


if __name__ == "__main__":
    unittest.main()
