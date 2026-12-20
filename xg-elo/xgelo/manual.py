"""xG entered by hand, for games no free source delivers (Understat down): read the
end-of-match values off any site that shows them and type them in. Stored with the
source "manuell"; a later delivery from Understat for the same game replaces them."""

import re
from datetime import datetime, timedelta, timezone

from . import db, teams

SOURCE = "manuell"
GAME_OVER = timedelta(hours=2)   # a game counts as played this long after kick-off
MAX_XG = 15.0


def local_time(kickoff: str) -> str:
    """'Sa 13.12.2026 15:30' in German time (stored times are UTC)."""
    dt = datetime.strptime(kickoff[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        dt = dt.astimezone(ZoneInfo("Europe/Berlin"))
    except Exception:   # no time zone data: show UTC
        pass
    return ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")[dt.weekday()] + dt.strftime(" %d.%m.%Y %H:%M")


def parse_pair(text: str) -> tuple[float, float] | None:
    """'1,8 0,6', '1.8:0.6', '1,8-0,6', '1.8,0.6' -> (1.8, 0.6); None if unreadable."""
    t = (text or "").strip()
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(?:[\s:;/-]|,(?=\s*\d+\.))\s*(\d+(?:[.,]\d+)?)", t)
    if not m:
        return None
    a, b = (float(x.replace(",", ".")) for x in m.groups())
    if not (0 <= a <= MAX_XG and 0 <= b <= MAX_XG):
        return None
    return a, b


def played_without_xg(conn, now: datetime | None = None, season: int | None = None) -> list:
    now = now or datetime.now(timezone.utc)
    cutoff = (now - GAME_OVER).strftime("%Y-%m-%d %H:%M:%S")
    sql = ("SELECT m.id, m.season, m.kickoff, m.home, m.away, m.goals_home, m.goals_away, th.name AS home_name, "
           "ta.name AS away_name FROM matches m JOIN teams th ON th.key = m.home JOIN teams ta ON ta.key = m.away "
           "WHERE m.is_result = 0 AND m.kickoff < ?")
    args: list = [cutoff]
    if season is not None:
        sql += " AND m.season = ?"
        args.append(season)
    return conn.execute(sql + " ORDER BY m.kickoff, m.id", args).fetchall()


def find_match(conn, season: int, home: str, away: str):
    keys = []
    for name in (home, away):
        key, _display, _short, known = teams.resolve(name)
        if not known and not conn.execute("SELECT 1 FROM teams WHERE key = ?", (key,)).fetchone():
            raise RuntimeError(f"Verein „{name}“ unbekannt – `python3 -m xgelo teams` listet alle")
        keys.append(key)
    row = conn.execute("SELECT m.*, th.name AS home_name, ta.name AS away_name FROM matches m "
                       "JOIN teams th ON th.key = m.home JOIN teams ta ON ta.key = m.away "
                       "WHERE m.season = ? AND m.home = ? AND m.away = ?", (season, *keys)).fetchone()
    if row is None:
        raise RuntimeError(f"Kein Spiel {teams.display_name(keys[0])} – {teams.display_name(keys[1])} "
                           f"in der Saison {season}/{(season + 1) % 100:02d}")
    return row


def set_xg(conn, match_id: str, xg_home: float, xg_away: float, source: str = SOURCE) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE matches SET is_result = 1, xg_home = ?, xg_away = ?, source = ?, updated_at = ? "
                 "WHERE id = ?", (round(xg_home, 2), round(xg_away, 2), source, now, match_id))


def describe(row) -> str:
    score = (f"  ({row['goals_home']}:{row['goals_away']})"
             if row["goals_home"] is not None and row["goals_away"] is not None else "")
    return f"{local_time(row['kickoff'])}  {row['home_name']} – {row['away_name']}{score}"


def ask(conn, rows, read=input, write=print) -> int:
    """Asks for every game in `rows`; returns how many got values."""
    write(f"{len(rows)} gespielte{'s' if len(rows) == 1 else ''} Spiel{'' if len(rows) == 1 else 'e'} ohne xG. "
          "Je Spiel xG Heim und Gast eingeben, z. B. 1,8 0,6 – leer = überspringen, q = Ende.")
    entered = 0
    for row in rows:
        while True:
            try:
                answer = read(describe(row) + "  xG: ").strip()
            except EOFError:
                return entered
            if answer.lower() in ("q", "quit", "ende"):
                return entered
            if not answer:
                break
            pair = parse_pair(answer)
            if pair is None:
                write(f"  „{answer}“ nicht verstanden – zwei Zahlen von 0 bis {MAX_XG:g}, z. B. 1,8 0,6")
                continue
            with db.transaction(conn):   # saved at once: the updater may write meanwhile
                set_xg(conn, row["id"], *pair)
            entered += 1
            break
    return entered


# --- xG from copied text -------------------------------------------------------
# Any page that lists games with their xG (a results list, a match centre) can be
# selected in the browser, copied and handed over as text. Read are club names and
# numbers with decimals; whole numbers (goals, ranks, minutes) do not count. A game
# is "home xG xG away" or "home away xG xG". Team tables (a club followed by its own
# numbers, row after row) do not fit these shapes and are left alone.
PASTE_MAX = 8.0          # more xG in one game is no per-game value (season sums are)
_NAMES = sorted({n for _key, (display, _short, aliases) in teams.CLUBS.items() for n in (display, *aliases)},
                key=len, reverse=True)
_TOKENS = re.compile(
    r"(?P<club>(?<![\w.])(?:" + "|".join(re.escape(n) for n in _NAMES) + r")(?![\w]))"
    r"|(?P<skip>\d+(?:[.,]\d+)?\s?%)"
    r"|(?P<xg>(?<![\d.,])\d{1,2}[.,]\d{1,2}(?![\d.,]))"
    r"|(?P<int>(?<![\d.,])\d+(?![\d.,]))"
    r"|(?P<num>\d+(?:[.,]\d+)*)", re.IGNORECASE)


def _tokens(text: str) -> list[tuple[str, object]]:
    """('club', key) and ('xg', value) in reading order; percentages, too large values
    and other number formats (dates, 1.234) become ('stop', None), which no game spans."""
    out: list[tuple[str, object]] = []
    for m in _TOKENS.finditer(text or ""):
        if m["club"]:
            out.append(("club", teams.resolve(m["club"])[0]))
        elif m["xg"]:
            value = float(m["xg"].replace(",", "."))
            out.append(("xg", value) if value <= PASTE_MAX else ("stop", None))
        elif m["skip"] or m["num"]:
            out.append(("stop", None))
    return out


def games_in_text(text: str) -> list[tuple[str, str, float, float]]:
    """(home key, away key, xG home, xG away) of every game found in copied text."""
    tok = _tokens(text)
    kind = [t[0] for t in tok]
    table = set()        # two rows "club xG xG" in a row: a team table, never a game
    for j in range(len(kind)):
        if kind[j:j + 6] == ["club", "xg", "xg", "club", "xg", "xg"]:
            table.update(range(j, j + 6))
    found, i = [], 0
    while i + 3 < len(tok):
        shape = kind[i:i + 4]
        after = kind[i + 4] if i + 4 < len(tok) else None
        if table.intersection(range(i, i + 4)) or after == "xg":
            i += 1
            continue
        if shape == ["club", "xg", "xg", "club"]:
            home, xh, xa, away = (t[1] for t in tok[i:i + 4])
        elif shape == ["club", "club", "xg", "xg"]:
            home, away, xh, xa = (t[1] for t in tok[i:i + 4])
        else:
            i += 1
            continue
        if home != away:
            found.append((home, away, xh, xa))
        i += 4
    return found


def plan_from_text(conn, text: str, season: int, now: datetime | None = None):
    """Which games of `season` the text gives xG for. Returns (to enter: [(row, xh, xa)],
    notes: [str]). Only played games are touched, and only those without xG or with
    values typed in before; a game that appears with two different values is skipped."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - GAME_OVER).strftime("%Y-%m-%d %H:%M:%S")
    values: dict = {}
    for home, away, xh, xa in games_in_text(text):
        values.setdefault((home, away), set()).add((xh, xa))
    todo, notes, missing = [], [], 0
    for (home, away), pairs in values.items():
        row = conn.execute("SELECT m.*, th.name AS home_name, ta.name AS away_name FROM matches m "
                           "JOIN teams th ON th.key = m.home JOIN teams ta ON ta.key = m.away "
                           "WHERE m.season = ? AND m.home = ? AND m.away = ?", (season, home, away)).fetchone()
        if row is None:
            missing += 1
            continue
        name = f"{row['home_name']} – {row['away_name']}"
        if len(pairs) > 1:
            notes.append(f"{name}: verschiedene Werte im Text ({', '.join(f'{a:.2f}:{b:.2f}' for a, b in sorted(pairs))}) – übersprungen")
        elif row["kickoff"] >= cutoff:
            notes.append(f"{name}: noch nicht gespielt – übersprungen")
        elif row["is_result"] and row["source"] != SOURCE:
            notes.append(f"{name}: hat schon xG {row['xg_home']:.2f}:{row['xg_away']:.2f} "
                         f"({row['source']}) – unverändert")
        elif row["is_result"] and (row["xg_home"], row["xg_away"]) == next(iter(pairs)):
            continue
        else:
            todo.append((row, *next(iter(pairs))))
    if missing:
        notes.append(f"{missing} Paarung(en) im Text ohne Spiel in der Saison {season}/{(season + 1) % 100:02d} "
                     "(andere Saison oder Gastteam zuerst genannt)")
    todo.sort(key=lambda t: (t[0]["kickoff"], t[0]["id"]))
    return todo, notes
