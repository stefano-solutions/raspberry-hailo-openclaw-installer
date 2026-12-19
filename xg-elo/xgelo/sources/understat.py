"""Understat (understat.com) - free xG data for the Bundesliga since 2014/15.

Since 2025 the league pages load their data from an XHR endpoint:
    GET https://understat.com/getLeagueData/Bundesliga/<season>
    header X-Requested-With: XMLHttpRequest, cookies from the homepage
returning {"dates": [...], "teams": {...}, "players": [...]}. Older page
versions embedded the same match list as `datesData = JSON.parse('...')`;
that is kept as a fallback.
"""

import codecs
import html
import json
import re
import time

from . import MatchRow
from .http import BACKOFF, Client, FetchError

BASE = "https://understat.com"
LEAGUE = "Bundesliga"


def fetch_season(season: int, client: Client | None = None) -> list[dict]:
    client = client or Client()
    if BASE not in client.primed:   # once per run, even if the site sets no cookie
        client.primed.add(BASE)
        try:  # cookies only; the data request below decides whether the site is reachable
            client.get(BASE + "/", retries=1)
        except RuntimeError:
            pass
    referer = f"{BASE}/league/{LEAGUE}/{season}"
    try:
        body = client.get(f"{BASE}/getLeagueData/{LEAGUE}/{season}",
                          headers={"X-Requested-With": "XMLHttpRequest", "Referer": referer})
        data = json.loads(body.decode("utf-8"))
        if isinstance(data, dict) and isinstance(data.get("dates"), list):
            return data["dates"]
    except FetchError as exc:
        if exc.status in BACKOFF:   # asked to slow down: do not try the page right away
            raise
    except (RuntimeError, ValueError):
        pass
    page = client.get(referer).decode("utf-8", errors="replace")
    return parse_embedded_dates(page)


def parse_embedded_dates(page: str) -> list[dict]:
    m = re.search(r"datesData\s*=\s*JSON\.parse\('(.*?)'\)", page, re.S)
    if not m:
        raise RuntimeError("Understat: neither getLeagueData nor datesData available")
    raw = codecs.escape_decode(m.group(1).encode("utf-8"))[0].decode("utf-8")
    return json.loads(raw)   # shape checked in parse_matches


def _num(value, cast):
    if value in (None, "", "null"):
        return None
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def parse_matches(raw: list[dict], season: int) -> list[MatchRow]:
    if not isinstance(raw, list) or not all(isinstance(m, dict) for m in raw):
        raise RuntimeError("Understat: unerwartetes Datenformat (keine Liste von Spielen)")
    rows = []
    for m in raw:
        is_result = m.get("isResult") in (True, "true", 1, "1")
        xg = m.get("xG") or {}
        goals = m.get("goals") or {}
        xg_h, xg_a = _num(xg.get("h"), float), _num(xg.get("a"), float)
        if not is_result:
            xg_h = xg_a = None
        rows.append(MatchRow(
            id=f"us:{m['id']}",
            season=season,
            kickoff=str(m.get("datetime", ""))[:19],
            home_name=html.unescape(m["h"]["title"]),
            away_name=html.unescape(m["a"]["title"]),
            is_result=is_result and xg_h is not None and xg_a is not None,
            xg_home=xg_h,
            xg_away=xg_a,
            goals_home=_num(goals.get("h"), int) if is_result else None,
            goals_away=_num(goals.get("a"), int) if is_result else None,
            source="understat",
        ))
    return rows


def _label(season: int) -> str:
    return f"{season}/{(season + 1) % 100:02d}"


def import_seasons(seasons, log=print, pause: float = 1.5,
                   client: Client | None = None) -> tuple[list[MatchRow], list[int]]:
    """Fetch several seasons with a pause of `pause` seconds between them.
    A failing season is logged and skipped. After two failures in a row (site
    down or blocked), or as soon as Understat asks to slow down (HTTP 429/503),
    the remaining seasons are left for the next run.
    Returns (rows, failed seasons)."""
    client = client or Client()
    rows: list[MatchRow] = []
    failed: list[int] = []
    streak = 0
    halted = False
    for i, season in enumerate(seasons):
        if halted:
            failed.append(season)
            continue
        if i:
            time.sleep(pause)
        try:
            parsed = parse_matches(fetch_season(season, client), season)
        except (RuntimeError, ValueError, KeyError, TypeError) as exc:
            log(f"Understat {_label(season)}: FEHLER {exc}")
            failed.append(season)
            streak += 1
            status = getattr(exc, "status", None)
            if status in BACKOFF:
                halted = True
                reason = f"Understat bittet um eine Pause (HTTP {status})"
            elif streak >= 2:
                halted = True
                reason = "Zwei Saisons in Folge fehlgeschlagen"
            if halted and i + 1 < len(seasons):
                log(f"{reason} – die übrigen Saisons folgen beim nächsten Lauf.")
            continue
        streak = 0
        done = sum(r.is_result for r in parsed)
        log(f"Understat {_label(season)}: {len(parsed)} Spiele, {done} mit xG")
        rows.extend(parsed)
    return rows, failed
