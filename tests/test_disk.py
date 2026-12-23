import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from app.disk import disk_problem
from app.jobs import JobQueue


def fake_stat(devs):
    return lambda p: SimpleNamespace(st_dev=devs[p])


class DiskTests(unittest.TestCase):
    def test_off_means_no_check(self):
        self.assertIsNone(disk_problem("/downloads", require_separate=False,
                                       stat=fake_stat({"/downloads": 1, "/etc/hostname": 1})))

    def test_same_disk_as_system_is_a_problem(self):
        msg = disk_problem("/downloads", require_separate=True,
                           stat=fake_stat({"/downloads": 7, "/etc/hostname": 7}))
        self.assertIn("USB-disken", msg)

    def test_separate_disk_ok(self):
        self.assertIsNone(disk_problem("/downloads", require_separate=True,
                                       stat=fake_stat({"/downloads": 9, "/etc/hostname": 7})))

    def test_missing_path_is_a_problem(self):
        def stat(p):
            raise FileNotFoundError(p)
        self.assertIsNotNone(disk_problem("/downloads", require_separate=True, stat=stat))

    def test_real_tempdir_same_device(self):
        d = tempfile.mkdtemp()
        self.assertIsNotNone(disk_problem(d, require_separate=True, reference=d))


class QueueRefusesWithoutDisk(unittest.TestCase):
    def test_add_rejected_and_queued_job_fails(self):
        d = tempfile.mkdtemp()
        state = {"problem": None}
        calls = []

        def dl(*a, **k):
            calls.append(1)
            p = os.path.join(d, "x.mp4"); open(p, "w").close(); return p
        q = JobQueue(d, downloader=dl, disk_check=lambda: state["problem"])
        state["problem"] = "USB-disken saknas"
        with self.assertRaises(ValueError) as cm:
            q.add("https://x", "best")
        self.assertIn("USB-disken", str(cm.exception))
        # a job queued while the disk was fine but lost before it started
        state["problem"] = None
        j = q.add("https://x", "best")
        state["problem"] = "USB-disken saknas"
        q.start(); self.addCleanup(q.stop)
        for _ in range(100):
            if q.get(j.id).status == "fel":
                break
            time.sleep(0.02)
        self.assertEqual(q.get(j.id).status, "fel")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
