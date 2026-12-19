"""CSV import for any other xG source: an Understat archive, a paid API's export, own tables.

The header decides which column is which. Besides the names `xgelo export` writes
(date or kickoff, home, away, xg_home, xg_away, goals_home, goals_away, is_result, id,
source) the usual spellings of other tools are understood: home_team/away_team and
home_xg/away_xg (soccerdata, worldfootballR), h_team/a_team, HomeTeam/AwayTeam with
FTHG/FTAG, Heim/Gast, and the old FBref fixture list with its two "xG" columns
(Home, xG, Score, xG, Away). Delimiter ',' or ';', decimal comma accepted. Dates as
2020-09-18, 2020-09-18 18:30, ISO 8601 with an offset (stored in UTC, like Understat's
own times), 18.09.2020 or 18/09/2020, optionally with a separate time column. The
season follows from the date (1 July boundary). Example:
    date,home,away,xg_home,xg_away
    2020-09-18,Bayern Munich,Schalke 04,4.17,0.47
An id that already carries a source prefix ("us:14090", as written by `xgelo export`)
is kept as it is, so an exported file imports onto the same rows.
"""

import csv
import hashlib
import io
import math
import re
from datetime import datetime, timezone

from . import MatchRow, season_of

ALIASES = {
    "kickoff": ("kickoff", "date", "datetime", "date_time", "match_date", "utc_date", "date_gmt",
                "timestamp", "date_unix", "datum", "anstoss"),
    "time": ("time", "uhrzeit", "zeit"),
    "home": ("home", "home_team", "hometeam", "h_team", "h_title", "team_home", "home_team_name", "heim"),
    "away": ("away", "away_team", "awayteam", "a_team", "a_title", "team_away", "away_team_name", "gast"),
    "xg_home": ("xg_home", "home_xg", "h_xg", "xg_h", "home_expected_goals", "team_a_xg", "xg_heim"),
    "xg_away": ("xg_away", "away_xg", "a_xg", "xg_a", "away_expected_goals", "team_b_xg", "xg_gast"),
    "goals_home": ("goals_home", "home_goals", "h_goals", "goals_h", "home_score", "fthg",
                   "home_team_goal_count"),
    "goals_away": ("goals_away", "away_goals", "a_goals", "goals_a", "away_score", "ftag",
                   "away_team_goal_count"),
    "score": ("score", "result", "ergebnis"),
    "is_result": ("is_result", "isresult"),
    "id": ("id", "match_id", "game_id"),
    "source": ("source", "quelle"),
}
_LOOKUP = {alias: field for field, names in ALIASES.items() for alias in names}
REQUIRED = {"kickoff": "Datum", "home": "Heimteam", "away": "Gastteam",
            "xg_home": "xG Heim", "xg_away": "xG Gast"}
_DATE_ONLY = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d.%m.%y", "%d/%m/%y")
_WITH_TIME = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
              "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%b %d %Y - %I:%M%p")


def _norm(name: str) -> str:
    return re.sub(r"[^0-9a-zäöü]+", "_", name.strip().lower()).strip("_")


def columns(header: list[str]) -> dict[str, int]:
    """Field -> column index. A repeated "xG" (FBref: Home, xG, Score, xG, Away, or
    pandas' xG / xG.1) means home first, away second."""
    found: dict[str, int] = {}
    plain_xg = []
    for i, raw in enumerate(header):
        name = _norm(raw or "")
        if name in ("xg", "xg_1"):
            plain_xg.append(i)
        elif name in _LOOKUP and _LOOKUP[name] not in found:
            found[_LOOKUP[name]] = i
    if len(plain_xg) == 2:
        found.setdefault("xg_home", plain_xg[0])
        found.setdefault("xg_away", plain_xg[1])
    return found


def _float(v):
    v = (v or "").strip().replace(",", ".")
    try:
        x = float(v)
    except ValueError:
        return None
    return x if math.isfinite(x) and x >= 0 else None


def _int(v):
    x = _float(v)
    return int(x) if x is not None else None


def kickoff_of(date: str, time: str = "") -> str | None:
    """'YYYY-MM-DD HH:MM:SS' from the spellings above, None if unreadable. A date
    without a time gets 15:30, the classic Saturday kick-off."""
    date, time = (date or "").strip(), (time or "").strip()
    if re.fullmatch(r"\d{9,11}", date):          # Unix timestamp (FootyStats and others)
        return datetime.fromtimestamp(int(date), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", time) and re.fullmatch(r"[\d./-]{6,10}", date):
        date = f"{date} {time[:5]}"
    try:
        dt = datetime.fromisoformat(date.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        if len(date) == 10:
            dt = dt.replace(hour=15, minute=30)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    for fmt in _WITH_TIME + _DATE_ONLY:
        try:
            dt = datetime.strptime(date, fmt)
        except ValueError:
            continue
        if fmt in _DATE_ONLY:
            dt = dt.replace(hour=15, minute=30)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    return None


def parse_csv(text: str, source: str = "csv", skipped: list | None = None) -> list[MatchRow]:
    """Match rows from CSV text. Lines without a readable date or club are left out;
    their line numbers go into `skipped` if a list is passed."""
    sample = text[:2048]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    header = next(reader, None) or []
    col = columns(header)
    missing = [label for field, label in REQUIRED.items() if field not in col]
    if missing:
        shown = ", ".join(h.strip() for h in header if h and h.strip())[:200] or "keine"
        raise RuntimeError(f"CSV ohne Spalte(n) für {', '.join(missing)} – gefunden: {shown}")
    rows = []
    for line, values in enumerate(reader, start=2):
        if not any(v.strip() for v in values):
            continue
        rec = {field: (values[i].strip() if i < len(values) else "") for field, i in col.items()}
        kickoff = kickoff_of(rec["kickoff"], rec.get("time", ""))
        if kickoff is None or not rec["home"] or not rec["away"]:
            if skipped is not None:
                skipped.append(line)
            continue
        xg_h, xg_a = _float(rec["xg_home"]), _float(rec["xg_away"])
        goals_h, goals_a = _int(rec.get("goals_home")), _int(rec.get("goals_away"))
        score = re.fullmatch(r"(\d+)\s*[-–:]\s*(\d+)", rec.get("score", ""))
        if score and goals_h is None and goals_a is None:
            goals_h, goals_a = int(score[1]), int(score[2])
        ident = rec.get("id") or hashlib.sha1(
            f"{kickoff[:10]}|{rec['home']}|{rec['away']}".encode()).hexdigest()[:16]
        flag = rec.get("is_result", "").lower()
        rows.append(MatchRow(
            id=ident if ":" in ident else f"{source}:{ident}", season=season_of(kickoff),
            kickoff=kickoff, home_name=rec["home"], away_name=rec["away"],
            is_result=xg_h is not None and xg_a is not None and flag not in ("0", "false", "nein", "no"),
            xg_home=xg_h, xg_away=xg_a, goals_home=goals_h, goals_away=goals_a,
            source=rec.get("source") or source,
        ))
    return rows


def read_text(path: str) -> str:
    """File content as text: UTF-8 (with or without BOM), else Windows-1252 as Excel
    writes it in Germany."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise RuntimeError(f"CSV-Datei nicht lesbar: {path} ({exc.strerror or exc})") from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")
