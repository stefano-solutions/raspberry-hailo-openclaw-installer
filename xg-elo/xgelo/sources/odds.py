"""Bookmaker odds, stored as probabilities (margin removed), for /kicktipp.

Sources (both optional, XGELO_ODDS=0 switches all off):

* football-data.co.uk, no account. Per season a results file with the odds of several
  bookmakers: "vorab" (collected on Friday for weekend games, Tuesday for midweek
  games, so 1-3 days before) and "schluss" (closing odds); Pinnacle where given, else
  the bookmakers' average. Plus fixtures.csv with the odds of the coming round, read
  on every update and stored with the time it was read ("stand"). Its robots.txt allows
  all clients except some named AI crawlers; this program asks under its own name a
  few times a day.
* The Odds API (the-odds-api.com), with a free key in XGELO_ODDS_API_KEY: odds of the
  coming games days ahead, h2h and totals, region eu. One request costs 2 credits
  (markets x regions); two updates a day and one reading before every kickoff
  (before_kickoff) use about 170 of the 500 free monthly credits.

Every reading is kept: for a game the page can then take the one about three days
before kickoff, or the latest. Probabilities: 1/odds of the three outcomes scaled to
sum 1 (the margin removed proportionally); over 2.5 likewise.
"""

import csv
import io
import json
import time
from datetime import datetime, timedelta, timezone

from .. import config, db, teams
from .http import Client, FetchError

FD_BASE = "https://football-data.co.uk"
PAUSE = 3.0                    # seconds between two files
ODDS_API = "https://api.the-odds-api.com/v4/sports/soccer_germany_bundesliga/odds/"
HISTORY = {   # kind: (1X2 columns, over/under columns), first choice Pinnacle, then the average
    "vorab": ([("PSH", "PSD", "PSA"), ("AvgH", "AvgD", "AvgA"), ("B365H", "B365D", "B365A")],
              [("P>2.5", "P<2.5"), ("Avg>2.5", "Avg<2.5"), ("B365>2.5", "B365<2.5")]),
    "schluss": ([("PSCH", "PSCD", "PSCA"), ("AvgCH", "AvgCD", "AvgCA"), ("B365CH", "B365CD", "B365CA")],
                [("PC>2.5", "PC<2.5"), ("AvgC>2.5", "AvgC<2.5"), ("B365C>2.5", "B365C<2.5")]),
}
FIXTURES = ([("AvgH", "AvgD", "AvgA"), ("B365H", "B365D", "B365A"), ("MaxH", "MaxD", "MaxA")],
            [("Avg>2.5", "Avg<2.5"), ("B365>2.5", "B365<2.5")])


def _num(v):
    try:
        x = float(v)
        return x if x > 1.0 else None
    except (TypeError, ValueError):
        return None


def probabilities(odds_1x2, odds_ou=None) -> dict | None:
    """Decimal odds -> probabilities without the margin."""
    if not odds_1x2 or None in odds_1x2:
        return None
    inv = [1 / o for o in odds_1x2]
    s = sum(inv)
    out = {"p_home": inv[0] / s, "p_draw": inv[1] / s, "p_away": inv[2] / s, "margin": s - 1, "p_over": None}
    if odds_ou and None not in odds_ou:
        over, under = 1 / odds_ou[0], 1 / odds_ou[1]
        out["p_over"] = over / (over + under)
    return out


def _pick(row: dict, choices) -> tuple:
    for cols in choices:
        vals = tuple(_num(row.get(c)) for c in cols)
        if None not in vals:
            return vals
    return ()


def _match_id(conn, season: int, home: str, away: str) -> str | None:
    h, a = teams.resolve(home), teams.resolve(away)
    if not (h[3] and a[3]):
        return None
    r = conn.execute("SELECT id FROM matches WHERE season = ? AND home = ? AND away = ?", (season, h[0], a[0])).fetchone()
    return r[0] if r else None


def _store(conn, mid, kind, source, taken_at, p, raw, bookmakers=None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO odds(match_id, kind, source, taken_at, p_home, p_draw, p_away, p_over, margin, "
        "bookmakers, raw) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (mid, kind, source, taken_at, p["p_home"], p["p_draw"], p["p_away"], p["p_over"], p["margin"], bookmakers,
         json.dumps(raw)))


def _kickoff(conn, mid) -> str:
    return conn.execute("SELECT kickoff FROM matches WHERE id = ?", (mid,)).fetchone()[0]


def import_history(conn, season: int, client: Client | None = None, log=print) -> int:
    """The season's results file: 'vorab' and 'schluss' odds of every game."""
    client = client or Client()
    code = f"{season % 100:02d}{(season + 1) % 100:02d}"
    body = client.get(f"{FD_BASE}/mmz4281/{code}/D1.csv", headers={"Accept": "text/csv"}, retries=2)
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig", errors="replace"))))
    stored, unknown = 0, set()
    with db.transaction(conn):
        for row in rows:
            if not row.get("HomeTeam"):
                continue
            mid = _match_id(conn, season, row["HomeTeam"], row["AwayTeam"])
            if mid is None:
                unknown.add(f'{row["HomeTeam"]}–{row["AwayTeam"]}')
                continue
            for kind, (c1x2, cou) in HISTORY.items():
                o = _pick(row, c1x2)
                ou = _pick(row, cou)
                p = probabilities(o, ou)
                if p:
                    _store(conn, mid, kind, "football-data", _kickoff(conn, mid), p, {"1x2": o, "ou": ou})
                    stored += 1
    label = f"{season}/{(season + 1) % 100:02d}"
    log(f"Quoten {label} (football-data.co.uk): {stored} Einträge"
        + (f", {len(unknown)} Spiele nicht zugeordnet" if unknown else ""))
    return stored


def snapshot_fixtures(conn, season: int, client: Client | None = None, log=print, now: datetime | None = None) -> int:
    """fixtures.csv: odds of the coming round, stored with the time they were read."""
    client = client or Client()
    body = client.get(f"{FD_BASE}/fixtures.csv", headers={"Accept": "text/csv"}, retries=2)
    taken = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")
    stored = 0
    with db.transaction(conn):
        for row in csv.DictReader(io.StringIO(body.decode("utf-8-sig", errors="replace"))):
            if row.get("Div") != "D1":
                continue
            mid = _match_id(conn, season, row.get("HomeTeam", ""), row.get("AwayTeam", ""))
            if mid is None or _kickoff(conn, mid) <= taken:          # only games still to come
                continue
            o, ou = _pick(row, FIXTURES[0]), _pick(row, FIXTURES[1])
            p = probabilities(o, ou)
            if p:
                _store(conn, mid, "stand", "football-data", taken, p, {"1x2": o, "ou": ou})
                stored += 1
    log(f"Quoten (football-data.co.uk, kommende Spiele): {stored} Spiele")
    return stored


def snapshot_odds_api(conn, season: int, key: str, client: Client | None = None, log=print,
                      now: datetime | None = None) -> int:
    """The Odds API: h2h and totals of the coming games, the bookmakers' average."""
    client = client or Client()
    url = f"{ODDS_API}?apiKey={key}&regions=eu&markets=h2h,totals&oddsFormat=decimal"
    data = json.loads(client.get(url, headers={"Accept": "application/json"}, retries=2).decode("utf-8"))
    taken = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")
    left = getattr(client, "headers", {}).get("x-requests-remaining")
    stored = 0
    with db.transaction(conn):
        if left is not None:
            db.set_meta(conn, "odds_credits", {"left": float(left), "at": taken})
        for ev in data if isinstance(data, list) else []:
            mid = _match_id(conn, season, ev.get("home_team", ""), ev.get("away_team", ""))
            if mid is None or _kickoff(conn, mid) <= taken:          # no live odds
                continue
            h2h, ou = [], []
            for b in ev.get("bookmakers", []):
                for m in b.get("markets", []):
                    out = {o.get("name"): (o.get("price"), o.get("point")) for o in m.get("outcomes", [])}
                    if m.get("key") == "h2h":
                        trio = (out.get(ev["home_team"], (None,))[0], out.get("Draw", (None,))[0],
                                out.get(ev["away_team"], (None,))[0])
                        if None not in trio:
                            h2h.append(trio)
                    elif m.get("key") == "totals" and out.get("Over", (None, None))[1] == 2.5:
                        pair = (out["Over"][0], out.get("Under", (None,))[0])
                        if None not in pair:
                            ou.append(pair)
            if not h2h:
                continue
            avg = tuple(sum(x[i] for x in h2h) / len(h2h) for i in range(3))
            avg_ou = tuple(sum(x[i] for x in ou) / len(ou) for i in range(2)) if ou else ()
            p = probabilities(avg, avg_ou)
            if p:
                _store(conn, mid, "stand", "the-odds-api", taken, p, {"1x2": avg, "ou": avg_ou}, len(h2h))
                stored += 1
    log(f"Quoten (The Odds API): {stored} Spiele")
    return stored


def update(conn, now_season: int, log=print, client: Client | None = None, now: datetime | None = None) -> None:
    """Called by `update`: missing season files once, the running season's file once a
    day (it gains the closing odds of played games), and a reading of the coming games."""
    if not config.USE_ODDS:
        return
    client = client or Client()
    today = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    fetched = 0
    for season in range(config.DISPLAY_FROM_SEASON, now_season + 1):
        have = conn.execute("SELECT COUNT(*) FROM odds o JOIN matches m ON m.id = o.match_id "
                            "WHERE m.season = ? AND o.kind = 'schluss'", (season,)).fetchone()[0]
        running = season == now_season
        if have and not running:
            continue
        if running and db.get_meta(conn, "odds_history_day") == today:
            continue
        if fetched:
            time.sleep(PAUSE)
        fetched += 1
        try:
            import_history(conn, season, client, log)
        except (FetchError, ValueError) as exc:
            log(f"Quoten {season}/{(season + 1) % 100:02d}: nicht verfügbar ({exc})")
            continue
        if running:
            with db.transaction(conn):
                db.set_meta(conn, "odds_history_day", today)
    try:
        snapshot_fixtures(conn, now_season, client, log, now)
    except (FetchError, ValueError) as exc:
        log(f"Quoten der kommenden Spiele (football-data.co.uk): nicht verfügbar ({exc})")
    if config.ODDS_API_KEY:
        try:
            snapshot_odds_api(conn, now_season, config.ODDS_API_KEY, client, log, now)
        except (FetchError, ValueError) as exc:
            # the error text holds the request URL, and with it the key
            log(f"Quoten (The Odds API): nicht verfügbar ({str(exc).replace(config.ODDS_API_KEY, '***')})")


def before_kickoff(conn, now_season: int, log=print, client: Client | None = None,
                   now: datetime | None = None) -> bool:
    """One reading of The Odds API ODDS_LEAD_MINUTES before every kickoff. Called every few
    minutes; asks nothing unless a kickoff is that close and has had no reading yet."""
    if not (config.USE_ODDS and config.ODDS_API_KEY):
        return False
    now = now or datetime.now(timezone.utc)
    text = lambda t: t.strftime("%Y-%m-%d %H:%M:%S")
    until = now + timedelta(minutes=config.ODDS_LEAD_MINUTES)
    due = conn.execute("SELECT MAX(kickoff) FROM matches WHERE season = ? AND goals_home IS NULL AND is_result = 0 "
                       "AND kickoff > ? AND kickoff <= ?", (now_season, text(now), text(until))).fetchone()[0]
    if due is None or due <= (db.get_meta(conn, "odds_read_for") or ""):
        return False
    credits = db.get_meta(conn, "odds_credits") or {}
    if credits.get("left", 1e9) < config.ODDS_MIN_CREDITS and credits["at"][:7] == text(now)[:7]:   # new every month
        log(f"Quoten: nur noch {credits['left']:.0f} Credits in diesem Monat – keine Abfrage vor dem Anpfiff")
        return False
    try:
        snapshot_odds_api(conn, now_season, config.ODDS_API_KEY, client, log, now)
    except (FetchError, ValueError) as exc:           # the next call, minutes later, tries again
        log(f"Quoten (The Odds API): nicht verfügbar ({str(exc).replace(config.ODDS_API_KEY, '***')})")
        return False
    with db.transaction(conn):
        db.set_meta(conn, "odds_read_for", due)
    return True


def reading(conn, match_id: str, hours_before: float | None = None) -> dict | None:
    """The stored reading of a game: the one closest to `hours_before` kickoff (and
    before kickoff), or the latest. The Odds API before football-data at the same time."""
    rows = [dict(r) for r in conn.execute(
        "SELECT o.*, m.kickoff FROM odds o JOIN matches m ON m.id = o.match_id WHERE o.match_id = ? "
        "AND o.kind = 'stand' AND o.taken_at < m.kickoff ORDER BY o.taken_at", (match_id,))]
    if not rows:
        return None
    if hours_before is None:
        return rows[-1]
    kickoff = datetime.strptime(rows[0]["kickoff"][:19], "%Y-%m-%d %H:%M:%S")
    target = kickoff - timedelta(hours=hours_before)
    return min(rows, key=lambda r: (abs(datetime.strptime(r["taken_at"], "%Y-%m-%d %H:%M:%S") - target),
                                    r["source"] != "the-odds-api"))
