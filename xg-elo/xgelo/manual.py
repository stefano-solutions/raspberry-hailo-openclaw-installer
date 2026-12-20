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
    sql = ("SELECT m.id, m.season, m.kickoff, m.goals_home, m.goals_away, th.name AS home_name, "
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


def set_xg(conn, match_id: str, xg_home: float, xg_away: float) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE matches SET is_result = 1, xg_home = ?, xg_away = ?, source = ?, updated_at = ? "
                 "WHERE id = ?", (round(xg_home, 2), round(xg_away, 2), SOURCE, now, match_id))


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
