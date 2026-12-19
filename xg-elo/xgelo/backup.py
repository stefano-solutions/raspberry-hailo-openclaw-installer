"""Backups and a portable export of the raw data.

Only the xG of every match is irreplaceable (a source can change or vanish);
everything else is recomputed by `compute`. A backup is a consistent SQLite
snapshot taken with SQLite's online backup API, so it is safe while the web
service and the update run. The export writes the matches as CSV in the import
format, with their ids and sources, so `import-csv` restores exactly the same rows.
"""

import csv
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from . import db

PATTERN = "xgelo-????-??-??.sqlite"
EXPORT_COLUMNS = ["id", "season", "kickoff", "home", "away", "is_result", "xg_home", "xg_away",
                  "goals_home", "goals_away", "source"]


def _copy(src: sqlite3.Connection, target: Path) -> None:
    """Snapshot src into target as one self-contained file (no -wal/-shm next to it)."""
    tmp = target.with_name(target.name + ".tmp")
    tmp.unlink(missing_ok=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        dst.close()
    os.replace(tmp, target)


def snapshot(db_path: Path | str, target_dir: Path | str, keep: int, now: datetime | None = None) -> Path | None:
    """Daily snapshot xgelo-YYYY-MM-DD.sqlite (a later one on the same day replaces it);
    only the newest `keep` daily snapshots are kept. None if there is no database yet."""
    db_path, target_dir = Path(db_path), Path(target_dir)
    if not db_path.exists():
        return None
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"xgelo-{(now or datetime.now()).strftime('%Y-%m-%d')}.sqlite"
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
