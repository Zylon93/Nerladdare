"""Download job queue: one worker thread, persisted to <outdir>/.jobs.json."""
from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from typing import Callable

from . import notify
from .ytdlp import QUALITIES, DownloadError, download, parse_time

log = logging.getLogger("nedladdare.jobs")

FINAL = ("klar", "fel")


@dataclass
class Job:
    id: str
    url: str
    quality: str
    title: str = ""
    thumbnail: str = ""
    status: str = "köad"
    progress: float = 0.0
    error: str = ""
    filepath: str = ""
    created: float = field(default_factory=time.time)
    section_start: float | None = None
    section_end: float | None = None
    finished: float = 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["filename"] = os.path.basename(self.filepath) if self.filepath else ""
        try:
            d["size"] = os.path.getsize(self.filepath) if self.filepath else 0
        except OSError:
            d["size"] = 0
        d.pop("filepath")
        return d


class JobQueue:
    def __init__(self, outdir: str, downloader: Callable = download, cookies_path: str | None = None,
                 settings=None, disk_check: Callable[[], str | None] | None = None):
        self.outdir = outdir = os.path.abspath(outdir)
        self.tmpdir = os.path.join(outdir, ".tmp")
        self.downloader = downloader
        self.cookies_path = cookies_path
        self.settings = settings
        self.disk_check = disk_check or (lambda: None)
        self.state_path = os.path.join(outdir, ".jobs.json")
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._procs: dict[str, object] = {}
        self._jobs: dict[str, Job] = {}
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        os.makedirs(outdir, exist_ok=True)
        self._clear_tmp()
        self._load()

    def _clear_tmp(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # --- persistence -------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.warning("kunde inte läsa %s, börjar om", self.state_path)
            return
        names = {f.name for f in fields(Job)}
        changed = False
        for item in raw if isinstance(raw, list) else []:
            try:
                job = Job(**{k: v for k, v in item.items() if k in names})
            except TypeError:
                continue
            if job.status == "klar" and not (job.filepath and os.path.exists(job.filepath)):
                changed = True
                continue
            if job.status not in FINAL:
                job.status, job.error = "fel", "Avbruten vid omstart"
                changed = True
            self._jobs[job.id] = job
        if changed:
            self._save()

    def _save(self) -> None:
        with self._save_lock:  # serialise snapshot+write+replace so saves can't interleave
            with self._lock:
                data = [asdict(j) for j in self._jobs.values()]
            tmp = self.state_path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(tmp, self.state_path)
            except OSError:
                log.exception("kunde inte spara jobb")

    # --- public API --------------------------------------------------
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, name="downloader", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._q.put(None)
        if self._thread:
            self._thread.join(timeout=2)

    def add(self, url: str, quality: str, title: str = "", thumbnail: str = "",
            start: str | None = None, end: str | None = None) -> Job:
        if quality not in QUALITIES:
            raise ValueError(f"okänd kvalitet: {quality}")
        problem = self.disk_check()
        if problem:
            raise ValueError(problem)
        s_start, s_end = _section(start, end)
        job = Job(id=uuid.uuid4().hex[:10], url=url, quality=quality, title=title or url,
                  thumbnail=thumbnail, section_start=s_start, section_end=s_end)
        with self._lock:
            self._jobs[job.id] = job
        self._save()
        self._q.put(job.id)
        return job

    def list(self) -> list[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def delete(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.pop(job_id, None)
            proc = self._procs.get(job_id)
        if job is None:
            return False
        if proc is not None:
            try:
                proc.terminate()  # stop a running yt-dlp; the worker cleans up
            except OSError:
                pass
        if job.filepath:
            try:
                os.remove(job.filepath)
            except OSError:
                pass
        self._save()
        return True

    def cleanup(self, days: int, now: float | None = None) -> int:
        """Remove finished/failed jobs (and their files) older than `days`. 0 = off."""
        if days <= 0:
            return 0
        limit = (now or time.time()) - days * 86400
        with self._lock:
            old = [j.id for j in self._jobs.values()
                   if j.status in FINAL and (j.finished or j.created) < limit]
        for jid in old:
            self.delete(jid)
        if old:
            log.info("städade bort %d gamla nedladdningar", len(old))
        return len(old)

    # --- worker ------------------------------------------------------
    def _cookies(self) -> str | None:
        p = self.cookies_path
        return p if p and os.path.exists(p) else None

    def _worker(self) -> None:
        while not self._stop.is_set():
            job_id = self._q.get()
            if job_id is None:
                break
            job = self.get(job_id)
            if job is None or job.status != "köad":  # deleted while queued
                continue
            problem = self.disk_check()
            if problem:
                job.status, job.error, job.finished = "fel", problem, time.time()
                self._save()
                continue
            job.status = "laddar"
            self._save()
            last = [0.0]

            def on_progress(p: float, job=job) -> None:
                job.progress = p
                if p - last[0] >= 5 or p >= 100:
                    last[0] = p
                    self._save()
            def on_start(proc, job_id=job.id) -> None:
                with self._lock:
                    self._procs[job_id] = proc
            kw = {"on_start": on_start}
            if job.section_start is not None:
                kw["section"] = (job.section_start, job.section_end)
            try:
                path = self.downloader(job.url, job.quality, self.outdir, self._cookies(), on_progress, **kw)
                job.filepath, job.progress, job.status = path, 100.0, "klar"
            except DownloadError as e:
                job.status, job.error = "fel", str(e)
            except Exception as e:  # never let the worker die
                log.exception("oväntat fel")
                job.status, job.error = "fel", f"Oväntat fel: {e}"
            with self._lock:
                self._procs.pop(job.id, None)
            job.finished = time.time()
            self._clear_tmp()  # only one job runs at a time, so leftovers are safe to remove
            if self.get(job.id) is None:  # deleted during download: clean up, no notification
                if job.filepath:
                    try:
                        os.remove(job.filepath)
                    except OSError:
                        pass
                continue
            if self.settings is not None:
                notify.send(self.settings.get().get("notify_url", ""), job.status, job.title or job.url)
            self._save()


def _section(start: str | None, end: str | None) -> tuple[float | None, float | None]:
    start = (start or "").strip() if isinstance(start, str) or start is None else str(start)
    end = (end or "").strip() if isinstance(end, str) or end is None else str(end)
    if not start and not end:
        return None, None
    try:
        s = parse_time(start) if start else 0
    except ValueError:
        raise ValueError("Ogiltig starttid – skriv t.ex. 1:20")
    try:
        e = parse_time(end) if end else None
    except ValueError:
        raise ValueError("Ogiltig sluttid – skriv t.ex. 1:45")
    if e is not None and e <= s:
        raise ValueError("Slut måste vara efter start")
    return s, e
