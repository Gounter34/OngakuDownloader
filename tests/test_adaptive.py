import unittest
from unittest.mock import patch

from ongaku import adaptive
from ongaku import ytdlp_cli


FORMATS = [
    {"format_id": "139", "acodec": "mp4a.40.5", "vcodec": "none", "ext": "m4a", "tbr": 48.0},
    {"format_id": "140", "acodec": "mp4a.40.2", "vcodec": "none", "ext": "m4a", "tbr": 128.0},
    {"format_id": "249", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 50.0},
    {"format_id": "250", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 70.0},
    {"format_id": "251", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 160.0},
]


class AdaptiveQualityTests(unittest.TestCase):
    def test_closest_standard_bitrate(self):
        self.assertEqual(adaptive.closest_standard_bitrate(129.8), 128)
        self.assertEqual(adaptive.closest_standard_bitrate(256), 256)
        self.assertEqual(adaptive.closest_standard_bitrate(47.3), 48)
        self.assertEqual(adaptive.closest_standard_bitrate(0), 160)

    def test_output_bitrate_mapping_keeps_opus_quality_headroom(self):
        expected = {
            48: ("mp3", 80, "m4a", 64),
            96: ("mp3", 160, "m4a", 128),
            128: ("mp3", 192, "m4a", 160),
            160: ("mp3", 256, "m4a", 224),
            192: ("mp3", 320, "m4a", 256),
            256: ("mp3", 320, "m4a", 320),
        }
        for source, (_, mp3_kbps, _, m4a_kbps) in expected.items():
            with self.subTest(source=source):
                self.assertEqual(adaptive.output_bitrate_for(source, "mp3"), mp3_kbps)
                self.assertEqual(adaptive.output_bitrate_for(source, "m4a"), m4a_kbps)

    def test_max_always_downloads_best_opus_source_and_maps_output(self):
        for target_format, expected_kbps in (("mp3", 256), ("m4a", 224), ("opus", 160)):
            with self.subTest(target_format=target_format):
                chosen, kbps = adaptive.choose_audio_format(FORMATS, target_format, "max")
                self.assertEqual(chosen["format_id"], "251")
                self.assertEqual(kbps, expected_kbps)

    def test_max_falls_back_to_aac_when_no_opus_exists(self):
        only_aac = [fmt for fmt in FORMATS if fmt["acodec"] != "opus"]
        chosen, kbps = adaptive.choose_audio_format(only_aac, "mp3", "max")
        self.assertEqual(chosen["format_id"], "140")
        self.assertEqual(kbps, 192)

    def test_medium_and_low_pick_half_and_quarter_opus_sources(self):
        medium, medium_kbps = adaptive.choose_audio_format(FORMATS, "mp3", "medium")
        low, low_kbps = adaptive.choose_audio_format(FORMATS, "mp3", "low")
        self.assertEqual((medium["format_id"], medium_kbps), ("250", 112))
        self.assertEqual((low["format_id"], low_kbps), ("249", 80))
        medium_m4a, medium_m4a_kbps = adaptive.choose_audio_format(FORMATS, "m4a", "medium")
        low_m4a, low_m4a_kbps = adaptive.choose_audio_format(FORMATS, "m4a", "low")
        self.assertEqual((medium_m4a["format_id"], medium_m4a_kbps), ("250", 96))
        self.assertEqual((low_m4a["format_id"], low_m4a_kbps), ("249", 64))

    def test_five_tiers_use_ratios_and_exclude_top_rung(self):
        rich = [
            {"format_id": "249", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 48.0},
            {"format_id": "250", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 70.0},
            {"format_id": "251", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 106.0},
            {"format_id": "252", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 160.0},
            {"format_id": "253", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 256.0},
        ]
        expected = {
            "max": ("253", 320),
            "medium_high": ("252", 256),
            "medium": ("251", 160),
            "medium_low": ("251", 160),
            "low": ("250", 112),
        }
        for tier, (format_id, mp3_kbps) in expected.items():
            with self.subTest(tier=tier):
                chosen, kbps = adaptive.choose_audio_format(rich, "mp3", tier)
                self.assertEqual((chosen["format_id"], kbps), (format_id, mp3_kbps))
                if tier != "max":
                    self.assertNotEqual(chosen["format_id"], "253")

    def test_intermediate_tiers_do_not_reencode_opus_target(self):
        rich = [
            {"format_id": "251", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 106.0},
            {"format_id": "252", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 160.0},
        ]
        for tier in ("max", "medium_high", "medium", "medium_low", "low"):
            with self.subTest(tier=tier):
                chosen, kbps = adaptive.choose_audio_format(rich, "opus", tier)
                self.assertEqual(kbps, round(adaptive._bitrate(chosen)))

    def test_low_bitrate_only_song_is_not_forced_to_320(self):
        only_low = [{"format_id": "249", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 48.0}]
        chosen, kbps = adaptive.choose_audio_format(only_low, "mp3", "max")
        self.assertEqual(chosen["format_id"], "249")
        self.assertEqual(kbps, 80)

    def test_formats_with_video_are_ignored(self):
        mixed = FORMATS + [{"format_id": "18", "acodec": "mp4a", "vcodec": "avc1", "tbr": 500}]
        chosen, _ = adaptive.choose_audio_format(mixed, "mp3", "max")
        self.assertEqual(chosen["format_id"], "251")

    def test_adaptive_download_propagates_ytdlp_download_failure_retcode(self):
        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
                self._download_retcode = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=False, process=False):
                return {
                    "formats": [
                        {"format_id": "251", "acodec": "opus", "vcodec": "none", "ext": "webm", "tbr": 160.0}
                    ]
                }

            def process_ie_result(self, raw, download=True):
                self._download_retcode = 1

        ydl_opts = {"postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}]}
        with patch.object(adaptive.yt_dlp, "parse_options", return_value=(None, None, ["https://example.test/x"], ydl_opts)), \
                patch.object(adaptive.yt_dlp, "YoutubeDL", FakeYDL):
            code = adaptive.download_adaptive(["https://example.test/x"], "max")
        self.assertEqual(code, 1)

    def test_standard_fallback_does_not_reload_plugins_via_ytdlp_main(self):
        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def download(self, urls):
                return 1

        ydl_opts = {"quiet": True}
        with patch.object(adaptive.yt_dlp, "parse_options", return_value=(None, None, ["https://example.test/x"], ydl_opts)), \
                patch.object(adaptive.yt_dlp, "YoutubeDL", FakeYDL), \
                patch.object(adaptive.yt_dlp, "main") as main_mock:
            code = adaptive._run_standard(["https://example.test/x"])
        self.assertEqual(code, 1)
        main_mock.assert_not_called()

    def test_cli_strips_internal_flag_and_delegates_to_adaptive_download(self):
        with patch.object(adaptive, "download_adaptive", return_value=7) as downloader:
            code = ytdlp_cli.run_cli(["--ongaku-dynamic-quality=medium", "--ignore-config", "https://example.test/x"])
        self.assertEqual(code, 7)
        downloader.assert_called_once_with(["--ignore-config", "https://example.test/x"], "medium")


if __name__ == "__main__":
    unittest.main()
