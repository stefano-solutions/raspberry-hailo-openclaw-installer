"""Copies of Understat in the Internet Archive (web.archive.org): free, and the very
numbers the live site showed. Used for the seasons understat.com does not deliver;
the site has been down since 2 November 2026.

The public CDX API lists the archived copies of an address,
    https://web.archive.org/cdx/search/cdx?url=<address>&output=json&...
and https://web.archive.org/web/<timestamp>id_/<address> returns one copy unchanged.
Per season two addresses are looked up: the data address (getLeagueData) and the
league page, whose older versions embed the match list (datesData). Of each, the
newest copies are tried until one holds a match list (error pages and the "We will
come back soon" notice do not); of the two, the copy with more played games wins.
Rows keep Understat's ids, so the live site takes them over again once it is back.
An archive that cannot be reached at all ends the lookup at once, and after two
seasons in a row the run leaves the rest for the next one, as the Understat import does.
"""

import json
import time
import urllib.parse
from dataclasses import replace
from datetime import datetime

from . import MatchRow
from .http import BACKOFF, Client, FetchError
from .understat import BASE, LEAGUE, _label, parse_embedded_dates, parse_matches

ARCHIVE = "https://web.archive.org"
TRIES = 3          # newest copies tried per address and run
SOURCE = "understat-archiv"


def captures(address: str, client: Client) -> list[tuple[str, str]]:
    """(timestamp, archived address) of the copies with status 200, newest first."""
    query = urllib.parse.urlencode({"url": address, "output": "json", "fl": "timestamp,original",
                                    "filter": "statuscode:200", "collapse": "digest"})
    body = client.get(f"{ARCHIVE}/cdx/search/cdx?{query}").decode("utf-8", errors="replace").strip()
    data = json.loads(body) if body else []
    found = [(str(r[0]), str(r[1])) for r in data[1:] if isinstance(r, list) and len(r) >= 2]
    return sorted(found, reverse=True)


def _dates(body: bytes, kind: str) -> list | None:
    text = body.decode("utf-8", errors="replace")
    try:
        if kind == "data":
            data = json.loads(text)
            dates = data.get("dates") if isinstance(data, dict) else None
        else:
            dates = parse_embedded_dates(text)
    except (RuntimeError, ValueError):
        return None
    if isinstance(dates, list) and dates and all(isinstance(m, dict) for m in dates):
        return dates
    return None


def _played(dates: list) -> int:
    return sum(m.get("isResult") in (True, "true", 1, "1") for m in dates)


def fetch_season(season: int, client: Client, sleep=None) -> tuple[list, str]:
    """Match list of the best archived copy of a season and the copy's timestamp.
    FetchError when the archive is not reachable or asks for a pause, RuntimeError
    when it answered but holds no usable copy."""
    sleep = sleep or time.sleep
    best: tuple[int, str, list] | None = None
    asked = looked_up = 0
    refused: FetchError | None = None
    for kind, address in (("data", f"{BASE}/getLeagueData/{LEAGUE}/{season}"),
                          ("page", f"{BASE}/league/{LEAGUE}/{season}")):
        if asked:
            sleep(1.0)
        asked += 1
        try:
            found = captures(address, client)
        except FetchError as exc:
            if exc.status in BACKOFF or exc.status is None:    # a pause, or no connection at all
                raise
            refused = exc
            continue
        except ValueError:      # not the CDX answer we know
            continue
        looked_up += 1
        for timestamp, original in found[:TRIES]:
            sleep(1.0)
            try:
                body = client.get(f"{ARCHIVE}/web/{timestamp}id_/{original}", retries=2)
            except FetchError as exc:
                if exc.status in BACKOFF:
                    raise
                continue
            dates = _dates(body, kind)
            if dates is None:
                continue
            candidate = (_played(dates), timestamp, dates)
            if best is None or candidate[:2] > best[:2]:
                best = candidate
            break
    if best is None:
        if refused is not None and not looked_up:
            raise refused
        raise RuntimeError("keine verwertbare Understat-Kopie im Webarchiv")
    return best[2], best[1]


def _day(timestamp: str) -> str:
    try:
        return datetime.strptime(timestamp[:8], "%Y%m%d").strftime("%d.%m.%Y")
    except ValueError:
        return timestamp


def import_seasons(seasons, log=print, pause: float = 2.0, client: Client | None = None,
                   sleep=None) -> tuple[list[MatchRow], list[int]]:
    """Like understat.import_seasons, from the archive. Stops for this run when the
    archive asks for a pause. Returns (rows, failed seasons)."""
    client = client or Client()
    sleep = sleep or time.sleep
    rows: list[MatchRow] = []
    failed: list[int] = []
    streak = 0
    for i, season in enumerate(seasons):
        if i:
            sleep(pause)
        try:
            dates, timestamp = fetch_season(season, client, sleep)
            parsed = [replace(r, source=SOURCE) for r in parse_matches(dates, season)]
        except FetchError as exc:
            failed.append(season)
            if exc.status in BACKOFF:
                log(f"Webarchiv bittet um eine Pause (HTTP {exc.status}) – die übrigen Saisons folgen "
                    "beim nächsten Lauf.")
                failed.extend(seasons[i + 1:])
                break
            log(f"Webarchiv {_label(season)}: nicht erreichbar ({exc})")
            streak += 1
            if streak >= 2 and i + 1 < len(seasons):
                log("Webarchiv zwei Saisons in Folge nicht erreichbar – die übrigen Saisons folgen beim "
                    "nächsten Lauf.")
                failed.extend(seasons[i + 1:])
                break
            continue
        except (RuntimeError, ValueError, KeyError, TypeError) as exc:
            failed.append(season)
            streak = 0
            log(f"Webarchiv {_label(season)}: {exc}")
            continue
        streak = 0
        done = sum(r.is_result for r in parsed)
        log(f"Webarchiv {_label(season)}: Understat-Kopie vom {_day(timestamp)}, "
            f"{len(parsed)} Spiele, {done} mit xG")
        rows.extend(parsed)
    return rows, failed
