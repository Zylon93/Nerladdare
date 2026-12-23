"""Thin wrapper around the yt-dlp command line tool."""
from __future__ import annotations

import json
import re
import subprocess
import threading
from typing import Callable, Sequence

QUALITIES: dict[str, str] = {
    "best": "Bästa",
    "1080": "1080p",
    "720": "720p",
    "audio": "Bara ljud (mp3)",
}

_FORMATS = {
    "best": "bv*+ba/b",
    "1080": "bv*[height<=1080]+ba/b[height<=1080]",
    "720": "bv*[height<=720]+ba/b[height<=720]",
}

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


class DownloadError(Exception):
    pass


def extract_url(text: str | None) -> str | None:
    if not text:
        return None
    m = _URL_RE.search(text)
    if not m:
        return None
    return m.group(0).rstrip(".,;:!?)]}")


def parse_time(text: str) -> float:
    """'1:20' -> 80, '1:02:03' -> 3723, '45' -> 45. Accepts '.' as separator (phone keypads)."""
    t = (text or "").strip()
    if not t:
        raise ValueError("tom tid")
    if ":" not in t and t.count(".") == 1 and len(t.split(".")[1]) == 2 and not t.startswith("0."):
        t = t.replace(".", ":")  # "1.20" typed on a number pad means 1:20
    parts = t.split(":")
    if len(parts) > 3:
        raise ValueError(f"ogiltig tid: {text}")
    try:
        nums = [float(x) for x in parts]
    except ValueError:
        raise ValueError(f"ogiltig tid: {text}")
    if any(n < 0 for n in nums) or any(n >= 60 for n in nums[1:]):
        raise ValueError(f"ogiltig tid: {text}")
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return int(total) if total == int(total) else total


def _fmt(sec: float) -> str:
    return str(int(sec)) if sec == int(sec) else f"{sec:g}"


def _argv(binary: str | Sequence[str]) -> list[str]:
    return [binary] if isinstance(binary, str) else list(binary)


def _common(cookies: str | None) -> list[str]:
    args = ["--no-playlist", "--no-warnings"]
    if cookies:
        args += ["--cookies", cookies]
    return args


def build_args(url: str, quality: str, outdir: str, cookies: str | None,
               section: tuple[float, float | None] | None = None) -> list[str]:
    if quality not in QUALITIES:
        raise ValueError(f"okänd kvalitet: {quality}")
    outdir = outdir.rstrip("/") or "/"
    args = _common(cookies) + [
        "--newline",
        "--no-simulate",
        "--progress",  # --print implies --quiet, which would otherwise hide progress
        "--match-filter", "!is_live",
        "--windows-filenames",
        "-P", f"home:{outdir}",
        "-P", f"temp:{outdir}/.tmp",
        "-o", _template(section),
        "--progress-template", "download:PROG %(progress._percent_str)s",
        "--print", "after_move:filepath",
    ]
    if section:
        start, end = section
        args += ["--download-sections", f"*{_fmt(start)}-{_fmt(end) if end is not None else 'inf'}",
                 "--force-keyframes-at-cuts"]
    if quality == "audio":
        args += ["-x", "--audio-format", "mp3"]
    else:
        args += ["-f", _FORMATS[quality], "--merge-output-format", "mp4"]
    return args + [url]


def _template(section) -> str:
    if not section:
        return "%(title).120B [%(id)s].%(ext)s"
    start, end = section
    tag = f"{_fmt(start)}-{_fmt(end)}s" if end is not None else f"fran-{_fmt(start)}s"
    return f"%(title).110B [%(id)s] {tag}.%(ext)s"


def _error_from(stderr: str, code: int) -> DownloadError:
    lines = [l for l in stderr.splitlines() if l.startswith("ERROR:")]
    if lines:
        return DownloadError(lines[-1][len("ERROR:"):].strip())
    tail = stderr.strip().splitlines()[-1:] or [f"yt-dlp avslutades med kod {code}"]
    return DownloadError(tail[0])


def probe(url: str, cookies: str | None, binary: str | Sequence[str] = "yt-dlp") -> dict:
    cmd = _argv(binary) + _common(cookies) + ["-J", url]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise DownloadError("Tog för lång tid att hämta info")
    if res.returncode != 0:
        raise _error_from(res.stderr, res.returncode)
    try:
        info = json.loads(res.stdout)
    except json.JSONDecodeError:
        raise DownloadError("Kunde inte läsa svaret från yt-dlp")
    return {
        "title": info.get("title") or "",
        "thumbnail": info.get("thumbnail") or "",
        "duration": info.get("duration"),
        "site": info.get("extractor_key") or info.get("extractor") or "",
    }


def download(url: str, quality: str, outdir: str, cookies: str | None,
             on_progress: Callable[[float], None],
             binary: str | Sequence[str] = "yt-dlp",
             on_start: Callable[[subprocess.Popen], None] | None = None,
             section: tuple[float, float | None] | None = None) -> str:
    cmd = _argv(binary) + build_args(url, quality, outdir, cookies, section)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    if on_start:
        on_start(proc)
    err_chunks: list[str] = []
    t = threading.Thread(target=lambda: err_chunks.append(proc.stderr.read()), daemon=True)
    t.start()
    filepath = ""
    for line in proc.stdout:
        line = line.rstrip("\r\n")
        if line.startswith("PROG "):
            try:
                on_progress(float(line[5:].strip().rstrip("%")))
            except ValueError:
                pass
        elif line.strip() and not line.startswith("["):
            filepath = line.strip()  # after_move:filepath is printed last
    code = proc.wait()
    t.join()
    if code != 0:
        raise _error_from("".join(err_chunks), code)
    if not filepath:
        raise DownloadError("Ingen fil skapades (livesändningar och spellistor stöds inte)")
    return filepath
