"""Data sources. Every source delivers plain match rows; storage is shared."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from .. import config, teams


@dataclass
class MatchRow:
    id: str
    season: int
    kickoff: str                 # 'YYYY-MM-DD HH:MM:SS'
    home_name: str
    away_name: str
    is_result: bool
    xg_home: float | None
    xg_away: float | None
    goals_home: int | None
    goals_away: int | None
    source: str


def season_of(kickoff: str) -> int:
    """Bundesliga seasons run from July to June: 2021-03-01 belongs to 2020/21."""
    year, month = int(kickoff[:4]), int(kickoff[5:7])
    return year if month >= 7 else year - 1


def missing_seasons(conn, current: int) -> list[int]:
    """Seasons before `current` without a single match, from the first season with
    xG on Understat on: what a first import that broke off left out."""
    have = {row[0] for row in conn.execute("SELECT DISTINCT season FROM matches")}
    first = max(config.FIRST_SEASON, config.UNDERSTAT_FIRST_SEASON)
    return [s for s in range(first, current) if s not in have]


def _register_team(conn, source_name: str) -> str:
    key, display, short, _known = teams.resolve(source_name)
    row = conn.execute("SELECT source_names FROM teams WHERE key = ?", (key,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO teams(key, name, short, source_names) VALUES(?, ?, ?, ?)",
            (key, display, short, json.dumps([source_name], ensure_ascii=False)),
        )
    else:
        names = json.loads(row["source_names"])
        if source_name not in names:
            names.append(source_name)
            conn.execute("UPDATE teams SET source_names = ? WHERE key = ?",
                         (json.dumps(names, ensure_ascii=False), key))
    return key


def store_matches(conn, rows: list[MatchRow]) -> dict:
    """Upsert match rows. Returns counters for logging."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    stats = {"inserted": 0, "updated": 0, "unchanged": 0, "same_match": 0}
    unknown = set()
    columns = ("SELECT id, season, kickoff, home, away, is_result, xg_home, xg_away, goals_home, "
               "goals_away, source FROM matches ")
    for r in rows:
        for name in (r.home_name, r.away_name):
            if not teams.resolve(name)[3]:
                unknown.add(name)
        home = _register_team(conn, r.home_name)
        away = _register_team(conn, r.away_name)
        values = (r.season, r.kickoff, home, away, int(r.is_result), r.xg_home, r.xg_away,
                  r.goals_home, r.goals_away, r.source)
        old = conn.execute(columns + "WHERE id = ?", (r.id,)).fetchone()
        if old is None:
            # Every pairing is played once per season: the same match from another source
            # (or a CSV with other ids) updates that row instead of counting twice. What
            # the new source lacks stays: a fixture never erases a result, and missing
            # real goals keep the ones already stored.
            old = conn.execute(columns + "WHERE season = ? AND home = ? AND away = ? ORDER BY id",
                               (r.season, home, away)).fetchone()
            if old is not None:
                stats["same_match"] += 1
                if old["is_result"] and not r.is_result:
                    stats["unchanged"] += 1
                    continue
                values = values[:7] + (
                    r.goals_home if r.goals_home is not None else old["goals_home"],
                    r.goals_away if r.goals_away is not None else old["goals_away"], r.source)
        if old is None:
            conn.execute(
                "INSERT INTO matches(id, season, kickoff, home, away, is_result, xg_home, xg_away, "
                "goals_home, goals_away, source, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (r.id, *values, now))
            stats["inserted"] += 1
        elif tuple(old)[1:] != values:
            conn.execute(
                "UPDATE matches SET season=?, kickoff=?, home=?, away=?, is_result=?, xg_home=?, "
                "xg_away=?, goals_home=?, goals_away=?, source=?, updated_at=? WHERE id=?",
                (*values, now, old["id"]))
            stats["updated"] += 1
        else:
            stats["unchanged"] += 1
    stats["unknown_names"] = sorted(unknown)
    return stats
