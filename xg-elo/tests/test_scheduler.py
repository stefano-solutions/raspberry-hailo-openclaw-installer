"""`xgelo run`: update times and the update thread, without waiting for real time."""

import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace

from xgelo import db, scheduler
from tests import synthetic


class NextRunTest(unittest.TestCase):
    def at(self, day, hh, mm):
        return datetime(2026, 12, day, hh, mm)

    def test_fixed_times(self):
        self.assertEqual(scheduler.next_run(self.at(19, 6, 0), False), self.at(19, 7, 20))
        self.assertEqual(scheduler.next_run(self.at(19, 7, 20), False), self.at(19, 23, 40))   # not twice
        self.assertEqual(scheduler.next_run(self.at(19, 12, 0), False), self.at(19, 23, 40))
        self.assertEqual(scheduler.next_run(self.at(19, 23, 50), False), self.at(20, 7, 20))

    def test_incomplete_data_retry_within_the_hour(self):
        self.assertEqual(scheduler.next_run(self.at(19, 8, 0), True), self.at(19, 9, 0))
        self.assertEqual(scheduler.next_run(self.at(19, 23, 0), True), self.at(19, 23, 40))


class IncompleteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "s.sqlite")

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_or_empty_database(self):
        self.assertTrue(scheduler.incomplete(self.path))
        db.connect(self.path).close()   # file without tables
        self.assertTrue(scheduler.incomplete(self.path))
        conn = db.connect(self.path)
        db.init(conn)
        conn.close()
        self.assertTrue(scheduler.incomplete(self.path))

    def test_complete_until_a_season_is_missing(self):
        synthetic.build_db(self.path, last_season=2016, unplayed_last=30).close()
        self.assertFalse(scheduler.incomplete(self.path, today="2017-03-01"))
        self.assertFalse(scheduler.incomplete(self.path, today="2017-08-01"))
        self.assertTrue(scheduler.incomplete(self.path, today="2019-03-01"))


class UpdaterTest(unittest.TestCase):
    def test_runs_backup_then_update_at_once_when_there_is_no_data(self):
        calls, lines = [], []

        def runner(cmd, **kwargs):
            calls.append(cmd[-1])
            self.assertEqual(cmd[-3:-1], ["--db", "/nirgends/x.sqlite"])
            self.assertEqual(kwargs["cwd"], scheduler.APP_DIR)
            if cmd[-1] == "update":
                updater.stopped.set()
            return SimpleNamespace(returncode=2)

        updater = scheduler.Updater("/nirgends/x.sqlite", log=lines.append, runner=runner)
        updater.start()
        updater.join(5)
        self.assertFalse(updater.is_alive())
        self.assertEqual(calls, ["backup", "update"])
        self.assertTrue(any("Code 2" in line for line in lines), lines)

    def test_a_failing_start_is_logged_not_raised(self):
        lines = []

        def runner(cmd, **kwargs):
            raise OSError("kein Python")

        updater = scheduler.Updater("/nirgends/x.sqlite", log=lines.append, runner=runner)
        self.assertIsNone(updater.job())
        self.assertTrue(any("nicht gestartet" in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
