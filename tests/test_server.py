import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

from app.jobs import JobQueue
from app.server import make_server
from app.ytdlp import DownloadError

STATIC = os.path.join(os.path.dirname(__file__), "..", "app", "static")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.static = tempfile.mkdtemp()
        for name, body in (("index.html", "<h1>hej</h1>"), ("manifest.json", "{}"), ("sw.js", "//")):
            with open(os.path.join(self.static, name), "w") as f:
                f.write(body)
        self.fname = "Testvideo [abc].mp4"

        def dl(url, quality, outdir, cookies, on_progress, **kw):
            self.cookies_seen = cookies
            p = os.path.join(outdir, self.fname)
            with open(p, "wb") as f:
                f.write(b"0123456789")
            return p
        self.queue = JobQueue(self.dir, downloader=dl, cookies_path=os.path.join(self.dir, ".cookies.txt"))
        self.queue.start()

        def probe(url, cookies):
            if "bad" in url:
                raise DownloadError("Unsupported URL")
            return {"title": "T", "thumbnail": "", "duration": 5, "site": "Youtube"}
        self.srv = make_server(0, self.dir, self.static, self.queue, probe_fn=probe,
                               version_fn=lambda: "2099.01.01")
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.queue.stop()

    def req(self, method, path, body=None, raw=None, follow=True):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(self.base + path, data=data, method=method)
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(NoRedirect)
        try:
            resp = opener.open(r)
            return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def jbody(self, b):
        return json.loads(b)

    def finished_job(self):
        s, _, b = self.req("POST", "/api/jobs", {"url": "https://y/abc", "quality": "best"})
        self.assertEqual(s, 201)
        jid = self.jbody(b)["id"]
        for _ in range(100):
            if self.queue.get(jid).status == "klar":
                return jid
            time.sleep(0.02)
        self.fail("not finished")

    def test_static_index_and_manifest(self):
        s, h, b = self.req("GET", "/")
        self.assertEqual((s, b), (200, b"<h1>hej</h1>"))
        self.assertIn("text/html", h["Content-Type"])
        s, h, _ = self.req("GET", "/manifest.json")
        self.assertEqual(h["Content-Type"], "application/manifest+json")
        s, h, _ = self.req("GET", "/sw.js")
        self.assertEqual(h["Service-Worker-Allowed"], "/")
        self.assertEqual(self.req("GET", "/nope.css")[0], 404)

    def test_static_rejects_traversal(self):
        self.assertEqual(self.req("GET", "/../jobs.py")[0], 404)
        self.assertEqual(self.req("GET", "/%2e%2e/%2e%2e/etc/passwd")[0], 404)

    def test_share_url_param(self):
        s, h, _ = self.req("GET", "/share?url=https%3A%2F%2Fyoutu.be%2Fx", follow=False)
        self.assertEqual(s, 303)
        self.assertEqual(h["Location"], "/?url=https%3A%2F%2Fyoutu.be%2Fx")

    def test_share_text_only(self):
        q = urllib.parse.urlencode({"text": "Titta https://vm.tiktok.com/Z/"})
        s, h, _ = self.req("GET", "/share?" + q, follow=False)
        self.assertEqual(h["Location"], "/?url=https%3A%2F%2Fvm.tiktok.com%2FZ%2F")

    def test_share_no_link(self):
        s, h, _ = self.req("GET", "/share?text=hej", follow=False)
        self.assertEqual(h["Location"], "/?fel=ingen-lank")

    def test_qualities(self):
        s, _, b = self.req("GET", "/api/qualities")
        self.assertEqual([q["id"] for q in self.jbody(b)], ["best", "1080", "720", "audio"])
        self.assertEqual(self.jbody(b)[3]["label"], "Bara ljud (mp3)")

    def test_probe(self):
        s, _, b = self.req("POST", "/api/probe", {"url": "https://ok"})
        self.assertEqual((s, self.jbody(b)["title"]), (200, "T"))
        s, _, b = self.req("POST", "/api/probe", {"url": "https://bad"})
        self.assertEqual((s, self.jbody(b)["error"]), (400, "Unsupported URL"))
        self.assertEqual(self.req("POST", "/api/probe", {})[0], 400)
        self.assertEqual(self.req("POST", "/api/probe", raw=b"{bad")[0], 400)

    def test_probe_extracts_url_from_text(self):
        s, _, b = self.req("POST", "/api/probe", {"url": "kolla https://ok/x"})
        self.assertEqual(s, 200)

    def test_jobs_create_list_delete(self):
        self.assertEqual(self.req("POST", "/api/jobs", {"url": "https://y", "quality": "8k"})[0], 400)
        self.assertEqual(self.req("POST", "/api/jobs", {"quality": "best"})[0], 400)
        jid = self.finished_job()
        s, _, b = self.req("GET", "/api/jobs")
        items = self.jbody(b)
        self.assertEqual(items[0]["id"], jid)
        self.assertEqual(items[0]["filename"], self.fname)
        self.assertNotIn("filepath", items[0])
        self.assertEqual(self.req("DELETE", f"/api/jobs/{jid}")[0], 204)
        self.assertEqual(self.req("DELETE", f"/api/jobs/{jid}")[0], 404)

    def test_files_download(self):
        jid = self.finished_job()
        s, h, b = self.req("GET", f"/files/{jid}")
        self.assertEqual((s, b), (200, b"0123456789"))
        self.assertEqual(h["Content-Length"], "10")
        self.assertIn("attachment", h["Content-Disposition"])

    def test_download_header_unicode(self):
        self.fname = 'Ö 🎵 "x".mp4'
        jid = self.finished_job()
        s, h, _ = self.req("GET", f"/files/{jid}")
        self.assertEqual(s, 200)
        cd = h["Content-Disposition"]
        star = cd.split("filename*=UTF-8''", 1)[1]
        self.assertEqual(urllib.parse.unquote(star), self.fname)
        cd.encode("latin-1")  # header itself must be plain ASCII/latin-1
        ascii_part = cd.split('filename="', 1)[1].split('"', 1)[0]
        self.assertNotIn('"', ascii_part)

    def test_files_rejects_traversal(self):
        for p in ("/files/../../etc/passwd", "/files/%2e%2e%2fx", "/files/0123456789", "/files/"):
            self.assertEqual(self.req("GET", p)[0], 404, p)

    def test_cookies(self):
        self.assertEqual(self.req("POST", "/api/cookies", raw=b"# Netscape HTTP Cookie File\n")[0], 204)
        self.assertTrue(os.path.exists(os.path.join(self.dir, ".cookies.txt")))
        self.assertTrue(self.jbody(self.req("GET", "/api/status")[2])["cookies"])
        self.finished_job()
        self.assertEqual(self.cookies_seen, os.path.join(self.dir, ".cookies.txt"))
        self.assertEqual(self.req("DELETE", "/api/cookies")[0], 204)
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".cookies.txt")))
        self.assertEqual(self.req("POST", "/api/cookies", raw=b"x" * (2 * 1024 * 1024 + 1))[0], 413)

    def test_status(self):
        d = self.jbody(self.req("GET", "/api/status")[2])
        self.assertEqual(d["ytdlp_version"], "2099.01.01")
        self.assertFalse(d["cookies"])
        self.assertGreater(d["free_bytes"], 0)

    def test_unknown_api(self):
        self.assertEqual(self.req("GET", "/api/nope")[0], 404)


if __name__ == "__main__":
    unittest.main()
