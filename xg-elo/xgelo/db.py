"""SQLite storage. Raw data (teams, matches) and derived data (ratings) live in
one file; derived tables are rebuilt completely on every computation."""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import config

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Raw data -------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS teams (
    key          TEXT PRIMARY KEY,          -- canonical slug, e.g. 'bayern-muenchen'
    name         TEXT NOT NULL,             -- German display name
    short        TEXT NOT NULL,
    source_names TEXT NOT NULL DEFAULT '[]' -- JSON list of names seen in sources
);

CREATE TABLE IF NOT EXISTS matches (
    id          TEXT PRIMARY KEY,           -- 'us:<understat id>' or 'csv:<hash>'
    season      INTEGER NOT NULL,           -- start year: 2020 = 2020/21
    kickoff     TEXT NOT NULL,              -- 'YYYY-MM-DD HH:MM:SS'
    home        TEXT NOT NULL REFERENCES teams(key),
    away        TEXT NOT NULL REFERENCES teams(key),
    is_result   INTEGER NOT NULL DEFAULT 0,
    xg_home     REAL,
    xg_away     REAL,
    goals_home  INTEGER,                    -- real goals: only used for the real
    goals_away  INTEGER,                    -- table (promotion/relegation order)
    source      TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_matches_season ON matches(season, kickoff);
CREATE INDEX IF NOT EXISTS idx_matches_home ON matches(home);
CREATE INDEX IF NOT EXISTS idx_matches_away ON matches(away);

CREATE TABLE IF NOT EXISTS second_division (
    season   INTEGER NOT NULL,              -- start year of the 2. Bundesliga season
    position INTEGER NOT NULL,
    team     TEXT NOT NULL,                 -- name as delivered by the source
    source   TEXT NOT NULL,
    PRIMARY KEY (season, position)
);

-- Official matchday of every pairing (OpenLigaDB); by pairing, because it never changes
CREATE TABLE IF NOT EXISTS matchdays (
    season INTEGER NOT NULL,
    home   TEXT NOT NULL,
    away   TEXT NOT NULL,
    number INTEGER NOT NULL,
    PRIMARY KEY (season, home, away)
);

-- The tips as they stood before kickoff, never changed afterwards (see kicktipp.record_tips).
-- By pairing, not by match id: a game can change its id with its source.
CREATE TABLE IF NOT EXISTS tip_log (
    season      INTEGER NOT NULL,
    home        TEXT NOT NULL,
    away        TEXT NOT NULL,
    recorded_at TEXT NOT NULL,              -- UTC, last time before kickoff
    xg          TEXT NOT NULL,              -- 'h:a'
    market      TEXT,                       -- 'h:a', NULL without odds
    final       TEXT NOT NULL,              -- the tip shown to enter
    source      TEXT NOT NULL,              -- of the final tip: xg | market
    PRIMARY KEY (season, home, away)
);

-- Derived data (rebuilt by the engine) ----------------------------------------
CREATE TABLE IF NOT EXISTS match_calc (
    match_id    TEXT PRIMARY KEY REFERENCES matches(id),
    elo_home    REAL NOT NULL,              -- pre-match ratings
    elo_away    REAL NOT NULL,
    hfa         REAL NOT NULL,
    dr          REAL NOT NULL,              -- elo_home - elo_away + hfa
    e_home      REAL NOT NULL,              -- Elo expectation (draw = half win)
    tilt_home   REAL NOT NULL,
    tilt_away   REAL NOT NULL,
    exp_total   REAL NOT NULL,              -- expected total goals (tilt-adjusted)
    p_home      REAL NOT NULL,
    p_draw      REAL NOT NULL,
    p_away      REAL NOT NULL,
    buckets     TEXT NOT NULL,              -- JSON 5x5 [home 0,1,2,3,X][away 0,1,2,3,X]
    top_scores  TEXT NOT NULL,              -- JSON [[h, a, p], ...] most likely
    xr_home     INTEGER,                    -- rounded xG result (NULL for fixtures)
    xr_away     INTEGER,
    result      REAL,                       -- 1 / 0.5 / 0 from the home view
    d_1x2       REAL,
    norm        REAL,                       -- margin normalisation divisor
    delta       REAL,                       -- rating change of the home team
    elo_home_post REAL,
    elo_away_post REAL
);

CREATE TABLE IF NOT EXISTS team_history (
    team     TEXT NOT NULL REFERENCES teams(key),
    date     TEXT NOT NULL,                 -- 'YYYY-MM-DD'
    seq      INTEGER NOT NULL,              -- global ordering
    elo      REAL NOT NULL,
    tilt     REAL NOT NULL,
    kind     TEXT NOT NULL,                 -- start | match | promoted | relegated
    match_id TEXT,
    note     TEXT,
    PRIMARY KEY (team, seq)
);
CREATE INDEX IF NOT EXISTS idx_history_date ON team_history(date);

CREATE TABLE IF NOT EXISTS team_seasons (
    season INTEGER NOT NULL,
    team   TEXT NOT NULL REFERENCES teams(key),
    PRIMARY KEY (season, team)
);

CREATE TABLE IF NOT EXISTS transitions (
    season         INTEGER NOT NULL,        -- season the promoted club joins
    promoted       TEXT NOT NULL REFERENCES teams(key),
    promoted_pos   INTEGER,                 -- final 2. Bundesliga position
    relegated      TEXT REFERENCES teams(key),
    relegated_pos  INTEGER,                 -- final Bundesliga position
    elo            REAL NOT NULL,           -- inherited rating
    source         TEXT NOT NULL,           -- curated | openligadb | unverified
    note           TEXT,
    PRIMARY KEY (season, promoted)
);

CREATE TABLE IF NOT EXISTS hfa_history (
    date TEXT PRIMARY KEY,
    hfa  REAL NOT NULL                      -- value after the update of that day
);

-- Every ordered pairing of the current season's clubs with today's ratings
-- ("jeder gegen jeden"); same forecast as for a scheduled game.
CREATE TABLE IF NOT EXISTS odds (           -- bookmaker odds as probabilities (margin removed)
    match_id    TEXT NOT NULL,
    kind        TEXT NOT NULL,              -- 'vorab' (days before), 'schluss' (closing), 'stand' (snapshot)
    source      TEXT NOT NULL,              -- football-data, the-odds-api
    taken_at    TEXT NOT NULL,              -- UTC; for history files the kickoff
    p_home      REAL NOT NULL,
    p_draw      REAL NOT NULL,
    p_away      REAL NOT NULL,
    p_over      REAL,                       -- over 2.5 goals
    margin      REAL,
    bookmakers  INTEGER,
    raw         TEXT,                       -- the decimal odds used (JSON)
    PRIMARY KEY (match_id, kind, source, taken_at)
);
CREATE INDEX IF NOT EXISTS idx_odds_match ON odds(match_id, taken_at);

CREATE TABLE IF NOT EXISTS pairings (
    home        TEXT NOT NULL REFERENCES teams(key),
    away        TEXT NOT NULL REFERENCES teams(key),
    elo_home    REAL NOT NULL,
    elo_away    REAL NOT NULL,
    hfa         REAL NOT NULL,
    dr          REAL NOT NULL,
    e_home      REAL NOT NULL,
    tilt_home   REAL NOT NULL,
    tilt_away   REAL NOT NULL,
    exp_total   REAL NOT NULL,
    p_home      REAL NOT NULL,
    p_draw      REAL NOT NULL,
    p_away      REAL NOT NULL,
    buckets     TEXT NOT NULL,              -- JSON 5x5 like match_calc
    top_scores  TEXT NOT NULL,
    PRIMARY KEY (home, away)
);
"""


def connect(path: Path | str | None = None, readonly: bool = False) -> sqlite3.Connection:
    path = Path(path or config.DB_PATH)
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    set_meta(conn, "schema_version", SCHEMA_VERSION)
    conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection):
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value)),
    )


def get_meta(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return default
