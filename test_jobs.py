import json
import os
import tempfile
import threading
import time
import unittest

from app.jobs import JobQueue, Job
from app.ytdlp import DownloadError


def wait_final(q, job_id, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        j = q.get(job_id)
        if j and j.status in ("klar", "fel"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def ok_downloader(outdir_ref):
    def dl(url, quality, outdir, cookies, on_progress, **kw):
        on_progress(50.0)
        on_progress(100.0)
        p = os.path.join(outdir, f"{url[-3:]}.mp4")
        with open(p, "wb") as f:
            f.write(b"data")
        return p
    return dl


class JobQueueTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def make(self, dl):
        q = JobQueue(self.dir, downloader=dl)
        q.start()
        self.addCleanup(q.stop)
        return q

    def test_job_completes(self):
        q = self.make(ok_downloader(self.dir))
        j = wait_final(q, q.add("https://x/aaa", "best", title="T").id)
        self.assertEqual(j.status, "klar")
        self.assertEqual(j.progress, 100.0)
        self.assertTrue(j.filepath.endswith("aaa.mp4"))
        d = j.to_dict()
        self.assertEqual(d["filename"], "aaa.mp4")
        self.assertEqual(d["size"], 4)

    def test_failed_job_does_not_block_queue(self):
        good = ok_downloader(self.dir)

        def dl(url, *a, **kw):
            if url.endswith("bad"):
                raise DownloadError("Unsupported URL")
            return good(url, *a)
        q = self.make(dl)
        a = q.add("https://x/bad", "best")
        b = q.add("https://x/bbb", "720")
        ja, jb = wait_final(q, a.id), wait_final(q, b.id)
        self.assertEqual((ja.status, ja.error), ("fel", "Unsupported URL"))
        self.assertEqual(jb.status, "klar")

    def test_unexpected_exception_marks_fel(self):
        def dl(*a, **kw):
            raise RuntimeError("boom")
        q = self.make(dl)
        j = wait_final(q, q.add("https://x/zzz", "best").id)
        self.assertEqual(j.status, "fel")

    def test_jobs_run_one_at_a_time(self):
        lock = threading.Lock()
        state = {"cur": 0, "max": 0}
        good = ok_downloader(self.dir)

        def dl(*a, **kw):
            with lock:
                state["cur"] += 1
                state["max"] = max(state["max"], state["cur"])
            time.sleep(0.05)
            with lock:
                state["cur"] -= 1
            return good(*a)
        q = self.make(dl)
        ids = [q.add(f"https://x/{i:03d}", "best").id for i in range(3)]
        for i in ids:
            wait_final(q, i)
        self.assertEqual(state["max"], 1)

    def _write_state(self, jobs):
        with open(os.path.join(self.dir, ".jobs.json"), "w") as f:
            json.dump(jobs, f)

    def _job(self, id, status, filepath=""):
        return dict(id=id, url="https://x", quality="best", title="t", thumbnail="",
                    status=status, progress=0.0, error="", filepath=filepath, created=1.0)

    def test_reload_marks_interrupted(self):
        fp = os.path.join(self.dir, "f.mp4")
        open(fp, "w").close()
        self._write_state([self._job("a" * 10, "klar", fp), self._job("b" * 10, "laddar")])
        q = JobQueue(self.dir, downloader=ok_downloader(self.dir))
        self.assertEqual(q.get("a" * 10).status, "klar")
        b = q.get("b" * 10)
        self.assertEqual((b.status, b.error), ("fel", "Avbruten vid omstart"))

    def test_reload_drops_klar_with_missing_file(self):
        self._write_state([self._job("c" * 10, "klar", os.path.join(self.dir, "gone.mp4"))])
        q = JobQueue(self.dir, downloader=ok_downloader(self.dir))
        self.assertIsNone(q.get("c" * 10))

    def test_reload_survives_corrupt_state(self):
        with open(os.path.join(self.dir, ".jobs.json"), "w") as f:
            f.write("{not json")
        q = JobQueue(self.dir, downloader=ok_downloader(self.dir))
        self.assertEqual(q.list(), [])

    def test_delete_removes_file_and_job(self):
        q = self.make(ok_downloader(self.dir))
        j = wait_final(q, q.add("https://x/ddd", "best").id)
        self.assertTrue(q.delete(j.id))
        self.assertFalse(os.path.exists(j.filepath))
        self.assertIsNone(q.get(j.id))
        self.assertFalse(q.delete("nope"))

    def test_add_rejects_unknown_quality(self):
        q = self.make(ok_downloader(self.dir))
        with self.assertRaises(ValueError):
            q.add("https://x", "8k")

    def test_list_newest_first_and_persisted(self):
        q = self.make(ok_downloader(self.dir))
        a = q.add("https://x/111", "best")
        time.sleep(0.01)
        b = q.add("https://x/222", "best")
        wait_final(q, a.id); wait_final(q, b.id)
        self.assertEqual([j.id for j in q.list()], [b.id, a.id])
        with open(os.path.join(self.dir, ".jobs.json")) as f:
            self.assertEqual(len(json.load(f)), 2)


class FixPassTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_concurrent_saves_do_not_corrupt_state(self):
        q = JobQueue(self.dir, downloader=ok_downloader(self.dir))
        for i in range(30):
            q._jobs[f"{i:010x}"] = Job(id=f"{i:010x}", url="https://x", quality="best", title="t" * 2000)
        with self.assertNoLogs("nedladdare.jobs", level="ERROR"):
            ts = [threading.Thread(target=lambda: [q._save() for _ in range(30)]) for _ in range(8)]
            [t.start() for t in ts]; [t.join() for t in ts]
        with open(os.path.join(self.dir, ".jobs.json")) as f:
            self.assertEqual(len(json.load(f)), 30)

    def test_delete_running_job_terminates_process(self):
        started, killed = threading.Event(), threading.Event()

        class Proc:
            def terminate(self):
                killed.set()

        def dl(url, quality, outdir, cookies, on_progress, on_start=None):
            if url.endswith("slow"):
                on_start(Proc())
                started.set()
                if not killed.wait(5):
                    raise AssertionError("never terminated")
                raise DownloadError("avbruten")
            return ok_downloader(self.dir)(url, quality, outdir, cookies, on_progress)
        q = JobQueue(self.dir, downloader=dl)
        q.start(); self.addCleanup(q.stop)
        a = q.add("https://x/slow", "best")
        b = q.add("https://x/bbb", "best")
        self.assertTrue(started.wait(2))
        t0 = time.time()
        self.assertTrue(q.delete(a.id))
        self.assertTrue(killed.is_set())
        self.assertEqual(wait_final(q, b.id).status, "klar")
        self.assertLess(time.time() - t0, 3)
        self.assertIsNone(q.get(a.id))

    def test_tmp_dir_cleaned_at_start_and_after_failure(self):
        tmp = os.path.join(self.dir, ".tmp")
        os.makedirs(tmp)
        open(os.path.join(tmp, "old.part"), "w").close()

        def dl(url, quality, outdir, cookies, on_progress, **kw):
            os.makedirs(os.path.join(outdir, ".tmp"), exist_ok=True)  # yt-dlp creates it
            open(os.path.join(outdir, ".tmp", "new.part"), "w").close()
            raise DownloadError("network died")
        q = JobQueue(self.dir, downloader=dl)
        self.assertFalse(os.path.exists(tmp) and os.listdir(tmp))
        q.start(); self.addCleanup(q.stop)
        wait_final(q, q.add("https://x/fff", "best").id)
        time.sleep(0.05)
        self.assertFalse(os.path.exists(tmp) and os.listdir(tmp))

    def test_relative_outdir_made_absolute(self):
        cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, cwd)
        q = JobQueue("rel", downloader=ok_downloader(self.dir))
        self.assertTrue(os.path.isabs(q.outdir))


if __name__ == "__main__":
    unittest.main()
