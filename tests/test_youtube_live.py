"""Prueba real contra YouTube (no se ejecuta en la suite normal).

Uso local:  $env:ONGAKU_LIVE_TESTS='1'; .venv\\Scripts\\python.exe -m unittest discover -s tests -p "test_youtube_live.py" -v
Detecta roturas de yt-dlp / proveedor de PO tokens sin descargar el vídeo.
"""
import os
import unittest

import app as music_app

LIVE = os.environ.get("ONGAKU_LIVE_TESTS") == "1"


@unittest.skipUnless(LIVE, "Define ONGAKU_LIVE_TESTS=1 para ejecutar la prueba real contra YouTube")
class YouTubeLiveTests(unittest.TestCase):
    # "Me at the zoo" (19 s, público y estable desde 2005).
    SAMPLE_VIDEO = "https://www.youtube.com/watch?v=jNQXAC9IVRw"

    @classmethod
    def tearDownClass(cls):
        music_app.core.stop_pot_provider()

    def test_preflight_returns_an_audio_url_for_a_public_video(self):
        song = {"id": "jNQXAC9IVRw", "index": 1, "title": "Me at the zoo", "url": self.SAMPLE_VIDEO}
        ok, detail = music_app.ytdlp.preflight_download({"format": "opus"}, song)
        self.assertTrue(ok, detail)


if __name__ == "__main__":
    unittest.main()
