"""HTTP server: static PWA + JSON API. Stdlib only."""
from __future__ import annotations

import ipaddress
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

from . import notify
from .disk import disk_problem
from .jobs import JobQueue
from .settings import Settings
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


# Tailscale (100.64.0.0/10, fd7a:115c:a1e0::/48), this machine, and Docker's own bridge networks
# (which is how `tailscale serve` on the host reaches the container).
_ALWAYS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48", "172.16.0.0/12")]
_LAN = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "192.168.0.0/16", "fe80::/10", "fc00::/7")]

BLOCKED_PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">
<body style="font:16px system-ui;background:#141218;color:#e6e1e5;padding:24px;max-width:520px;margin:auto">
<h2>Öppna Nedladdare via Tailscale</h2>
<p>Av säkerhetsskäl svarar appen bara via Tailscale-adressen, t.ex.
<b>https://hemmet.&lt;ditt-tailnet&gt;.ts.net:8089</b>.</p>
<p style="color:#cac4d0">Vill du ändå nå den från hemnätverket? Sätt <code>ALLOW_LAN=1</code> i compose.yml.</p>"""


def client_allowed(ip: str, allow_lan: bool) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    nets = _ALWAYS + (_LAN if allow_lan else [])
    return any(addr in n for n in nets if n.version == addr.version)


def parse_range(header: str | None, size: int):
    """Return (start, end) inclusive, None for 'send whole file', or 'invalid' for 416."""
    if not header or not header.startswith("bytes=") or "," in header:
        return None
    spec = header[6:].strip()
    m = re.fullmatch(r"(\d*)-(\d*)", spec)
    if not m or (not m.group(1) and not m.group(2)):
        return None
    if not m.group(1):  # suffix: last N bytes
        n = int(m.group(2))
        if n == 0:
            return "invalid"
        return max(0, size - n), size - 1
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else size - 1
    if start >= size or end < start:
        return "invalid"
    return start, min(end, size - 1)


def content_disposition(filename: str, inline: bool = False) -> str:
    ascii_name = filename.encode("ascii", "replace").decode().replace("?", "_")
    ascii_name = ascii_name.replace('"', "'").replace("\\", "_")
    quoted = urllib.parse.quote(filename, safe="")
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}"


def make_server(port: int, outdir: str, static_dir: str, queue: JobQueue,
                probe_fn: Callable = probe, version_fn: Callable[[], str] | None = None,
                host: str = "0.0.0.0", settings: Settings | None = None,
                allow_lan: bool = True,
                disk_check: Callable[[], str | None] | None = None) -> ThreadingHTTPServer:
    static_root = os.path.realpath(static_dir)
    cookies_path = os.path.join(outdir, ".cookies.txt")
    version = version_fn or _cached_version()
    settings = settings or Settings(outdir)
    disk_check = disk_check or (lambda: None)

    class Handler(BaseHTTPRequestHandler):
        server_version = "Nedladdare"

        def log_message(self, fmt, *args):
            if getattr(self, "path", "").startswith("/api/jobs") and getattr(self, "command", "") == "GET":
                log.debug("%s %s", self.address_string(), fmt % args)  # 1-second polling, keep logs quiet
            else:
                log.info("%s %s", self.address_string(), fmt % args)

        def parse_request(self):
            if not super().parse_request():
                return False
            if not self.server.allow_client(self.client_address[0]):
                body = BLOCKED_PAGE.encode()
                self.send_response(403)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                self.close_connection = True
                return False
            return True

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
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0:
                self.close_connection = True
                return None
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
                low = usage.free < 5 * 1024**3 or usage.free < usage.total * 0.05
                return self.send_json(200, {"ytdlp_version": version(), "cookies": bool(self.cookies()),
                                            "free_bytes": usage.free, "total_bytes": usage.total,
                                            "low_space": low, "disk_problem": disk_check()})
            if path == "/api/settings":
                return self.send_json(200, settings.get())
            if path.startswith("/api/"):
                return self.err(404, "Finns inte")
            if path.startswith("/files/"):
                inline = urllib.parse.parse_qs(u.query).get("inline") == ["1"]
                return self.serve_file(path[len("/files/"):], inline)
            return self.serve_static(path)

        def do_HEAD(self):
            u = urllib.parse.urlsplit(self.path)
            if u.path.startswith("/files/"):
                return self.serve_file(u.path[len("/files/"):], False, head=True)
            return self.err(405, "Inte tillåtet")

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
                if str(d.get("quality", "")) not in QUALITIES:
                    return self.err(400, "Okänd kvalitet")
                try:
                    job = queue.add(url, str(d.get("quality", "")), title=str(d.get("title") or ""),
                                    thumbnail=str(d.get("thumbnail") or ""),
                                    start=str(d.get("start") or ""), end=str(d.get("end") or ""))
                except ValueError as e:
                    return self.err(400, str(e))
                return self.send_json(201, job.to_dict())
            if path == "/api/settings":
                d = self.read_json()
                if d is None:
                    return self.err(400, "Felaktig förfrågan")
                try:
                    return self.send_json(200, settings.update(d))
                except ValueError as e:
                    return self.err(400, str(e))
            if path == "/api/notify/test":
                self.read_body(MAX_JSON)
                url = settings.get().get("notify_url", "")
                if not url:
                    return self.err(400, "Ingen notisadress inlagd")
                problem = notify.send_now(url, "klar", "Testnotis från Nedladdare")
                if problem:
                    log.warning("testnotis misslyckades: %s", problem)
                    return self.err(502, problem)
                return self.send_empty(204)
            if path == "/api/cookies":
                raw = self.read_body(MAX_COOKIES)
                if raw is None:
                    return self.err(413, "Filen är för stor")
                fd = os.open(cookies_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                os.chmod(cookies_path, 0o600)  # also fixes files created by older versions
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

        def serve_file(self, jid: str, inline: bool = False, head: bool = False) -> None:
            job = queue.get(jid) if ID_RE.match(jid) else None
            if not job or job.status != "klar" or not job.filepath:
                return self.err(404, "Finns inte")
            real = os.path.realpath(job.filepath)
            if not real.startswith(os.path.realpath(outdir) + os.sep) or not os.path.isfile(real):
                return self.err(404, "Finns inte")
            size = os.path.getsize(real)
            ctype = mimetypes.guess_type(real)[0] or "application/octet-stream"
            rng = parse_range(self.headers.get("Range"), size)
            if rng == "invalid":
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = rng if rng else (0, size - 1)
            length = max(0, end - start + 1)
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if rng:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Disposition", content_disposition(os.path.basename(real), inline))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            if head:
                return
            with open(real, "rb") as f:
                f.seek(start)
                left = length
                try:
                    while left > 0:
                        chunk = f.read(min(CHUNK, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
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
    srv.allow_client = lambda ip: client_allowed(ip, allow_lan)
    return srv


def _cleanup_loop(queue: JobQueue, settings: Settings) -> None:
    while True:
        try:
            queue.cleanup(settings.get().get("cleanup_days", 0))
        except Exception:
            log.exception("städning misslyckades")
        time.sleep(3600)


def main() -> None:
    import threading
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = int(os.environ.get("PORT", "8089"))
    outdir = os.environ.get("DOWNLOAD_DIR", "/downloads")
    allow_lan = os.environ.get("ALLOW_LAN", "0").strip().lower() in ("1", "true", "yes", "ja")
    static_dir = os.path.join(os.path.dirname(__file__), "static")
    settings = Settings(outdir, default_notify_url=os.environ.get("NOTIFY_URL", ""))
    usb = os.environ.get("USB_DISK", "0").strip().lower() in ("1", "true", "yes", "ja")
    check = lambda: disk_problem(outdir, usb)  # noqa: E731
    if check():
        log.error(check())
    q = JobQueue(outdir, cookies_path=os.path.join(outdir, ".cookies.txt"), settings=settings,
                 disk_check=check)
    q.start()
    threading.Thread(target=_cleanup_loop, args=(q, settings), name="cleanup", daemon=True).start()
    srv = make_server(port, outdir, static_dir, q, settings=settings, allow_lan=allow_lan,
                      disk_check=check)
    log.info("Nedladdare lyssnar på port %d, sparar i %s (hemnätverk %s)", port, outdir,
             "tillåtet" if allow_lan else "blockerat, bara Tailscale")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        q.stop()


if __name__ == "__main__":
    main()
