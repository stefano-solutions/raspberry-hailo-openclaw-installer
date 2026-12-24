"""OpenLigaDB (api.openligadb.de), a free open football database run by its
community. Two uses:

* the final 2. Bundesliga table, to know in which order promoted clubs finished
  (which relegated club's Elo they inherit);
* the Bundesliga fixture list with real results for a season (getmatchdata/bl1),
  used while Understat does not answer: the running season keeps its schedule and
  forecasts, and played games show up as played but still without xG.

OpenLigaDB has no xG. Its rows are therefore never results; store_matches keeps any
xG already stored for the same game.
"""

import json
import time
from datetime import datetime, timezone

from . import MatchRow
from .. import db, teams
from .http import Client

BASE = "https://api.openligadb.de"


def fetch_second_division_table(season: int, client: Client | None = None) -> list[str]:
    client = client or Client()
    body = client.get(f"{BASE}/getbltable/bl2/{season}")
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"OpenLigaDB: no 2. Bundesliga table for {season}")
    return [entry.get("teamName") or entry.get("shortName") or "" for entry in data]


def fetch_matches(season: int, client: Client | None = None) -> list[dict]:
    client = client or Client()
    data = json.loads(client.get(f"{BASE}/getmatchdata/bl1/{season}").decode("utf-8"))
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"OpenLigaDB: kein Bundesliga-Spielplan für {season}/{(season + 1) % 100:02d}")
    return data


def _kickoff(match: dict) -> str | None:
    """UTC like Understat's times; the local time only if no UTC time is given."""
    for key, utc in (("matchDateTimeUTC", True), ("matchDateTime", False)):
        text = str(match.get(key) or "").strip()
        if not text:
            continue
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        elif not utc:
            dt = _berlin_to_utc(dt)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    return None


def _berlin_to_utc(dt: datetime) -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return dt.replace(tzinfo=ZoneInfo("Europe/Berlin")).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:   # no time zone data on this machine: keep the local time
        return dt


def _goals(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def final_score(match: dict) -> tuple[int | None, int | None]:
    """Goals after full time ("Endergebnis", result type 2), else the last result
    listed; (None, None) for a game not finished."""
    if not match.get("matchIsFinished"):
        return None, None
    results = [r for r in match.get("matchResults") or [] if isinstance(r, dict)]
    final = [r for r in results if r.get("resultTypeID") == 2] or \
        sorted(results, key=lambda r: r.get("resultOrderID") or 0)[-1:]
    if not final:
        return None, None
    return _goals(final[0].get("pointsTeam1")), _goals(final[0].get("pointsTeam2"))


def matchdays(data: list) -> list[tuple[str, str, int]]:
    """(home key, away key, official matchday) of every game of a season."""
    out = []
    for m in data:
        try:
            names = m["team1"]["teamName"], m["team2"]["teamName"]
            number = int(m["group"]["groupOrderID"])
        except (KeyError, TypeError, ValueError):
            continue
        if 1 <= number <= 34:
            out.append((teams.resolve(names[0])[0], teams.resolve(names[1])[0], number))
    return out


def fill_matchdays(conn, log=print, client: Client | None = None, pause: float = 1.0) -> int:
    """Store the official matchdays of every season that lacks some; asks only for those."""
    lacking = [r[0] for r in conn.execute(
        "SELECT m.season FROM matches m LEFT JOIN matchdays d ON d.season = m.season AND d.home = m.home "
        "AND d.away = m.away WHERE d.number IS NULL GROUP BY m.season ORDER BY m.season")]
    stored = 0
    for i, season in enumerate(lacking):
        if i:
            time.sleep(pause)
        try:
            rows = matchdays(fetch_matches(season, client))
        except Exception as exc:         # network or format: the next update asks again
            log(f"OpenLigaDB: Spieltage {season}/{(season + 1) % 100:02d} nicht verfügbar: {exc}")
            continue
        with db.transaction(conn):
            conn.executemany("INSERT OR REPLACE INTO matchdays VALUES(?,?,?,?)", [(season, *r) for r in rows])
        stored += len(rows)
    if stored:
        log(f"OpenLigaDB: offizielle Spieltage für {stored} Spiele")
    return stored


def parse_matches(data: list, season: int) -> list[MatchRow]:
    if not isinstance(data, list):
        raise RuntimeError("OpenLigaDB: unerwartetes Datenformat (keine Liste von Spielen)")
    rows = []
    for m in data:
        if not isinstance(m, dict) or m.get("matchID") is None:
            continue
        home = str((m.get("team1") or {}).get("teamName") or "").strip()
        away = str((m.get("team2") or {}).get("teamName") or "").strip()
        kickoff = _kickoff(m)
        if not (home and away and kickoff):
            continue
        goals_h, goals_a = final_score(m)
        rows.append(MatchRow(id=f"oldb:{m['matchID']}", season=season, kickoff=kickoff, home_name=home,
                             away_name=away, is_result=False, xg_home=None, xg_away=None,
                             goals_home=goals_h, goals_away=goals_a, source="openligadb"))
    return rows
