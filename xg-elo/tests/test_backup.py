import contextlib
import io
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from xgelo import __main__ as cli
from xgelo import backup, db
from xgelo.sources import csvsource, store_matches
from tests import synthetic

COLS = "id, season, kickoff, home, away, is_result, xg_home, xg_away, goals_home, goals_away, source"


def matches(path) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"SELECT {COLS} FROM matches ORDER BY id").fetchall()
    finally:
        conn.close()


def run(*argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class BackupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.master = os.path.join(cls._tmp.name, "master.sqlite")
        synthetic.build_db(cls.master, last_season=2015, unplayed_last=30).close()
        cls.original = matches(cls.master)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=self._tmp.name))
        self.path = self.tmp / "xgelo.sqlite"
        shutil.copyfile(self.master, self.path)

    def test_export_imports_back_onto_the_same_rows(self):
        buf = io.StringIO()
        conn = db.connect(self.path, readonly=True)
        try:
            n = backup.export_csv(conn, buf)
        finally:
            conn.close()
        self.assertEqual(n, len(self.original))
        self.assertTrue(any(r[5] == 0 for r in self.original))   # fixtures are part of it
        rows = csvsource.parse_csv(buf.getvalue())
        fresh = self.tmp / "fresh.sqlite"
        conn = db.connect(fresh)
        db.init(conn)
        with db.transaction(conn):
            store_matches(conn, rows)
        conn.close()
        self.assertEqual(matches(fresh), self.original)
        conn = db.connect(self.path)   # importing into the source database changes nothing
        with db.transaction(conn):
            stats = store_matches(conn, rows)
        conn.close()
        self.assertEqual((stats["inserted"], stats["updated"], stats["unchanged"]), (0, 0, n))

    def test_daily_snapshots_are_self_contained_and_pruned(self):
        target = self.tmp / "backups"
        target.mkdir()
        for day in range(1, 6):
            (target / f"xgelo-2026-01-0{day}.sqlite").write_bytes(b"old")
        (target / "notizen.txt").write_text("bleibt")
        (target / "xgelo-vor-wiederherstellung-2026-01-01-120000.sqlite").write_bytes(b"bleibt")
        path = backup.snapshot(self.path, target, keep=3, now=datetime(2026, 12, 19, 7, 20))
        self.assertEqual(path, target / "xgelo-2026-12-19.sqlite")
        backup.snapshot(self.path, target, keep=3, now=datetime(2026, 12, 19, 23, 40))   # same day: replaced
        self.assertEqual(sorted(p.name for p in target.iterdir()),
                         ["notizen.txt", "xgelo-2026-01-04.sqlite", "xgelo-2026-01-05.sqlite",
                          "xgelo-2026-12-19.sqlite", "xgelo-vor-wiederherstellung-2026-01-01-120000.sqlite"])
        self.assertFalse(Path(str(path) + "-wal").exists())
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        conn.close()
        self.assertEqual(matches(path), self.original)

    def test_backup_without_database(self):
        self.assertIsNone(backup.snapshot(self.tmp / "nix.sqlite", self.tmp / "b", keep=3))
        code, out, _ = run("--db", str(self.tmp / "nix.sqlite"), "backup", "--dir", str(self.tmp / "b"))
        self.assertEqual(code, 0)
        self.assertIn("nichts zu sichern", out)

    def test_restore_keeps_the_previous_state(self):
        snap = backup.snapshot(self.path, self.tmp / "backups", keep=3)
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE matches SET xg_home = 9.99 WHERE season = 2015")
        conn.commit()
        conn.close()
        count, safety = backup.restore(self.path, snap, self.tmp / "backups", now=datetime(2026, 12, 19, 12, 0, 0))
        self.assertEqual(count, sum(1 for r in self.original if r[6] is not None))
        self.assertEqual(matches(self.path), self.original)
        self.assertEqual(safety.name, "xgelo-vor-wiederherstellung-2026-12-19-120000.sqlite")
        self.assertIn(9.99, {r[6] for r in matches(safety)})

    def test_restore_rejects_other_files(self):
        junk = self.tmp / "junk.sqlite"
        junk.write_text("keine Datenbank")
        with self.assertRaises(RuntimeError):
            backup.restore(self.path, junk, self.tmp / "backups")
        code, _, err = run("--db", str(self.path), "restore", str(self.tmp / "gibt-es-nicht.sqlite"))
        self.assertEqual(code, 2)
        self.assertIn("gibt es nicht", err)
        self.assertEqual(matches(self.path), self.original)   # untouched

    def test_cli_export_and_backup(self):
        out_csv = self.tmp / "spiele.csv"
        code, _, err = run("--db", str(self.path), "export", str(out_csv))
        self.assertEqual(code, 0)
        self.assertIn(f"Export: {len(self.original)} Spiele", err)
        self.assertTrue(out_csv.read_text(encoding="utf-8").startswith(",".join(backup.EXPORT_COLUMNS)))
        code, out, _ = run("--db", str(self.path), "backup", "--dir", str(self.tmp / "b"), "--keep", "2")
        self.assertEqual(code, 0)
        self.assertIn("1 tägliche Sicherung(en) vorhanden", out)


if __name__ == "__main__":
    unittest.main()


def damage(path: Path) -> None:
    """What a power cut can leave behind: pages in the middle of the file overwritten."""
    size = path.stat().st_size
    with open(path, "r+b") as fh:
        for offset in range(4096, size, max(size // 8, 4096)):
            fh.seek(offset)
            fh.write(b"\xff" * 4096)


class PowerCutTest(unittest.TestCase):
    """`check --repair`, run before every service start: a database damaged by a power
    cut is replaced by the newest intact backup."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.master = os.path.join(cls._tmp.name, "master.sqlite")
        synthetic.build_db(cls.master, last_season=2015, unplayed_last=30).close()
        cls.original = matches(cls.master)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=self._tmp.name))
        self.path = self.tmp / "xgelo.sqlite"
        self.backups = self.tmp / "backups"
        shutil.copyfile(self.master, self.path)
        backup.snapshot(self.path, self.backups, keep=14, now=datetime(2026, 12, 19))
        self.log = []

    def check(self, repair=True):
        return backup.check(self.path, self.backups, repair=repair, log=self.log.append,
                            now=datetime(2026, 12, 20, 8, 0))

    def test_an_intact_database_is_left_alone(self):
        before = self.path.stat().st_mtime_ns
        self.assertEqual(self.check(), "ok")
        self.assertEqual(self.path.stat().st_mtime_ns, before)
        self.assertEqual(self.log, [])

    def test_a_damaged_database_is_replaced_by_the_newest_intact_backup(self):
        shutil.copyfile(self.master, self.backups / "xgelo-2026-12-18.sqlite")
        damage(self.backups / "xgelo-2026-12-19.sqlite")         # the newest backup is damaged too
        damage(self.path)
        self.assertFalse(backup.healthy(self.path))
        self.assertEqual(self.check(repair=False), "damaged")    # without --repair: nothing changes
        self.assertFalse(backup.healthy(self.path))
        self.assertEqual(self.check(), "repaired")
        self.assertTrue(backup.healthy(self.path))
        self.assertEqual(matches(self.path), self.original)
        self.assertTrue((self.backups / "xgelo-defekt-2026-12-20-080000.sqlite").exists())   # kept for analysis
        self.assertIn("wiederhergestellt aus xgelo-2026-12-18.sqlite", " ".join(self.log))

    def test_a_missing_database_comes_back_from_the_backup(self):
        self.path.unlink()
        self.assertEqual(self.check(), "repaired")
        self.assertEqual(matches(self.path), self.original)

    def test_first_start_without_database_or_backup(self):
        self.path.unlink()
        shutil.rmtree(self.backups)
        self.assertEqual(self.check(), "missing")

    def test_no_intact_backup_left(self):
        damage(self.backups / "xgelo-2026-12-19.sqlite")
        damage(self.path)
        self.assertEqual(self.check(), "damaged")

    def test_a_damaged_database_never_overwrites_the_backup(self):
        good = matches(self.backups / "xgelo-2026-12-19.sqlite")
        damage(self.path)
        with self.assertRaises(RuntimeError):
            backup.snapshot(self.path, self.backups, keep=14, now=datetime(2026, 12, 19))
        self.assertEqual(matches(self.backups / "xgelo-2026-12-19.sqlite"), good)

    def test_cli(self):
        damage(self.path)
        code, out, _ = run("--db", str(self.path), "check")
        self.assertEqual(code, 1)
        self.assertIn("beschädigt", out)
