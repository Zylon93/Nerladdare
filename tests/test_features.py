"""Tests for v2 features: playback (Range), clips, notifications, cleanup, access control."""
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app import ytdlp
from app.jobs import Job, JobQueue
from app.server import client_allowed, make_server, parse_range
from app.settings import Settings
from app.notify import build_notify_url


def wait_final(q, job_id, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        j = q.get(job_id)
        if j and j.status in ("klar", "fel"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


# ---------- clips ----------
class ClipTests(unittest.TestCase):
    def test_parse_time(self):
        self.assertEqual(ytdlp.parse_time("1:20"), 80)
        self.assertEqual(ytdlp.parse_time("1:02:03"), 3723)
        self.assertEqual(ytdlp.parse_time("45"), 45)
        self.assertEqual(ytdlp.parse_time(" 0:05.5 "), 5.5)
        self.assertEqual(ytdlp.parse_time("1.20"), 80)  # Android number pad has no colon
        for bad in ("", "abc", "1:2:3:4", "1:75", "-5"):
            with self.assertRaises(ValueError, msg=bad):
                ytdlp.parse_time(bad)

    def test_build_args_section(self):
        a = ytdlp.build_args("https://u", "best", "/d", None, section=(80, 105))
        self.assertEqual(a[a.index("--download-sections") + 1], "*80-105")
        self.assertIn("--force-keyframes-at-cuts", a)
        self.assertEqual(a[a.index("-o") + 1], "%(title).110B [%(id)s] 80-105s.%(ext)s")

    def test_build_args_no_section(self):
        self.assertNotIn("--download-sections", ytdlp.build_args("https://u", "best", "/d", None))

    def test_queue_passes_section_and_validates(self):
        d = tempfile.mkdtemp()
        seen = {}

        def dl(url, quality, outdir, cookies, on_progress, on_start=None, section=None):
            seen["section"] = section
            p = os.path.join(outdir, "x.mp4"); open(p, "w").close(); return p
        q = JobQueue(d, downloader=dl); q.start(); self.addCleanup(q.stop)
        j = wait_final(q, q.add("https://x", "best", start="1:20", end="1:45").id)
        self.assertEqual(seen["section"], (80, 105))
        self.assertEqual((j.section_start, j.section_end), (80, 105))
        with self.assertRaises(ValueError):
            q.add("https://x", "best", start="2:00", end="1:00")
        with self.assertRaises(ValueError):
            q.add("https://x", "best", start="", end="xx")
        # only start → from start to end of video
        j2 = wait_final(q, q.add("https://x", "best", start="30").id)
        self.assertEqual(seen["section"], (30, None))
        self.assertEqual(ytdlp.build_args("u", "best", "/d", None, section=(30, None))[
            ytdlp.build_args("u", "best", "/d", None, section=(30, None)).index("--download-sections") + 1], "*30-inf")


# ---------- settings + notify ----------
class SettingsTests(unittest.TestCase):
    def test_roundtrip_and_validation(self):
        d = tempfile.mkdtemp()
        s = Settings(d)
        self.assertEqual(s.get(), {"notify_url": "", "cleanup_days": 0})
        s.update({"notify_url": "https://webhook.homey.app/abc/nedladdare", "cleanup_days": 30})
        self.assertEqual(Settings(d).get()["cleanup_days"], 30)
        for bad in ({"notify_url": "ftp://x"}, {"cleanup_days": -1}, {"cleanup_days": "x"}, {"cleanup_days": 5000}):
            with self.assertRaises(ValueError, msg=bad):
                s.update(bad)
        s.update({"notify_url": ""})
        self.assertEqual(s.get()["notify_url"], "")

    def test_env_default_notify_url_and_override(self):
        d = tempfile.mkdtemp()
        s = Settings(d, default_notify_url="https://webhook.homey.app/x/nedladdare")
        self.assertEqual(s.get()["notify_url"], "https://webhook.homey.app/x/nedladdare")
        s.update({"notify_url": ""})  # user turned it off: stays off after restart
        self.assertEqual(Settings(d, default_notify_url="https://webhook.homey.app/x/nedladdare").get()["notify_url"], "")

    def test_corrupt_file_gives_defaults(self):
        d = tempfile.mkdtemp()
        open(os.path.join(d, ".settings.json"), "w").write("{nope")
        self.assertEqual(Settings(d).get()["cleanup_days"], 0)

    def test_build_notify_url_default_params(self):
        u = build_notify_url("https://webhook.homey.app/abc/nedladdare", "klar", "Min video & mer")
        p = urllib.parse.urlsplit(u)
        self.assertEqual(p.path, "/abc/nedladdare")
        self.assertEqual(urllib.parse.parse_qs(p.query), {"tag": ["Klar: Min video & mer"], "event": ["klar"]})

    def test_build_notify_url_placeholders_and_existing_query(self):
        u = build_notify_url("http://h/x?a=1&msg={text}", "fel", "Å/ö")
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["msg"], ["Misslyckades: Å/ö"])
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["a"], ["1"])


class Recorder(BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        Recorder.hits.append(self.path)
        self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()

    def log_message(self, *a):
        pass


class NotifyIntegration(unittest.TestCase):
    def test_queue_notifies_on_finish_and_failure(self):
        hook = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=hook.serve_forever, daemon=True).start()
        self.addCleanup(hook.shutdown)
        Recorder.hits = []
        d = tempfile.mkdtemp()
        s = Settings(d)
        s.update({"notify_url": f"http://127.0.0.1:{hook.server_address[1]}/hook"})

        def dl(url, *a, **kw):
            if url.endswith("bad"):
                raise ytdlp.DownloadError("nope")
            p = os.path.join(d, "v.mp4"); open(p, "w").close(); return p
        q = JobQueue(d, downloader=dl, settings=s); q.start(); self.addCleanup(q.stop)
        wait_final(q, q.add("https://x/ok", "best", title="Bra video").id)
        wait_final(q, q.add("https://x/bad", "best", title="Dålig").id)
        for _ in range(100):
            if len(Recorder.hits) >= 2:
                break
            time.sleep(0.02)
        qs = [urllib.parse.parse_qs(urllib.parse.urlsplit(h).query) for h in Recorder.hits]
        self.assertIn(["Klar: Bra video"], [x["tag"] for x in qs])
        self.assertIn(["Misslyckades: Dålig"], [x["tag"] for x in qs])

    def test_unreachable_hook_does_not_break_job(self):
        d = tempfile.mkdtemp()
        s = Settings(d)
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]
        s.update({"notify_url": f"http://127.0.0.1:{port}/dead"})

        def dl(*a, **kw):
            p = os.path.join(d, "v.mp4"); open(p, "w").close(); return p
        q = JobQueue(d, downloader=dl, settings=s); q.start(); self.addCleanup(q.stop)
        self.assertEqual(wait_final(q, q.add("https://x", "best").id).status, "klar")


# ---------- cleanup ----------
class CleanupTests(unittest.TestCase):
    def test_cleanup_removes_only_old_finished(self):
        d = tempfile.mkdtemp()
        q = JobQueue(d, downloader=lambda *a, **k: None)
        now = 1_000_000.0
        def add(jid, status, age_days, with_file=True):
            fp = ""
            if with_file:
                fp = os.path.join(d, jid + ".mp4"); open(fp, "w").close()
            q._jobs[jid] = Job(id=jid, url="u", quality="best", status=status, filepath=fp,
                               created=now - age_days * 86400, finished=now - age_days * 86400)
        add("a" * 10, "klar", 40)
        add("b" * 10, "klar", 5)
        add("c" * 10, "fel", 40, with_file=False)
        add("d" * 10, "laddar", 40, with_file=False)
        removed = q.cleanup(30, now=now)
        self.assertEqual(removed, 2)
        self.assertIsNone(q.get("a" * 10))
        self.assertFalse(os.path.exists(os.path.join(d, "a" * 10 + ".mp4")))
        self.assertIsNotNone(q.get("b" * 10))
        self.assertIsNone(q.get("c" * 10))  # old failures also go
        self.assertIsNotNone(q.get("d" * 10))
        self.assertEqual(q.cleanup(0, now=now), 0)  # 0 = off


# ---------- server: range, inline, access, settings ----------
class RangeParse(unittest.TestCase):
    def test_parse_range(self):
        self.assertEqual(parse_range("bytes=0-99", 1000), (0, 99))
        self.assertEqual(parse_range("bytes=500-", 1000), (500, 999))
        self.assertEqual(parse_range("bytes=-100", 1000), (900, 999))
        self.assertEqual(parse_range("bytes=0-5000", 1000), (0, 999))
        self.assertIsNone(parse_range(None, 1000))
        self.assertIsNone(parse_range("bytes=0-1,5-9", 1000))  # multi-range: send whole file
        self.assertEqual(parse_range("bytes=1000-", 1000), "invalid")
        self.assertEqual(parse_range("bytes=9-3", 1000), "invalid")
        self.assertEqual(parse_range("garbage", 1000), None)


class AccessTests(unittest.TestCase):
    def test_client_allowed(self):
        for ip in ("127.0.0.1", "::1", "100.101.102.103", "172.18.0.1", "::ffff:100.64.0.5", "fd7a:115c:a1e0::1"):
            self.assertTrue(client_allowed(ip, allow_lan=False), ip)
        for ip in ("192.168.86.20", "10.0.0.5", "8.8.8.8"):
            self.assertFalse(client_allowed(ip, allow_lan=False), ip)
        self.assertTrue(client_allowed("192.168.86.20", allow_lan=True))
        self.assertFalse(client_allowed("8.8.8.8", allow_lan=True))
        self.assertFalse(client_allowed("not-an-ip", allow_lan=False))


class ServerV2(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        static = tempfile.mkdtemp()
        open(os.path.join(static, "index.html"), "w").write("hej")
        self.data = bytes(range(256)) * 40  # 10240 bytes
        self.fname = "film.mp4"

        def dl(url, quality, outdir, cookies, on_progress, **kw):
            p = os.path.join(outdir, self.fname)
            open(p, "wb").write(self.data); return p
        self.settings = Settings(self.dir)
        self.q = JobQueue(self.dir, downloader=dl, settings=self.settings); self.q.start()
        self.srv = make_server(0, self.dir, static, self.q, probe_fn=lambda u, c: {},
                               version_fn=lambda: "1", settings=self.settings, allow_lan=False)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close(); self.q.stop()

    def req(self, method, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            resp = urllib.request.urlopen(r)
            return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def job(self, **extra):
        s, _, b = self.req("POST", "/api/jobs", {"url": "https://y/a", "quality": "best", **extra})
        self.assertEqual(s, 201, b)
        jid = json.loads(b)["id"]
        wait_final(self.q, jid)
        return jid

    def test_range_requests(self):
        jid = self.job()
        s, h, b = self.req("GET", f"/files/{jid}", headers={"Range": "bytes=100-199"})
        self.assertEqual(s, 206)
        self.assertEqual(b, self.data[100:200])
        self.assertEqual(h["Content-Range"], f"bytes 100-199/{len(self.data)}")
        self.assertEqual(h["Content-Length"], "100")
        s, h, b = self.req("GET", f"/files/{jid}", headers={"Range": "bytes=-10"})
        self.assertEqual(b, self.data[-10:])
        s, h, _ = self.req("GET", f"/files/{jid}", headers={"Range": "bytes=999999-"})
        self.assertEqual(s, 416)
        self.assertEqual(h["Content-Range"], f"bytes */{len(self.data)}")
        s, h, b = self.req("GET", f"/files/{jid}")
        self.assertEqual((s, h["Accept-Ranges"]), (200, "bytes"))

    def test_head_request(self):
        jid = self.job()
        s, h, b = self.req("HEAD", f"/files/{jid}")
        self.assertEqual((s, h["Content-Length"], b), (200, str(len(self.data)), b""))

    def test_inline_disposition(self):
        jid = self.job()
        _, h, _ = self.req("GET", f"/files/{jid}?inline=1")
        self.assertTrue(h["Content-Disposition"].startswith("inline"))
        self.assertEqual(h["Content-Type"], "video/mp4")
        _, h, _ = self.req("GET", f"/files/{jid}")
        self.assertTrue(h["Content-Disposition"].startswith("attachment"))

    def test_job_with_clip_via_api(self):
        jid = self.job(start="0:10", end="0:20")
        d = [j for j in json.loads(self.req("GET", "/api/jobs")[2]) if j["id"] == jid][0]
        self.assertEqual((d["section_start"], d["section_end"]), (10, 20))
        s, _, b = self.req("POST", "/api/jobs", {"url": "https://y/a", "quality": "best", "start": "5:00", "end": "1:00"})
        self.assertEqual(s, 400)
        self.assertIn("Slut", json.loads(b)["error"])

    def test_settings_api(self):
        s, _, b = self.req("GET", "/api/settings")
        self.assertEqual(json.loads(b), {"notify_url": "", "cleanup_days": 0})
        s, _, b = self.req("POST", "/api/settings", {"cleanup_days": 14})
        self.assertEqual((s, json.loads(b)["cleanup_days"]), (200, 14))
        self.assertEqual(self.req("POST", "/api/settings", {"cleanup_days": -3})[0], 400)
        self.assertEqual(self.req("POST", "/api/settings", raw=b"[1]")[0], 400)

    def test_notify_test_endpoint(self):
        self.assertEqual(self.req("POST", "/api/notify/test", {})[0], 400)  # no URL configured
        hook = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=hook.serve_forever, daemon=True).start()
        self.addCleanup(hook.shutdown)
        Recorder.hits = []
        self.req("POST", "/api/settings", {"notify_url": f"http://127.0.0.1:{hook.server_address[1]}/h"})
        self.assertEqual(self.req("POST", "/api/notify/test", {})[0], 204)
        for _ in range(100):
            if Recorder.hits:
                break
            time.sleep(0.02)
        self.assertIn("Testnotis", urllib.parse.unquote_plus(Recorder.hits[0]))

    def test_status_and_jobs_report_missing_disk(self):
        static = tempfile.mkdtemp()
        srv = make_server(0, self.dir, static, self.q, probe_fn=lambda u, c: {}, version_fn=lambda: "1",
                          settings=self.settings, disk_check=lambda: "USB-disken saknas")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        d = json.loads(urllib.request.urlopen(base + "/api/status").read())
        self.assertEqual(d["disk_problem"], "USB-disken saknas")
        d = json.loads(self.req("GET", "/api/status")[2])
        self.assertIsNone(d["disk_problem"])

    def test_notify_test_reports_real_error(self):
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]
        self.req("POST", "/api/settings", {"notify_url": f"http://127.0.0.1:{port}/dead"})
        s, _, b = self.req("POST", "/api/notify/test", {})
        self.assertEqual(s, 502)
        self.assertIn("Kunde inte nå", json.loads(b)["error"])

    def test_status_reports_space(self):
        d = json.loads(self.req("GET", "/api/status")[2])
        self.assertIn("total_bytes", d)
        self.assertIn("low_space", d)

    def test_bad_content_length_gives_400(self):
        s, _, _ = self.req("POST", "/api/probe", headers={"Content-Length": "abc"}, raw=b"")
        self.assertEqual(s, 400)

    def test_cookies_written_private(self):
        self.assertEqual(self.req("POST", "/api/cookies", raw=b"# Netscape\n")[0], 204)
        mode = os.stat(os.path.join(self.dir, ".cookies.txt")).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_lan_client_blocked(self):
        # simulate a LAN address by patching the checker on this server
        self.srv.allow_client = lambda ip: False
        s, _, b = self.req("GET", "/")
        self.assertEqual(s, 403)
        self.assertIn("Tailscale", b.decode())


if __name__ == "__main__":
    unittest.main()
