"""Understat's own xG of finished seasons from xgtables.io's Understat archive.

xgtables.io publishes, per league and season, a fixtures file
    https://www.xgtables.io/history/bundesliga/<season>/fixtures.csv
with Understat's match id, date, score and the xG Understat published for the match
(home_published_xg, away_published_xg). Its robots.txt allows everything; the archive
ends with 2025/26 (understat.com has been down since November 2026).

Used for past seasons only, while understat.com does not answer: a played game without
xG gets Understat's values, and a game whose xG came from another model (xgscore.io)
is moved to Understat's, so a season keeps one xG model. A row counts only when it is
the same game: Understat id, or the pairing of that season, with the date within a day
and, where the real score is known, the same score. Values of the web-archive copies of
Understat, checked against this file for 2025/26, matched to the third decimal.
"""

import csv
import io
from datetime import date

from .. import db, manual, teams
from .http import Client, FetchError

BASE = "https://www.xgtables.io"
LEAGUE = "bundesliga"
SOURCE = "understat-xgtables"
REPLACE = ("xgscore.io",)        # xG of another model, moved to Understat's


def fetch(season: int, client: Client | None = None) -> list[dict]:
    client = client or Client()
    body = client.get(f"{BASE}/history/{LEAGUE}/{season}/fixtures.csv", headers={"Accept": "text/csv"}, retries=2)
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8", errors="replace"))))
    if not rows or "home_published_xg" not in rows[0]:
        raise RuntimeError("xgtables.io: unerwartetes Dateiformat")
    return rows


def _xg(row: dict) -> tuple[float, float] | None:
    for keys in (("home_published_xg", "away_published_xg"), ("home_xg", "away_xg")):
        try:
            xh, xa = float(row[keys[0]]), float(row[keys[1]])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= xh <= manual.MAX_XG and 0 <= xa <= manual.MAX_XG:
            return xh, xa
    return None


def _score(row: dict) -> tuple[int, int] | None:
    try:
        h, a = str(row.get("score", "")).split("-")
        return int(h), int(a)
    except ValueError:
        return None


def fill(conn, season: int, log=print, client: Client | None = None, rows: list[dict] | None = None) -> int:
    """Understat's xG for the season's played games without xG and for those with
    xgscore.io values. Returns how many games got Understat's values."""
    todo = conn.execute(
        "SELECT m.id, m.kickoff, m.home, m.away, m.goals_home, m.goals_away, m.is_result, m.source "
        "FROM matches m WHERE m.season = ? AND (m.is_result = 0 AND m.goals_home IS NOT NULL OR m.source IN (%s))"
        % ",".join("?" * len(REPLACE)), (season, *REPLACE)).fetchall()
    if not todo:
        return 0
    if rows is None:
        try:
            rows = fetch(season, client)
        except (FetchError, RuntimeError) as exc:
            log(f"xgtables.io {season}/{(season + 1) % 100:02d}: nicht verfügbar ({exc})")
            return 0
    by_id = {str(r.get("understat_id", "")): r for r in rows if r.get("understat_id")}
    by_pair = {(teams.resolve(r["home"])[0], teams.resolve(r["away"])[0]): r for r in rows if r.get("home")}
    filled = replaced = skipped = 0
    with db.transaction(conn):
        for m in todo:
            r = by_id.get(m["id"][3:]) if m["id"].startswith("us:") else None
            r = r or by_pair.get((m["home"], m["away"]))
            xg = _xg(r) if r else None
            if r is None or xg is None:
                skipped += 1
                continue
            try:
                far = abs((date.fromisoformat(r["date"][:10]) - date.fromisoformat(m["kickoff"][:10])).days) > 1
            except ValueError:
                far = True
            score = _score(r)
            known = m["goals_home"] is not None and m["goals_away"] is not None
            if far or score is None or (known and (m["goals_home"], m["goals_away"]) != score):
                skipped += 1
                continue
            if not known:
                conn.execute("UPDATE matches SET goals_home = ?, goals_away = ? WHERE id = ?", (*score, m["id"]))
            manual.set_xg(conn, m["id"], *xg, source=SOURCE)
            if m["is_result"]:
                replaced += 1
            else:
                filled += 1
    label = f"{season}/{(season + 1) % 100:02d}"
    log(f"xgtables.io {label}: {filled} Spiele mit Understat-xG nachgetragen"
        + (f", {replaced} von xgscore.io auf Understat umgestellt" if replaced else "")
        + (f", {skipped} ohne passenden Eintrag" if skipped else ""))
    return filled + replaced
