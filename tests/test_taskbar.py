import copy
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import desktop
from ongaku import jobs as jobs_module
from ongaku.taskbar import TaskbarProgress, TaskbarWatcher


class TaskbarProgressTests(unittest.TestCase):
    def test_single_job_progress_and_clear(self):
        tracker = TaskbarProgress()
        self.assertEqual(tracker.update({}), ("none", 0))
        self.assertEqual(tracker.update({"a": {"status": "queued", "progress": 0}}), ("indeterminate", 0))
        self.assertEqual(tracker.update({"a": {"status": "running", "progress": 35}}), ("normal", 35))
        self.assertEqual(tracker.update({"a": {"status": "done", "progress": 100}}), ("none", 0))

    def test_error_shows_red_briefly_and_new_job_replaces_it(self):
        tracker = TaskbarProgress(error_seconds=5)
        tracker.update({"a": {"status": "running", "progress": 80}}, now=100)
        self.assertEqual(tracker.update({"a": {"status": "error", "progress": 80}}, now=101), ("error", 100))
        self.assertEqual(tracker.update({"a": {"status": "error", "progress": 80}}, now=104), ("error", 100))
        self.assertEqual(tracker.update({"a": {"status": "error", "progress": 80}}, now=107), ("none", 0))
        self.assertEqual(tracker.update({"b": {"status": "running", "progress": 10}}, now=108), ("normal", 10))

    def test_queue_progress_is_continuous_across_jobs(self):
        tracker = TaskbarProgress()
        states = {
            "a": {"status": "running", "progress": 50},
            "b": {"status": "queued", "progress": 0},
        }
        self.assertEqual(tracker.update(states), ("normal", 25))
        states["a"] = {"status": "done", "progress": 100}
        states["b"] = {"status": "running", "progress": 40}
        self.assertEqual(tracker.update(states), ("normal", 70))
        states["b"] = {"status": "done", "progress": 100}
        self.assertEqual(tracker.update(states), ("none", 0))


class TaskbarJobStateTests(unittest.TestCase):
    def test_taskbar_states_reflect_active_job_progress(self):
        songs = [{"id": "abc", "index": 1, "title": "Uno"}, {"id": "abc", "index": 2, "title": "Dos"}]
        job = jobs_module.DownloadJob("taskbar-test-1", songs, Path("."), {"format": "opus"})
        job.status = "downloading"
        job.finished = 0
        job.active = {"abc:1": {"progress": 40.0}}
        with jobs_module.jobs_lock:
            jobs_module.jobs["taskbar-test-1"] = job
        try:
            states = jobs_module.taskbar_states()
            self.assertEqual(states["taskbar-test-1"], {"status": "running", "progress": 20.0})
            job.status = "queued"
            self.assertEqual(jobs_module.taskbar_states()["taskbar-test-1"]["status"], "queued")
            job.status = "adding_lyrics"
            self.assertGreaterEqual(jobs_module.taskbar_states()["taskbar-test-1"]["progress"], 99.0)
            job.status = "completed_with_errors"
            job.failed = 1
            self.assertEqual(jobs_module.taskbar_states()["taskbar-test-1"]["status"], "error")
            job.failed = 0
            job.status = "completed"
            self.assertEqual(jobs_module.taskbar_states()["taskbar-test-1"]["status"], "done")
        finally:
            with jobs_module.jobs_lock:
                jobs_module.jobs.pop("taskbar-test-1", None)


class TaskbarWatcherTests(unittest.TestCase):
    def test_watcher_applies_and_clears_progress(self):
        class Handle:
            def ToInt64(self):
                return 1234

        class FakeTaskbar:
            def __init__(self):
                self.calls = []
                self.cleared = []

            def apply(self, hwnd, mode, percent):
                self.calls.append((hwnd, mode, percent))

            def clear(self, hwnd):
                self.cleared.append(hwnd)

        taskbar = FakeTaskbar()
        window = SimpleNamespace(native=SimpleNamespace(Handle=Handle()))
        states = {"a": {"status": "running", "progress": 70}}
        watcher = TaskbarWatcher(window, lambda: copy.deepcopy(states), interval=0.01, taskbar=taskbar)
        watcher.start()
        deadline = time.monotonic() + 2
        while not taskbar.calls and time.monotonic() < deadline:
            time.sleep(0.02)
        states["a"] = {"status": "done", "progress": 100}
        deadline = time.monotonic() + 2
        while not any(call[1] == "none" for call in taskbar.calls) and time.monotonic() < deadline:
            time.sleep(0.02)
        watcher.stop()
        self.assertIn((1234, "normal", 70), taskbar.calls)
        self.assertIn((1234, "none", 0), taskbar.calls)
        self.assertIn(1234, taskbar.cleared)

    def test_open_window_starts_and_stops_taskbar_watcher(self):
        class Handle:
            def ToInt64(self):
                return 1234

        class FakeWatcher:
            stopped = False

            def __init__(self, window, provider):
                self.window = window
                self.provider = provider

            def capture_handle(self, *args):
                pass

            def start(self):
                return self

            def stop(self):
                FakeWatcher.stopped = True

        import sys
        import types

        fake_webview = types.ModuleType("webview")
        fake_window = SimpleNamespace(native=SimpleNamespace(Handle=Handle()), events=SimpleNamespace(shown=[]))
        with patch.dict(sys.modules, {"webview": fake_webview}), \
                patch.object(fake_webview, "create_window", return_value=fake_window, create=True), \
                patch.object(fake_webview, "start", create=True), \
                patch("ongaku.taskbar.TaskbarWatcher", FakeWatcher):
            self.assertTrue(desktop.open_window("http://127.0.0.1:1", Path(".")))
        self.assertTrue(FakeWatcher.stopped)


if __name__ == "__main__":
    unittest.main()
