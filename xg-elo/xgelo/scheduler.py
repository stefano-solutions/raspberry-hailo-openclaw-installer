"""Web page and regular updates in one process, for machines without systemd
(containers, WSL). With systemd, deploy/install.sh sets up the same as a
service plus a timer."""

import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from . import db
from .sources import missing_seasons, season_of

# Same local times as deploy/xgelo-update.timer.
UPDATE_TIMES = ((7, 20), (23, 40))
# While the data are incomplete (first import failed or broke off), try sooner.
RETRY_INCOMPLETE = timedelta(hours=1)
# Wait in short steps so that a jump of the clock (suspend, time sync) is noticed.
STEP = 300.0
APP_DIR = Path(__file__).resolve().parent.parent


def next_run(now: datetime, incomplete: bool) -> datetime:
    """The next update after `now`: at UPDATE_TIMES, within the hour while incomplete."""
    due = []
    for hour, minute in UPDATE_TIMES:
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        due.append(at if at > now else at + timedelta(days=1))
    return min(min(due), now + RETRY_INCOMPLETE) if incomplete else min(due)


def incomplete(db_path: str, today: str | None = None) -> bool:
    """No database, no match yet, or past seasons missing."""
    if not Path(db_path).exists():
        return True
    try:
        conn = db.connect(db_path, readonly=True)
    except sqlite3.Error:
        return True
    try:
        if not conn.execute("SELECT 1 FROM matches LIMIT 1").fetchone():
            return True
        return bool(missing_seasons(conn, season_of(today or datetime.now().strftime("%Y-%m-%d"))))
    except sqlite3.Error:   # no tables yet
        return True
    finally:
        conn.close()


def _log(message: str) -> None:
    print(message, flush=True)


class Updater(threading.Thread):
    """Runs `backup` and `update` as child processes, like xgelo-update.service:
    right away while the data are incomplete, then at UPDATE_TIMES."""

    def __init__(self, db_path: str, log=_log, runner=subprocess.run, clock=datetime.now):
        super().__init__(name="xgelo-update", daemon=True)
        self.db_path, self.log, self.runner, self.clock = db_path, log, runner, clock
        self.stopped = threading.Event()

    def job(self) -> int | None:
        base = [sys.executable, "-m", "xgelo", "--db", self.db_path]
        self.log(f"{self.clock():%d.%m.%Y %H:%M} Aktualisierung beginnt")
        try:
            self.runner(base + ["backup"], cwd=APP_DIR, check=False)   # a failed backup does not stop it
            code = self.runner(base + ["update"], cwd=APP_DIR, check=False).returncode
        except OSError as exc:
            self.log(f"Aktualisierung nicht gestartet: {exc}")
            return None
        self.log(f"{self.clock():%d.%m.%Y %H:%M} Aktualisierung beendet "
                 f"({'ok' if code == 0 else f'Code {code}, Einzelheiten oben'})")
        return code

    def run(self) -> None:
        if incomplete(self.db_path):
            self.job()
        while not self.stopped.is_set():
            due = next_run(self.clock(), incomplete(self.db_path))
            self.log(f"Nächste Aktualisierung: {due:%d.%m.%Y %H:%M}")
            while (left := (due - self.clock()).total_seconds()) > 0:
                if self.stopped.wait(min(left, STEP)):
                    return
            self.job()
