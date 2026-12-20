"""Backups and a portable export of the raw data.

Only the xG of every match is irreplaceable (a source can change or vanish);
everything else is recomputed by `compute`. A backup is a consistent SQLite
snapshot taken with SQLite's online backup API, so it is safe while the web
service and the update run. The export writes the matches as CSV in the import
format, with their ids and sources, so `import-csv` restores exactly the same rows.
"""

import csv
import fcntl
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import db

PATTERN = "xgelo-????-??-??.sqlite"
EXPORT_COLUMNS = ["id", "season", "kickoff", "home", "away", "is_result", "xg_home", "xg_away",
                  "goals_home", "goals_away", "source"]


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy(src: sqlite3.Connection, target: Path) -> None:
    """Snapshot src into target as one self-contained file (no -wal/-shm next to it).
    Power-cut safe: the copy is checked and on the disk before it replaces the old
    file, and the rename itself is made durable."""
    tmp = target.with_name(target.name + ".tmp")
    tmp.unlink(missing_ok=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError(f"Kopie nach {tmp} ist fehlerhaft")
    finally:
        dst.close()
    _fsync(tmp)
    os.replace(tmp, target)
    _fsync(target.parent)


def healthy(path: Path | str) -> bool:
    """Whether the file is a readable, intact SQLite database (a WAL left by a power cut
    is replayed first, as on every normal open)."""
    path = Path(path)
    if not path.is_file():
        return False
    try:
        conn = sqlite3.connect(path, timeout=30)
        try:
            return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok" and \
                conn.execute("SELECT COUNT(*) FROM matches").fetchone() is not None
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False


def snapshot(db_path: Path | str, target_dir: Path | str, keep: int, now: datetime | None = None) -> Path | None:
    """Daily snapshot xgelo-YYYY-MM-DD.sqlite (a later one on the same day replaces it);
    only the newest `keep` daily snapshots are kept. None if there is no database yet."""
    db_path, target_dir = Path(db_path), Path(target_dir)
    if not db_path.exists():
        return None
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"xgelo-{(now or datetime.now()).strftime('%Y-%m-%d')}.sqlite"
    if not healthy(db_path):     # never let a damaged database replace a good backup
        raise RuntimeError(f"{db_path} ist beschädigt – keine Sicherung angelegt (python3 -m xgelo check --repair)")
    src = db.connect(db_path, readonly=True)
    try:
        _copy(src, target)
    finally:
        src.close()
    for old in sorted(target_dir.glob(PATTERN))[:-max(keep, 1)]:
        old.unlink()
    return target


def _check(path: Path) -> int:
    """Number of matches in an xG-Elo database file; RuntimeError for anything else."""
    if not path.is_file():
        raise RuntimeError(f"{path} gibt es nicht")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT COUNT(*) FROM matches WHERE xg_home IS NOT NULL").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise RuntimeError(f"{path} ist keine xG-Elo-Datenbank ({exc})") from None


def restore(db_path: Path | str, source: Path | str, backup_dir: Path | str,
            now: datetime | None = None) -> tuple[int, Path | None]:
    """Replace the database by a backup. The current state is saved first as
    xgelo-vor-wiederherstellung-<time>.sqlite (never pruned). Returns the number of
    matches with xG in the restored database and the path of that safety copy."""
    db_path, source, backup_dir = Path(db_path), Path(source), Path(backup_dir)
    count = _check(source)
    safety = None
    if db_path.exists():
        backup_dir.mkdir(parents=True, exist_ok=True)
        safety = backup_dir / f"xgelo-vor-wiederherstellung-{(now or datetime.now()).strftime('%Y-%m-%d-%H%M%S')}.sqlite"
        cur = db.connect(db_path, readonly=True)
        try:
            _copy(cur, safety)
        finally:
            cur.close()
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = db.connect(db_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    except sqlite3.Error as exc:
        kept = f"; der alte Stand liegt in {safety}" if safety else ""
        raise RuntimeError(f"Wiederherstellung fehlgeschlagen ({exc}){kept}") from None
    finally:
        src.close()
    return count, safety


def export_csv(conn, fh) -> int:
    """Write every match in the import format; returns the number of rows."""
    rows = conn.execute(
        "SELECT m.id, m.season, m.kickoff, th.name, ta.name, m.is_result, m.xg_home, m.xg_away, "
        "m.goals_home, m.goals_away, m.source FROM matches m JOIN teams th ON th.key = m.home "
        "JOIN teams ta ON ta.key = m.away ORDER BY m.kickoff, m.id").fetchall()
    w = csv.writer(fh, lineterminator="\n")
    w.writerow(EXPORT_COLUMNS)
    for r in rows:
        w.writerow(["" if v is None else repr(v) if isinstance(v, float) else v for v in r])
    return len(rows)


@contextmanager
def _lock(db_path: Path):
    """One check at a time (web service and update may start together after a boot)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with open(db_path.parent / ".xgelo-check.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def check(db_path: Path | str, backup_dir: Path | str, repair: bool = False, log=print,
          now: datetime | None = None) -> str:
    """Integrity check, e.g. after a power cut. Returns "ok", "missing" (no database
    and no backup: a first start), "repaired" or "damaged". With `repair`, a damaged
    or missing database is moved aside and replaced by the newest intact backup."""
    db_path, backup_dir = Path(db_path), Path(backup_dir)
    with _lock(db_path):
        if healthy(db_path):
            return "ok"
        backups = sorted(backup_dir.glob(PATTERN), reverse=True)
        if not db_path.exists() and not backups:
            return "missing"
        what = "fehlt" if not db_path.exists() else "ist beschädigt"
        log(f"Datenbank {db_path} {what}")
        if not repair:
            return "damaged"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = (now or datetime.now()).strftime("%Y-%m-%d-%H%M%S")
        for suffix in ("", "-wal", "-shm"):
            part = Path(str(db_path) + suffix)
            if part.exists():
                aside = backup_dir / f"xgelo-defekt-{stamp}.sqlite{suffix}"
                os.replace(part, aside)
                if not suffix:
                    log(f"beschädigte Datei beiseitegelegt: {aside}")
        for source in backups:
            if not healthy(source):
                log(f"Sicherung {source.name} ist ebenfalls beschädigt – nächste")
                continue
            src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
            try:
                _copy(src, db_path)
            finally:
                src.close()
            log(f"wiederhergestellt aus {source.name} ({_check(db_path)} Spiele mit xG)")
            return "repaired"
        log("keine intakte Sicherung gefunden")
        return "damaged"
