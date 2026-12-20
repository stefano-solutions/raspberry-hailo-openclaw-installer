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
from datetime import datetime, timezone

from . import MatchRow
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
