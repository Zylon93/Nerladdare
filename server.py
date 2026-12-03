"""HTTP server: static PWA + JSON API. Stdlib only."""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from .jobs import JobQueue
from .ytdlp import QUALITIES, DownloadError, extract_url, probe

log = logging.getLogger("nedladdare")

ID_RE = re.compile(r"^[0-9a-f]{10}$")
MAX_JSON = 64 * 1024
MAX_COOKIES = 2 * 1024 * 1024
CHUNK = 1024 * 1024

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


def _cached_version(binary: str = "yt-dlp") -> Callable[[], str]:
    cache = {"t": 0.0, "v": ""}

    def get() -> str:
        if time.time() - cache["t"] > 3600 or not cache["v"]:
            try:
                cache["v"] = subprocess.run([binary, "--version"], capture_output=True, text=True,
                                            timeout=10).stdout.strip() or "okänd"
            except (OSError, subprocess.TimeoutExpired):
                cache["v"] = "okänd"
            cache["t"] = time.time()
        return cache["v"]
    return get


def content_disposition(filename: str) -> str:
    ascii_name = filename.encode("ascii", "replace").decode().replace("?", "_")
    ascii_name = ascii_name.replace('"', "'").replace("\\", "_")
    quoted = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}"


def make_server(port: int, outdir: str, static_dir: str, queue: JobQueue,
                probe_fn: Callable = probe, version_fn: Callable[[], str] | None = None,
                host: str = "0.0.0.0") -> ThreadingHTTPServer:
    static_root = os.path.realpath(static_dir)
    cookies_path = os.path.join(outdir, ".cookies.txt")
    version = version_fn or _cached_version()

    class Handler(BaseHTTPRequestHandler):
        server_version = "Nedladdare"

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        # ---- helpers ----
        def send_json(self, status: int, obj) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_empty(self, status: int) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def err(self, status: int, msg: str) -> None:
            self.send_json(status, {"error": msg})

        def read_body(self, limit: int) -> bytes | None:
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                # drain (bounded) so the client sees our error instead of a broken pipe
                left = min(n, 32 * 1024 * 1024)
                while left > 0:
                    chunk = self.rfile.read(min(left, 65536))
                    if not chunk:
                        break
                    left -= len(chunk)
                if n > 32 * 1024 * 1024:
                    self.close_connection = True
                return None
            return self.rfile.read(n) if n else b""

        def read_json(self) -> dict | None:
            raw = self.read_body(MAX_JSON)
            if raw is None:
                return None
            try:
                d = json.loads(raw or b"{}")
            except ValueError:
                return None
            return d if isinstance(d, dict) else None

        def cookies(self) -> str | None:
            return cookies_path if os.path.exists(cookies_path) else None

        # ---- routing ----
        def do_GET(self):
            u = urllib.parse.urlsplit(self.path)
            path = u.path
            if path == "/share":
                return self.share(urllib.parse.parse_qs(u.query))
            if path == "/api/qualities":
                return self.send_json(200, [{"id": k, "label": v} for k, v in QUALITIES.items()])
            if path == "/api/jobs":
                return self.send_json(200, [j.to_dict() for j in queue.list()])
            if path == "/api/status":
                usage = shutil.disk_usage(outdir)
                return self.send_json(200, {"ytdlp_version": version(), "cookies": bool(self.cookies()),
                                            "free_bytes": usage.free})
            if path.startswith("/api/"):
                return self.err(404, "Finns inte")
            if path.startswith("/files/"):
                return self.serve_file(path[len("/files/"):])
            return self.serve_static(path)

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/probe":
                d = self.read_json()
                url = extract_url((d or {}).get("url"))
                if not url:
                    return self.err(400, "Ingen giltig länk")
                try:
                    return self.send_json(200, {**probe_fn(url, self.cookies()), "url": url})
                except DownloadError as e:
                    return self.err(400, str(e))
            if path == "/api/jobs":
                d = self.read_json()
                if d is None:
                    return self.err(400, "Felaktig förfrågan")
                url = extract_url(d.get("url"))
                if not url:
                    return self.err(400, "Ingen giltig länk")
                try:
                    job = queue.add(url, str(d.get("quality", "")), title=str(d.get("title") or ""),
                                    thumbnail=str(d.get("thumbnail") or ""))
                except ValueError:
                    return self.err(400, "Okänd kvalitet")
                return self.send_json(201, job.to_dict())
            if path == "/api/cookies":
                raw = self.read_body(MAX_COOKIES)
                if raw is None:
                    return self.err(413, "Filen är för stor")
                with open(cookies_path, "wb") as f:
                    f.write(raw)
                os.chmod(cookies_path, 0o600)
                return self.send_empty(204)
            return self.err(404, "Finns inte")

        def do_DELETE(self):
            path = urllib.parse.urlsplit(self.path).path
            if path.startswith("/api/jobs/"):
                jid = path[len("/api/jobs/"):]
                ok = ID_RE.match(jid) and queue.delete(jid)
                return self.send_empty(204) if ok else self.err(404, "Finns inte")
            if path == "/api/cookies":
                try:
                    os.remove(cookies_path)
                except FileNotFoundError:
                    pass
                return self.send_empty(204)
            return self.err(404, "Finns inte")

        # ---- handlers ----
        def share(self, qs: dict) -> None:
            url = None
            for key in ("url", "text", "title"):
                for v in qs.get(key, []):
                    url = url or extract_url(v)
            loc = "/?url=" + urllib.parse.quote(url, safe="") if url else "/?fel=ingen-lank"
            self.send_response(303)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def serve_file(self, jid: str) -> None:
            job = queue.get(jid) if ID_RE.match(jid) else None
            if not job or job.status != "klar" or not job.filepath:
                return self.err(404, "Finns inte")
            real = os.path.realpath(job.filepath)
            if not real.startswith(os.path.realpath(outdir) + os.sep) or not os.path.isfile(real):
                return self.err(404, "Finns inte")
            size = os.path.getsize(real)
            ctype = mimetypes.guess_type(real)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", content_disposition(os.path.basename(real)))
            self.end_headers()
            with open(real, "rb") as f:
                try:
                    shutil.copyfileobj(f, self.wfile, CHUNK)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def serve_static(self, path: str) -> None:
            rel = urllib.parse.unquote(path).lstrip("/") or "index.html"
            full = os.path.realpath(os.path.join(static_root, rel))
            if not full.startswith(static_root + os.sep) or not os.path.isfile(full):
                return self.err(404, "Finns inte")
            name = os.path.basename(full)
            ext = os.path.splitext(name)[1]
            ctype = "application/manifest+json" if name == "manifest.json" else \
                CONTENT_TYPES.get(ext, "application/octet-stream")
            with open(full, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if name == "sw.js":
                self.send_header("Service-Worker-Allowed", "/")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = int(os.environ.get("PORT", "8089"))
    outdir = os.environ.get("DOWNLOAD_DIR", "/downloads")
    static_dir = os.path.join(os.path.dirname(__file__), "static")
    q = JobQueue(outdir, cookies_path=os.path.join(outdir, ".cookies.txt"))
    q.start()
    srv = make_server(port, outdir, static_dir, q)
    log.info("Nedladdare lyssnar på port %d, sparar i %s", port, outdir)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        q.stop()


if __name__ == "__main__":
    main()
