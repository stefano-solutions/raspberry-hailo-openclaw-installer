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
is kept as it is, so an exported file imports onto the same rows. A column
`understat_id` (xGTables' free Understat archive) becomes the same "us:" id the live
Understat import uses. Any other layout can be named by hand: `mapping` takes
{field: column header}, e.g. {"xg_home": "Heim xG"}; "-" as the header ignores a
column that was recognised. Files can also be links.

Files with one row per club and game work as well: Understat's team history (h_a,
xG, xGA, scored, missed, date, team; e.g. understat_per_game.csv, 2014-2019) or match
logs with an opponent column (Venue, Opponent, xG, xGA, GF, GA). Without an opponent
the two rows of a game are paired by kick-off and mirrored values: one side's xG is
the other side's xGA. A competition column (league, Comp, Div) keeps only Bundesliga
rows, so a file with several leagues or with cup games imports cleanly.
"""

import csv
import hashlib
import io
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from .. import teams
from . import MatchRow, season_of

ALIASES = {
    "kickoff": ("kickoff", "date", "datetime", "date_time", "match_date", "utc_date", "date_gmt",
                "kickoff_utc", "kickoff_time", "date_utc", "datetime_utc", "utc_datetime",
                "match_datetime", "start_time", "starting_at", "timestamp", "date_unix", "datum",
                "anstoss"),
    "time": ("time", "uhrzeit", "zeit"),
    "home": ("home", "home_team", "hometeam", "h_team", "h_title", "team_home", "home_team_name",
             "home_name", "home_club", "team1", "heim", "heimteam", "heimmannschaft", "heimverein"),
    "away": ("away", "away_team", "awayteam", "a_team", "a_title", "team_away", "away_team_name",
             "away_name", "away_club", "team2", "gast", "gastteam", "gastmannschaft", "gastverein"),
    "xg_home": ("xg_home", "home_xg", "h_xg", "xg_h", "home_team_xg", "home_expected_goals", "team_a_xg",
                "team1_xg", "xgoals_home", "home_xgoals", "xg_heim", "heim_xg"),
    "xg_away": ("xg_away", "away_xg", "a_xg", "xg_a", "away_team_xg", "away_expected_goals", "team_b_xg",
                "team2_xg", "xgoals_away", "away_xgoals", "xg_gast", "gast_xg"),
    "goals_home": ("goals_home", "home_goals", "h_goals", "goals_h", "home_score", "score_home", "fthg",
                   "home_team_goals", "home_team_goal_count", "tore_heim"),
    "goals_away": ("goals_away", "away_goals", "a_goals", "goals_a", "away_score", "score_away", "ftag",
                   "away_team_goals", "away_team_goal_count", "tore_gast"),
    "score": ("score", "result", "ergebnis"),
    "is_result": ("is_result", "isresult"),
    "id": ("id", "match_id", "game_id"),
    "understat_id": ("understat_id", "us_id"),
    "source": ("source", "quelle"),
    "league": ("comp", "competition", "wettbewerb", "tournament", "league", "league_name", "liga",
               "div", "division"),
    # one row per club and game
    "team": ("team", "club", "verein", "squad", "team_name", "mannschaft"),
    "side": ("h_a", "home_away", "venue", "side", "heim_auswärts"),
    "opponent": ("opponent", "opponent_team", "opp", "gegner"),
    "xg_for": ("xg_for", "xgf", "team_xg", "xg_team"),
    "xg_against": ("xga", "xg_against", "xg_conceded", "xgagainst", "xg_gegen"),
    "goals_for": ("scored", "gf", "goals_for", "tore_für"),
    "goals_against": ("missed", "ga", "goals_against", "conceded", "gegentore"),
}
_LOOKUP = {alias: field for field, names in ALIASES.items() for alias in names}
REQUIRED = {"kickoff": "Datum", "home": "Heimteam", "away": "Gastteam",
            "xg_home": "xG Heim", "xg_away": "xG Gast"}
TEAM_REQUIRED = {"kickoff": "Datum", "team": "Verein", "side": "Heim/Auswärts (h_a, Venue)",
                 "xg_for": "xG", "xg_against": "xGA"}
MIRROR = 0.0051     # one side's xG against the other's xGA: equal up to rounding to 2 decimals
_DATE_ONLY = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d.%m.%y", "%d/%m/%y")
_WITH_TIME = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
              "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%b %d %Y - %I:%M%p")


def _norm(name: str) -> str:
    return re.sub(r"[^0-9a-zäöü]+", "_", name.strip().lower()).strip("_")


def parse_mapping(text: str | None) -> dict[str, str]:
    """'xg_home=Heim xG, xg_away=Gast xG' -> {field: header}, fields checked."""
    mapping: dict[str, str] = {}
    for part in (text or "").split(","):
        if not part.strip():
            continue
        field, sep, column = part.partition("=")
        field = field.strip().lower()
        if not sep or not column.strip() or field not in ALIASES:
            raise RuntimeError(f"--map: „{part.strip()}“ nicht verstanden. Erwartet wird Feld=Spalte, "
                               f"Felder: {', '.join(ALIASES)}")
        mapping[field] = column.strip()
    return mapping


def columns(header: list[str], mapping: dict[str, str] | None = None) -> dict[str, int]:
    """Field -> column index. A repeated "xG" (FBref: Home, xG, Score, xG, Away, or
    pandas' xG / xG.1) means home first, away second; a single one next to xGA is
    the club's own xG. Of several competition columns the per-game one (Comp) wins
    over the season's league. `mapping` overrides, "-" drops a field."""
    found: dict[str, int] = {}
    plain_xg = []
    league_rank = len(ALIASES["league"])
    for i, raw in enumerate(header):
        name = _norm(raw or "")
        if name in ("xg", "xg_1"):
            plain_xg.append(i)
        elif _LOOKUP.get(name) == "league":
            if ALIASES["league"].index(name) < league_rank:
                found["league"], league_rank = i, ALIASES["league"].index(name)
        elif name in _LOOKUP and _LOOKUP[name] not in found:
            found[_LOOKUP[name]] = i
    if len(plain_xg) == 2:
        found.setdefault("xg_home", plain_xg[0])
        found.setdefault("xg_away", plain_xg[1])
    elif len(plain_xg) == 1:
        found.setdefault("xg_for", plain_xg[0])
    names = [_norm(h or "") for h in header]
    for field, column in (mapping or {}).items():
        if column == "-":
            found.pop(field, None)
            continue
        if _norm(column) not in names:
            raise RuntimeError(f"Spalte „{column}“ (für {field}) fehlt in der Kopfzeile")
        found[field] = names.index(_norm(column))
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


_OTHER_LEVEL = re.compile(r"(^|_)(2|3|ii|iii|w)(_|$)")


def league_kind(label: str) -> bool | None:
    """True for a label of the Bundesliga (Bundesliga, GER-Bundesliga, 1. Bundesliga,
    D1, bl1), False for any other competition (2. Bundesliga, Frauen-Bundesliga,
    Austria's Bundesliga, EPL, DFB-Pokal …), None without information (empty, an id)."""
    n = _norm(label)
    if not n or n.isdigit():
        return None
    n = re.sub(r"(19|20)\d\d(_\d{2,4})?", "", n).strip("_")     # "Bundesliga 2020/21"
    if n in ("d1", "bl1", "ger1", "ger_1", "de1", "de_1", "germany_1"):
        return True
    if "bundesliga" not in n or any(w in n for w in ("frauen", "women", "austria", "österreich",
                                                        "oesterreich", "osterreich", "schweiz", "swiss")):
        return False
    return not _OTHER_LEVEL.search(n.replace("bundesliga", "_")) and not re.search(r"(^|_)aut?(_|$)", n)


def parse_csv(text: str, source: str = "csv", skipped: list | None = None,
              mapping: dict[str, str] | None = None, report: dict | None = None) -> list[MatchRow]:
    """Match rows from CSV text, one row per game or one per club and game. Lines
    without a readable date or club are left out; their line numbers go into
    `skipped` if a list is passed. `report` receives "layout" ("match"/"team") and,
    where it happened, "other_leagues" {label: rows}, "unpaired" and "no_xg" counts."""
    sample = text[:2048]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    header = next(reader, None) or []
    col = columns(header, mapping)
    report = {} if report is None else report
    skipped = [] if skipped is None else skipped
    if all(field in col for field in REQUIRED):
        report["layout"] = "match"
    elif all(field in col for field in TEAM_REQUIRED):
        report["layout"] = "team"
    else:
        missing = [label for field, label in REQUIRED.items() if field not in col]
        shown = ", ".join(h.strip() for h in header if h and h.strip())[:200] or "keine"
        raise RuntimeError(f"CSV ohne Spalte(n) für {', '.join(missing)} – gefunden: {shown}. Dateien mit "
                           "einer Zeile je Verein und Spiel brauchen Datum, Verein, h_a (oder Venue), xG und xGA")
    records, others = [], Counter()
    for line, values in enumerate(reader, start=2):
        if not any(v.strip() for v in values):
            continue
        rec = {field: (values[i].strip() if i < len(values) else "") for field, i in col.items()}
        if "league" in rec and league_kind(rec["league"]) is False:
            others[rec["league"]] += 1
            continue
        records.append((line, rec))
    if others:
        report["other_leagues"] = dict(others)
        if not records:
            labels = ", ".join(label for label, _ in others.most_common(6))
            raise RuntimeError(f"Keine Zeile ist als Bundesliga erkennbar (Spalte „{header[col['league']].strip()}“: "
                               f"{labels}). Ist es doch die Bundesliga: --map league=-")
    if report["layout"] == "team":
        return _team_rows(records, source, skipped, report, "opponent" in col)
    return _match_rows(records, source, skipped)


def _match_rows(records, source: str, skipped: list) -> list[MatchRow]:
    rows = []
    for line, rec in records:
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
        if rec.get("understat_id", "").isdigit():
            ident = "us:" + rec["understat_id"]
        flag = rec.get("is_result", "").lower()
        rows.append(MatchRow(
            id=ident if ":" in ident else f"{source}:{ident}", season=season_of(kickoff),
            kickoff=kickoff, home_name=rec["home"], away_name=rec["away"],
            is_result=xg_h is not None and xg_a is not None and flag not in ("0", "false", "nein", "no"),
            xg_home=xg_h, xg_away=xg_a, goals_home=goals_h, goals_away=goals_a,
            source=rec.get("source") or source,
        ))
    return rows


def _side(value: str) -> str | None:
    n = _norm(value)
    if n in ("h", "home", "heim", "heimspiel", "zuhause"):
        return "h"
    if n in ("a", "away", "gast", "auswärts", "auswaerts", "auswärtsspiel"):
        return "a"
    return None                       # "Neutral" and the like: not a league game


def _fits(h: dict, a: dict) -> bool:
    """Could `h` (a home row) and `a` (an away row) be the two halves of one game?"""
    return (abs(h["xg"] - a["xga"]) <= MIRROR and abs(h["xga"] - a["xg"]) <= MIRROR
            and (h["gf"] is None or a["ga"] is None or h["gf"] == a["ga"])
            and (h["ga"] is None or a["gf"] is None or h["ga"] == a["gf"]))


def _team_rows(records, source: str, skipped: list, report: dict, with_opponent: bool) -> list[MatchRow]:
    """Games from rows per club and game: straight from the opponent column if there
    is one, else by pairing each home row with the one away row at the same kick-off
    whose values mirror it. Rows that stay alone or ambiguous are counted, not guessed."""
    entries, seen = [], set()
    for line, rec in records:
        kickoff = kickoff_of(rec["kickoff"], rec.get("time", ""))
        side = _side(rec["side"])
        if kickoff is None or not rec["team"] or side is None:
            skipped.append(line)
            continue
        xg, xga = _float(rec["xg_for"]), _float(rec["xg_against"])
        if xg is None or xga is None:
            report["no_xg"] = report.get("no_xg", 0) + 1
            continue
        e = {"kickoff": kickoff, "team": rec["team"], "side": side, "xg": xg, "xga": xga,
             "gf": _int(rec.get("goals_for")), "ga": _int(rec.get("goals_against")),
             "opponent": rec.get("opponent", ""), "source": rec.get("source") or source}
        key = tuple(e[k] for k in ("kickoff", "team", "side", "xg", "xga", "gf", "ga", "opponent"))
        if key not in seen:                       # the same row twice is one row
            seen.add(key)
            entries.append(e)
    pairs, unpaired = [], 0
    if with_opponent:
        games: dict = {}
        for e in entries:
            if not e["opponent"]:
                unpaired += 1
                continue
            mirror = {"kickoff": e["kickoff"], "team": e["opponent"], "side": "a" if e["side"] == "h" else "h",
                      "xg": e["xga"], "xga": e["xg"], "gf": e["ga"], "ga": e["gf"], "source": e["source"]}
            h, a = (e, mirror) if e["side"] == "h" else (mirror, e)
            key = (e["kickoff"][:10], teams.resolve(h["team"])[0], teams.resolve(a["team"])[0])
            if key not in games or e["side"] == "h":       # the home club's own row wins
                games[key] = (h, a)
        pairs = list(games.values())
    else:
        groups: dict = defaultdict(lambda: ([], []))
        for e in entries:
            groups[e["kickoff"]][e["side"] == "a"].append(e)
        for homes, aways in groups.values():
            progress = True
            while progress:
                progress = False
                for h in list(homes):
                    fits = [a for a in aways if _fits(h, a)]
                    if len(fits) == 1 and sum(_fits(x, fits[0]) for x in homes) == 1:
                        pairs.append((h, fits[0]))
                        homes.remove(h)
                        aways.remove(fits[0])
                        progress = True
            unpaired += len(homes) + len(aways)
    if unpaired:
        report["unpaired"] = unpaired
    rows = []
    for h, a in sorted(pairs, key=lambda p: p[0]["kickoff"]):
        ident = hashlib.sha1(f"{h['kickoff'][:10]}|{h['team']}|{a['team']}".encode()).hexdigest()[:16]
        rows.append(MatchRow(
            id=f"{source}:{ident}", season=season_of(h["kickoff"]), kickoff=h["kickoff"],
            home_name=h["team"], away_name=a["team"], is_result=True,
            xg_home=h["xg"], xg_away=a["xg"],
            goals_home=h["gf"] if h["gf"] is not None else a["ga"],
            goals_away=h["ga"] if h["ga"] is not None else a["gf"],
            source=h["source"]))
    return rows


def read_text(path: str, client=None) -> str:
    """File or link content as text: UTF-8 (with or without BOM), else Windows-1252
    as Excel writes it in Germany."""
    if re.match(r"https?://", path, re.I):
        from .http import Client
        raw = (client or Client()).get(path, headers={"Accept": "text/csv, text/plain;q=0.9, */*;q=0.5"})
        if raw.lstrip()[:1] == b"<":
            raise RuntimeError(f"{path} liefert eine Webseite statt einer CSV-Datei – "
                               "bitte den Link der CSV-Datei selbst nehmen")
    else:
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as exc:
            raise RuntimeError(f"CSV-Datei nicht lesbar: {path} ({exc.strerror or exc})") from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")
