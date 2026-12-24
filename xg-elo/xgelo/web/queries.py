"""Read-only database queries used by the pages and the CSV API."""

import json
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

from .. import config, db, evaluate
from ..sources import missing_seasons, season_of


def _season_label(s: int) -> str:
    return f"{s}/{(s + 1) % 100:02d}"


def seasons(conn) -> list[int]:
    return [r[0] for r in conn.execute("SELECT DISTINCT season FROM team_seasons ORDER BY season")]


def last_data_date(conn) -> str:
    row = conn.execute("SELECT MAX(date) FROM team_history").fetchone()
    return row[0] or date.today().isoformat()


def first_data_date(conn) -> str | None:
    return conn.execute("SELECT MIN(date) FROM team_history").fetchone()[0]


def parse_day(text: str | None) -> str | None:
    """'2020-1-5' or '2020-01-05' -> '2020-01-05'; None for anything that is not a
    real calendar day."""
    m = re.fullmatch(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*", text or "")
    if not m:
        return None
    try:
        return date(*map(int, m.groups())).isoformat()
    except ValueError:
        return None


def team_names(conn) -> dict[str, dict]:
    return {r["key"]: dict(r) for r in conn.execute("SELECT key, name, short FROM teams")}


def ranking(conn, on: str | None = None) -> list[dict]:
    on = on or date.today().isoformat()
    season = season_of(on)
    available = seasons(conn)
    if not available:
        return []
    if season not in available:
        season = max([s for s in available if s <= season] or [available[0]])
    names = team_names(conn)
    rows = []
    for (team,) in conn.execute("SELECT team FROM team_seasons WHERE season = ?", (season,)):
        hist = conn.execute(
            "SELECT date, elo, tilt, kind, match_id FROM team_history WHERE team = ? AND date <= ? "
            "ORDER BY seq DESC LIMIT 11", (team, on)).fetchall()
        if not hist:
            continue
        last = hist[0]
        delta = None
        last_match = next((h for h in hist if h["kind"] == "match"), None)
        if last_match is not None:
            c = conn.execute("SELECT m.home, c.delta FROM match_calc c JOIN matches m ON m.id = c.match_id "
                             "WHERE c.match_id = ?", (last_match["match_id"],)).fetchone()
            if c is not None:
                delta = c["delta"] if c["home"] == team else -c["delta"]
        nxt = conn.execute("SELECT MIN(date) FROM team_history WHERE team = ? AND date > ?", (team, on)).fetchone()[0]
        until = (date.fromisoformat(nxt) - timedelta(days=1)).isoformat() if nxt else max(on, date.today().isoformat())
        rows.append({
            "key": team, "name": names[team]["name"], "short": names[team]["short"],
            "elo": last["elo"], "tilt": last["tilt"], "since": last["date"], "until": until, "delta": delta,
            "spark": [h["elo"] for h in reversed(hist)],
        })
    rows.sort(key=lambda r: -r["elo"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return rows


def _calc_row(r) -> dict:
    d = dict(r)
    for k in ("buckets", "top_scores"):
        if d.get(k):
            d[k] = json.loads(d[k])
    return d


MATCH_SELECT = """
SELECT m.id, m.season, m.kickoff, m.home, m.away, m.is_result, m.xg_home, m.xg_away, m.source,
       m.goals_home, m.goals_away, th.name AS home_name, th.short AS home_short, ta.name AS away_name, ta.short AS away_short,
       c.elo_home, c.elo_away, c.hfa, c.dr, c.e_home, c.tilt_home, c.tilt_away, c.exp_total,
       c.p_home, c.p_draw, c.p_away, c.buckets, c.top_scores, c.xr_home, c.xr_away, c.result,
       c.d_1x2, c.norm, c.delta, c.elo_home_post, c.elo_away_post
FROM matches m
JOIN teams th ON th.key = m.home
JOIN teams ta ON ta.key = m.away
LEFT JOIN match_calc c ON c.match_id = m.id
"""


def matches(conn, season: int | None = None, team: str | None = None, played: bool | None = None) -> list[dict]:
    where, args = ["m.season >= ?"], [config.FIRST_SEASON]
    if season is not None:
        where.append("m.season = ?")
        args.append(season)
    if team:
        where.append("(m.home = ? OR m.away = ?)")
        args += [team, team]
    if played is not None:
        where.append("m.is_result = ?")
        args.append(1 if played else 0)
    rows = conn.execute(MATCH_SELECT + " WHERE " + " AND ".join(where) + " ORDER BY m.kickoff, m.id",
                        args).fetchall()
    return [_calc_row(r) for r in rows]


def fixtures(conn) -> list[dict]:
    """Games still to be played, with a forecast: no xG yet and no real result either.
    A game with a real result but no xG (OpenLigaDB while Understat is down) has been
    played; it waits for its xG (see freshness) and is no fixture."""
    rows = [m for m in matches(conn, played=False) if m["p_home"] is not None and m["goals_home"] is None]
    for m in rows:
        m["timed"] = kickoff_fixed(conn, m)
    return rows


def kickoff_fixed(conn, m: dict) -> bool:
    """False while the round only has a placeholder: the league schedules a few rounds at
    a time, and until then the source gives all nine games the same kickoff. The last
    rounds are really played at one time, so close to the day it counts as fixed."""
    same = conn.execute("SELECT COUNT(*) FROM matches WHERE season = ? AND kickoff = ?", (m["season"], m["kickoff"])).fetchone()[0]
    return same < 8 or m["kickoff"][:10] <= (date.today() + timedelta(days=21)).isoformat()


def with_matchdays(conn, rows: list[dict]) -> list[dict]:
    """Adds the official matchday (OpenLigaDB). Until it is known, a match gets the round
    after the more advanced of both clubs: exact for regular weeks, too high around
    re-scheduled games. Rows must be one complete season in kickoff order."""
    official = {}
    if rows:
        try:
            official = {(h, a): n for h, a, n in conn.execute(
                "SELECT home, away, number FROM matchdays WHERE season = ?", (rows[0]["season"],))}
        except sqlite3.OperationalError:         # database from before this table
            pass
    count: dict[str, int] = {}
    for r in rows:
        md = max(count.get(r["home"], 0), count.get(r["away"], 0)) + 1
        count[r["home"]] = count[r["away"]] = md
        r["matchday"] = official.get((r["home"], r["away"])) or min(md, 34)
    return rows


def match(conn, match_id: str) -> dict | None:
    row = conn.execute(MATCH_SELECT + " WHERE m.id = ?", (match_id,)).fetchone()
    return _calc_row(row) if row else None


def team(conn, key: str) -> dict | None:
    info = conn.execute("SELECT key, name, short FROM teams WHERE key = ?", (key,)).fetchone()
    if info is None:
        return None
    hist = [dict(r) for r in conn.execute(
        "SELECT date, seq, elo, tilt, kind, match_id, note FROM team_history WHERE team = ? ORDER BY seq",
        (key,))]
    if not hist:
        return None
    member = [r[0] for r in conn.execute("SELECT season FROM team_seasons WHERE team = ? ORDER BY season", (key,))]
    # extremes from the first displayed season on: the burn-in starts every club at the
    # same artificial value (clubs without later history keep all of it)
    shown = [r for r in hist if r["date"] >= f"{config.DISPLAY_FROM_SEASON}-07-01"] or hist
    # reached in a game, like /fakten: a rating inherited with promotion does not count
    games = [r for r in shown if r["kind"] == "match"] or shown
    best = max(games, key=lambda h: h["elo"])
    worst = min(games, key=lambda h: h["elo"])
    for r in (best, worst):                  # the game that led there
        r["match"] = match(conn, r["match_id"]) if r["kind"] == "match" and r["match_id"] else None
    return {"key": key, "name": info["name"], "short": info["short"], "history": hist,
            "seasons": member, "best": best, "worst": worst, "current": hist[-1],
            "extremes_since": config.DISPLAY_FROM_SEASON if shown is not hist else None}


def team_season_summary(conn, key: str) -> list[dict]:
    out = []
    for (season,) in conn.execute("SELECT season FROM team_seasons WHERE team = ? ORDER BY season", (key,)):
        rows = matches(conn, season=season, team=key, played=True)
        if not rows:
            out.append({"season": season, "games": 0})
            continue
        s = {"season": season, "games": len(rows), "w": 0, "d": 0, "l": 0, "xgf": 0.0, "xga": 0.0,
             "pts": 0}
        first, last = rows[0], rows[-1]
        s["elo_start"] = first["elo_home"] if first["home"] == key else first["elo_away"]
        s["elo_end"] = last["elo_home_post"] if last["home"] == key else last["elo_away_post"]
        for r in rows:
            home = r["home"] == key
            gf, ga = (r["xr_home"], r["xr_away"]) if home else (r["xr_away"], r["xr_home"])
            s["xgf"] += r["xg_home"] if home else r["xg_away"]
            s["xga"] += r["xg_away"] if home else r["xg_home"]
            if gf > ga:
                s["w"] += 1
                s["pts"] += 3
            elif gf == ga:
                s["d"] += 1
                s["pts"] += 1
            else:
                s["l"] += 1
        out.append(s)
    return out


def xg_table(conn, season: int) -> list[dict]:
    """League table if the rounded xG results had been the real results."""
    table: dict[str, dict] = {}
    names = team_names(conn)
    for (t,) in conn.execute("SELECT team FROM team_seasons WHERE season = ?", (season,)):
        table[t] = {"key": t, "name": names[t]["name"], "games": 0, "w": 0, "d": 0, "l": 0,
                    "gf": 0, "ga": 0, "xgf": 0.0, "xga": 0.0, "pts": 0, "real_games": 0, "real_pts": 0}
    for r in matches(conn, season=season, played=True):
        for t, gf, ga, xf, xa in ((r["home"], r["xr_home"], r["xr_away"], r["xg_home"], r["xg_away"]),
                                  (r["away"], r["xr_away"], r["xr_home"], r["xg_away"], r["xg_home"])):
            row = table[t]
            row["games"] += 1
            row["gf"] += gf
            row["ga"] += ga
            row["xgf"] += xf
            row["xga"] += xa
            if r["goals_home"] is not None and r["goals_away"] is not None:   # the same game with real goals
                own, other = ((r["goals_home"], r["goals_away"]) if t == r["home"] else (r["goals_away"], r["goals_home"]))
                row["real_games"] += 1
                row["real_pts"] += 3 if own > other else 1 if own == other else 0
            if gf > ga:
                row["w"] += 1
                row["pts"] += 3
            elif gf == ga:
                row["d"] += 1
                row["pts"] += 1
            else:
                row["l"] += 1
    rows = sorted(table.values(), key=lambda r: (-r["pts"], -(r["gf"] - r["ga"]), -r["gf"], r["name"]))
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return rows


def transitions(conn) -> list[dict]:
    names = team_names(conn)
    out = []
    for r in conn.execute("SELECT * FROM transitions ORDER BY season DESC, promoted_pos"):
        d = dict(r)
        d["promoted_name"] = names[d["promoted"]]["name"]
        d["relegated_name"] = names[d["relegated"]]["name"] if d["relegated"] else None
        out.append(d)
    return out


def hfa_on(conn, day: str) -> float:
    """Home field advantage in force at the end of `day`."""
    row = conn.execute("SELECT hfa FROM hfa_history WHERE date <= ? ORDER BY date DESC LIMIT 1",
                       (day,)).fetchone()
    return row[0] if row else config.HFA_START


def hfa_history(conn) -> list[tuple[str, float]]:
    return [(r[0], r[1]) for r in conn.execute("SELECT date, hfa FROM hfa_history ORDER BY date")]


def history_intervals(conn, key: str) -> list[dict]:
    """ClubElo API style: rating valid From..To (inclusive)."""
    hist = conn.execute("SELECT date, elo FROM team_history WHERE team = ? ORDER BY seq", (key,)).fetchall()
    rows = []
    for i, h in enumerate(hist):
        if i + 1 < len(hist) and hist[i + 1]["date"] == h["date"]:
            continue
        nxt = next((x["date"] for x in hist[i + 1:] if x["date"] > h["date"]), None)
        to = (date.fromisoformat(nxt) - timedelta(days=1)).isoformat() if nxt else date.today().isoformat()
        rows.append({"elo": h["elo"], "from": h["date"], "to": max(to, h["date"])})
    return rows


def pairings(conn) -> list[dict]:
    """All ordered pairings of the current clubs (see engine.pairings)."""
    try:
        rows = conn.execute(
            "SELECT p.*, th.name AS home_name, th.short AS home_short, ta.name AS away_name, "
            "ta.short AS away_short FROM pairings p JOIN teams th ON th.key = p.home "
            "JOIN teams ta ON ta.key = p.away").fetchall()
    except sqlite3.OperationalError:  # database from an older version: filled by the next compute
        return []
    return [_calc_row(r) for r in rows]


def head_to_head(conn, a: str, b: str) -> tuple[int, list[dict]]:
    """Bundesliga meetings of two clubs at both venues, played and scheduled, from the
    first displayed season on (databases that only hold earlier seasons: all of them)."""
    latest = conn.execute("SELECT MAX(season) FROM matches").fetchone()[0] or config.FIRST_SEASON
    start = config.DISPLAY_FROM_SEASON if latest >= config.DISPLAY_FROM_SEASON else config.FIRST_SEASON
    rows = conn.execute(MATCH_SELECT + " WHERE ((m.home = ? AND m.away = ?) OR (m.home = ? AND m.away = ?)) "
                        "AND m.season >= ? ORDER BY m.kickoff, m.id", (a, b, b, a, start)).fetchall()
    return start, [_calc_row(r) for r in rows]


def _utc(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def freshness(conn, now: datetime | None = None) -> dict:
    """Played-by-now matches still without xG, and whether the updates look stuck:
    such matches exist and the last successful import is older than
    config.STALE_IMPORT_HOURS. Postponed games alone do not count as stuck while
    imports keep succeeding. `missing` lists past seasons without any match (a
    first import that broke off); the next update fetches them."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=config.OVERDUE_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    n, since = conn.execute("SELECT COUNT(*), MIN(kickoff) FROM matches WHERE is_result = 0 AND kickoff < ?",
                            (cutoff,)).fetchone()
    imported = db.get_meta(conn, "imported_at")
    last = _utc(imported)
    stale = bool(n) and (last is None or now - last > timedelta(hours=config.STALE_IMPORT_HOURS))
    missing = missing_seasons(conn, season_of(now.strftime("%Y-%m-%d")))
    # Games with a real result (OpenLigaDB) but no xG: played for certain, so not
    # postponed - no xG source delivered them, however well the imports run.
    unrated, unrated_since = conn.execute(
        "SELECT COUNT(*), MIN(kickoff) FROM matches WHERE is_result = 0 AND goals_home IS NOT NULL "
        "AND goals_away IS NOT NULL").fetchone()
    unrated_seasons = [r[0] for r in conn.execute(
        "SELECT DISTINCT season FROM matches WHERE is_result = 0 AND goals_home IS NOT NULL "
        "AND goals_away IS NOT NULL ORDER BY season")]
    return {"overdue": n, "overdue_since": since, "imported_at": imported, "stale": stale,
            "missing": missing, "unrated": unrated, "unrated_since": unrated_since,
            "unrated_seasons": unrated_seasons}


def xg_sources(conn, season: int | None = None) -> list[tuple[str, int]]:
    """Where the xG of the rated games come from, most games first (of one season,
    or of all seasons)."""
    sql = "SELECT source, COUNT(*) FROM matches WHERE is_result = 1"
    args: list = []
    if season is not None:
        sql += " AND season = ?"
        args.append(season)
    return [(r[0], r[1]) for r in conn.execute(sql + " GROUP BY source ORDER BY COUNT(*) DESC, source", args)]


def unrated_played(conn, team: str) -> list[str]:
    """Kickoff days of the team's played games that still have no xG."""
    return [r[0][:10] for r in conn.execute(
        "SELECT kickoff FROM matches WHERE is_result = 0 AND goals_home IS NOT NULL AND goals_away IS NOT NULL "
        "AND (home = ? OR away = ?) ORDER BY kickoff", (team, team))]


def season_list(seasons: list[int]) -> str:
    """'2015/16', '2015/16 und 2017/18', '2017/18 bis 2025/26': runs of three or
    more seasons are shortened."""
    runs: list[list[int]] = []
    for s in sorted(seasons):
        if runs and s == runs[-1][-1] + 1:
            runs[-1].append(s)
        else:
            runs.append([s])
    items: list[str] = []
    for run in runs:
        if len(run) >= 3:
            items.append(f"{_season_label(run[0])} bis {_season_label(run[-1])}")
        else:
            items += [_season_label(s) for s in run]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " und " + items[-1]


def forecast_report(conn) -> dict | None:
    """Forecast quality without hindsight (walk-forward, stored by compute), with the
    in-sample total for comparison. Databases computed by an older version get the
    in-sample numbers ("walk_forward": False) until the next compute."""
    stored = db.get_meta(conn, "forecast") or {}
    walk = evaluate.from_json(stored.get("walk_forward"))
    if walk:
        inside = evaluate.from_json(stored.get("in_sample"))
        return {**walk, "walk_forward": True, "in_sample_total": inside["total"] if inside else None}
    rows = [{**dict(r), "buckets": json.loads(r["buckets"])} for r in conn.execute(
        "SELECT m.season, c.p_home, c.p_draw, c.p_away, c.buckets, c.xr_home, c.xr_away "
        "FROM matches m JOIN match_calc c ON c.match_id = m.id WHERE m.is_result = 1 AND c.xr_home IS NOT NULL")]
    if not rows:
        return None
    rep = evaluate.report(rows, evaluate.start_season(r["season"] for r in rows))
    return {**rep, "walk_forward": False, "in_sample_total": None} if rep else None


def meta(conn) -> dict:
    out = {k: db.get_meta(conn, k) for k in ("hfa", "computed_at", "imported_at", "warnings",
                                              "iterations", "histogram", "seasons")}
    out["freshness"] = freshness(conn)
    seasons = conn.execute("SELECT MAX(season) FROM matches WHERE is_result = 1").fetchone()[0]
    out["xg_season"] = seasons
    out["xg_sources"] = xg_sources(conn, seasons) if seasons is not None else []
    return out


season_label = _season_label
