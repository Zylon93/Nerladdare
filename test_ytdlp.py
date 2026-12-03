import os
import sys
import tempfile
import unittest

from app import ytdlp

FAKE = [sys.executable, os.path.join(os.path.dirname(__file__), "fake_ytdlp.py")]


class ExtractUrl(unittest.TestCase):
    def test_extract_url_from_share_text(self):
        self.assertEqual(ytdlp.extract_url("Kolla! https://youtu.be/abc?si=x  "), "https://youtu.be/abc?si=x")
        self.assertIsNone(ytdlp.extract_url("ingen länk"))
        self.assertIsNone(ytdlp.extract_url(""))
        self.assertIsNone(ytdlp.extract_url(None))

    def test_extract_url_strips_trailing_punctuation(self):
        self.assertEqual(ytdlp.extract_url("se (https://x.com/a)."), "https://x.com/a")


class BuildArgs(unittest.TestCase):
    def test_build_args_best(self):
        a = ytdlp.build_args("https://u", "best", "/d", None)
        self.assertEqual(a[a.index("-f") + 1], "bv*+ba/b")
        self.assertEqual(a[a.index("--merge-output-format") + 1], "mp4")
        self.assertIn("--no-playlist", a)
        self.assertIn("--newline", a)
        self.assertEqual(a[-1], "https://u")

    def test_build_args_1080_720(self):
        for h in ("1080", "720"):
            a = ytdlp.build_args("https://u", h, "/d", None)
            self.assertEqual(a[a.index("-f") + 1], f"bv*[height<={h}]+ba/b[height<={h}]")

    def test_build_args_audio(self):
        a = ytdlp.build_args("https://u", "audio", "/d", None)
        self.assertIn("-x", a)
        self.assertEqual(a[a.index("--audio-format") + 1], "mp3")
        self.assertNotIn("-f", a)

    def test_build_args_cookies(self):
        a = ytdlp.build_args("https://u", "best", "/d", "/d/.cookies.txt")
        self.assertEqual(a[a.index("--cookies") + 1], "/d/.cookies.txt")
        self.assertNotIn("--cookies", ytdlp.build_args("https://u", "best", "/d", None))

    def test_build_args_progress_forced(self):
        # --print implies --quiet, which silences progress unless --progress is given
        self.assertIn("--progress", ytdlp.build_args("https://u", "best", "/d", None))

    def test_build_args_rejects_live(self):
        a = ytdlp.build_args("https://u", "720", "/d", None)
        self.assertEqual(a[a.index("--match-filter") + 1], "!is_live")

    def test_build_args_unknown_quality(self):
        with self.assertRaises(ValueError):
            ytdlp.build_args("https://u", "4k", "/d", None)

    def test_output_template_limits_title(self):
        a = ytdlp.build_args("https://u", "best", "/d", None)
        self.assertEqual(a[a.index("-o") + 1], "%(title).120B [%(id)s].%(ext)s")
        ps = [a[i + 1] for i, x in enumerate(a) if x == "-P"]
        self.assertEqual(ps, ["home:/d", "temp:/d/.tmp"])
        self.assertIn("--windows-filenames", a)
        self.assertNotIn("--restrict-filenames", a)


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["FAKE_OUTDIR"] = self.tmp
        os.environ["FAKE_MODE"] = "ok"

    def test_download_reports_progress_and_path(self):
        seen = []
        path = ytdlp.download("https://u", "best", self.tmp, None, seen.append, binary=FAKE)
        self.assertEqual(seen, [10.0, 55.5, 100.0])
        self.assertEqual(path, os.path.join(self.tmp, "Testvideo [abc].mp4"))
        self.assertTrue(os.path.exists(path))

    def test_download_on_start_gets_process(self):
        procs = []
        ytdlp.download("https://u", "best", self.tmp, None, lambda p: None, binary=FAKE, on_start=procs.append)
        self.assertEqual(len(procs), 1)
        self.assertTrue(hasattr(procs[0], "terminate"))

    def test_download_error_message(self):
        os.environ["FAKE_MODE"] = "fail"
        with self.assertRaises(ytdlp.DownloadError) as cm:
            ytdlp.download("https://u", "best", self.tmp, None, lambda p: None, binary=FAKE)
        self.assertEqual(str(cm.exception), "[generic] Unsupported URL: x")

    def test_probe(self):
        info = ytdlp.probe("https://u", None, binary=FAKE)
        self.assertEqual(info, {"title": "Testvideo", "thumbnail": "https://example.com/t.jpg",
                                "duration": 125, "site": "Youtube"})

    def test_probe_error(self):
        os.environ["FAKE_MODE"] = "fail"
        with self.assertRaises(ytdlp.DownloadError):
            ytdlp.probe("https://u", None, binary=FAKE)


if __name__ == "__main__":
    unittest.main()
