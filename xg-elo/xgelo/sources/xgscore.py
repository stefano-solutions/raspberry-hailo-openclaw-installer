"""xG of the running season from xgscore.io, fetched automatically while Understat is down.

xgscore.io has one page per Bundesliga pairing,
    https://xgscore.io/bundesliga/<home>-<away>/xg-statistics
titled "Bayern Munich 7 - 0 Union Berlin xG (Expected goals) Stats, Bundesliga,
September 18, 2026" and showing "7 3.81 0 0.41" (goals and xG of both sides). The
page always shows the latest meeting of the two, so a page counts only when its date
is the date of our game and its score our real score (from OpenLigaDB).

Polite by design: nothing is fetched while no played game lacks xG; robots.txt is
read first and obeyed; one request every few seconds and at most MAX_PAGES per run.
The league pages link only the current matchday. Which page belongs to which pairing is
learned from its title and remembered, so later runs go straight to it; from those pages
the site's spelling of every club in the address ("bayern-munich", "borussia-d") is
learned too, and the pages of earlier matchdays are found by putting two of them together.
xgscore.io computes xG with its own model, not Understat's.
"""

import html
import re
import time
import urllib.robotparser
from datetime import datetime, timedelta
from html.parser import HTMLParser

from .. import config, db, manual, teams
from .http import BACKOFF, Client, FetchError

BASE = "https://xgscore.io"
LEAGUE_PAGES = ("/xg-statistics/bundesliga", "/bundesliga")
SOURCE = "xgscore.io"
MAX_PAGES = 40          # match pages per run, at most
PAUSE = 3.0             # seconds between two requests
CACHE = "xgscore_pages"  # meta key: {path: [home key, away key]}
MISSING = "xgscore_missing"  # meta key: {dated path: day it was not there}
MISSING_DAYS = 14       # a dated page that was not there is asked again after this
LINK = re.compile(r"""href=["'](?:https?://(?:www\.)?xgscore\.io)?(/bundesliga/[a-z0-9-]+/xg-statistics)/?["']""")
TITLE = re.compile(r"(?P<home>.+?)\s+(?P<hg>\d+)\s*[-–:]\s*(?P<ag>\d+)\s+(?P<away>.+?)\s+xG\b.*?"
                   r"Bundesliga,\s*(?P<date>[A-Z][a-z]+\s+\d{1,2},\s*\d{4})")
# a game still to come: "Freiburg — Stuttgart  xG (Expected goals) Stats, Bundesliga, ..."
FIXTURE = re.compile(r"^(?P<home>.+?)\s+(?:[—–-]|vs\.?)\s+(?P<away>.+?)\s+xG\b.*?Bundesliga,")


class _Text(HTMLParser):
    """Visible text (blocks on their own lines) and the <title> of a page."""
    BLOCKS = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "section", "article", "br", "span"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def page_text(body: bytes) -> tuple[str, str]:
    """(title, visible text) of an HTML page."""
    parser = _Text()
    parser.feed(body.decode("utf-8", errors="replace"))
    parser.close()
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.parts))
    return html.unescape(parser.title).strip(), re.sub(r"\n\s*\n+", "\n", text).strip()


def parse_match_page(body: bytes) -> dict | None:
    """Teams, date, score and xG of a played game's page; None for a page without a
    result (a game still to come) or without readable xG."""
    title, text = page_text(body)
    m = TITLE.search(title)
    if not m:
        return None
    try:
        day = datetime.strptime(re.sub(r"\s+", " ", m["date"]), "%B %d, %Y").date()
    except ValueError:
        return None
    hg, ag = int(m["hg"]), int(m["ag"])
    xg = re.search(rf"(?<![\d.]){hg}\s+(\d{{1,2}}\.\d{{1,2}})\s+{ag}\s+(\d{{1,2}}\.\d{{1,2}})(?![\d.])", text)
    if not xg:
        return None
    return {"home": m["home"].strip(), "away": m["away"].strip(), "day": day.isoformat(),
            "goals": (hg, ag), "xg": (float(xg[1]), float(xg[2]))}


def page_pairing(body: bytes) -> tuple[str, str] | None:
    """The two clubs of any match page, played or not, from its title."""
    title, _text = page_text(body)
    m = TITLE.search(title) or FIXTURE.search(title)
    return (m["home"].strip(), m["away"].strip()) if m else None


class _Site:
    """Requests to xgscore.io: robots.txt first, a pause before every request, a budget."""

    def __init__(self, client: Client, sleep, budget: int):
        self.client, self.sleep, self.budget, self.asked, self.refused = client, sleep, budget, 0, 0
        self.robots = urllib.robotparser.RobotFileParser()
        try:
            text = client.get(BASE + "/robots.txt", headers={"Accept": "text/plain"}, retries=2)
            self.robots.parse(text.decode("utf-8", errors="replace").splitlines())
        except FetchError as exc:
            if exc.status not in (404, 410):     # no robots.txt: everything allowed
                raise
            self.robots.parse([])

    def allowed(self, path: str) -> bool:
        return self.robots.can_fetch(config.USER_AGENT, BASE + path)

    def get(self, path: str) -> bytes | None:
        if not self.allowed(path):
            self.refused += 1
            return None
        if self.asked >= self.budget:
            return None
        if self.asked:
            self.sleep(PAUSE)
        self.asked += 1
        return self.client.get(BASE + path, headers={"Accept": "text/html"}, retries=2)


def _slug_words(key: str) -> set[str]:
    display, short, aliases = teams.CLUBS.get(key, (key, "", []))
    return {teams.normalize(w) for name in (display, key, *aliases)
            for w in teams.slugify(name).split("-") if len(w) > 2}


def _likely(path: str, games) -> int:
    """How well a page address fits the games still without xG: higher comes first."""
    words = {teams.normalize(w) for w in path.split("/")[2].split("-")}
    return max((len(words & _slug_words(g["home"])) + len(words & _slug_words(g["away"])) for g in games),
               default=0)


def _split(path: str, pair) -> tuple[str, str] | None:
    """The two club parts of a page address ("bayern-munich", "werder"), or None if
    the address cannot be split unambiguously along the club names."""
    parts = path.split("/")[2].split("-")
    home, away = _slug_words(pair[0]), _slug_words(pair[1])
    scored = []
    for i in range(1, len(parts)):
        h, a = {teams.normalize(w) for w in parts[:i]}, {teams.normalize(w) for w in parts[i:]}
        if h & home and a & away:
            scored.append((len(h & home) + len(a & away) - len(h & away) - len(a & home), i))
    scored.sort(reverse=True)
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    i = scored[0][1]
    return "-".join(parts[:i]), "-".join(parts[i:])


def club_slugs(cache: dict) -> dict[str, str]:
    """{club key: how xgscore.io writes it in page addresses}, from the known pages."""
    votes: dict[str, dict[str, int]] = {}
    for path, pair in cache.items():
        split = _split(path, pair)
        for key, slug in zip(pair, split or ()):
            votes.setdefault(key, {}).setdefault(slug, 0)
            votes[key][slug] += 1
    return {key: max(v, key=v.get) for key, v in votes.items()}


def _guess_slug(key: str) -> str:
    """A club not seen on the site yet: its shortest name ("Wolfsburg", "St. Pauli")."""
    display, _short, aliases = teams.CLUBS.get(key, (key, "", []))
    names = [n for n in (display, *aliases) if len(teams.normalize(n)) > 3]
    return teams.slugify(min(names, key=len) if names else key)


def fill(conn, season: int, log=print, client: Client | None = None, sleep=None,
         now: datetime | None = None, earlier=()) -> int:
    """xG from xgscore.io for every played game of `season` without xG, then for the
    games of the `earlier` seasons without xG. The page of a pairing shows its latest
    meeting; an earlier one has its own page with the date in the address
    (/bundesliga/borussia-d-mainz-13-02-26/xg-statistics). Returns how many games got values."""
    games = [dict(r) for r in manual.played_without_xg(conn, now, season)]
    past = [dict(r) for s in earlier if s != season for r in manual.played_without_xg(conn, now, s)]
    if not games and not past:
        return 0
    try:
        site = _Site(client or Client(), sleep or time.sleep, MAX_PAGES)
    except FetchError as exc:
        log(f"xgscore.io nicht erreichbar ({exc}) – nächster Versuch beim nächsten Lauf")
        return 0
    cache: dict = db.get_meta(conn, CACHE, {}) or {}
    # a page read while its club names were not yet known is read again
    cache = {p: v for p, v in cache.items() if all(k in teams.CLUBS for k in v)}
    by_pair = {tuple(v): p for p, v in cache.items()}
    wanted = {(g["home"], g["away"]): g for g in games}
    found: dict = {}
    found_past: list = []
    seen: set[str] = set()
    today = (now or datetime.now()).date()
    missing_pages: dict = {p: d for p, d in (db.get_meta(conn, MISSING, {}) or {}).items()
                           if today - datetime.strptime(d, "%Y-%m-%d").date() < timedelta(days=MISSING_DAYS)}

    def fetch(path: str) -> bytes | None:
        seen.add(path)
        try:
            return site.get(path)
        except FetchError as exc:
            if exc.status in BACKOFF:
                raise
            if exc.status in (404, 410):
                missing_pages[path] = today.isoformat()
            return None

    def read(path: str):
        body = fetch(path)
        if body is None:
            return None
        page = parse_match_page(body)
        names = page_pairing(body)
        if names:                  # a game still to come also teaches the clubs' spelling
            pair = (teams.resolve(names[0])[0], teams.resolve(names[1])[0])
            cache[path] = list(pair)
            if page and pair in wanted:
                found[pair] = page
        return page

    try:
        if wanted:
            for pair in list(wanted):                      # known pages first
                if pair in by_pair:
                    read(by_pair[pair])
        if len(found) < len(wanted) or past:               # then look for the others
            links: set[str] = set()
            for path in LEAGUE_PAGES:
                try:
                    body = site.get(path)
                except FetchError:
                    continue
                if body:
                    links.update(LINK.findall(body.decode("utf-8", errors="replace")))
            todo = [g for pair, g in wanted.items() if pair not in found]
            for path in sorted(links - set(cache), key=lambda p: (-_likely(p, todo), p)):
                if len(found) == len(wanted) and not past or site.asked >= site.budget:
                    break
                read(path)
        slugs = club_slugs(cache)                      # earlier matchdays: address from the clubs
        for pair in wanted:
            if pair in found or site.asked >= site.budget or not all(k in slugs for k in pair):
                continue
            path = f"/bundesliga/{slugs[pair[0]]}-{slugs[pair[1]]}/xg-statistics"
            if path not in seen:
                read(path)
        for g in past:                                 # earlier seasons: the dated page
            if site.asked >= site.budget:
                break
            day = datetime.strptime(g["kickoff"][:10], "%Y-%m-%d")
            home, away = (slugs.get(k) or _guess_slug(k) for k in (g["home"], g["away"]))
            path = f"/bundesliga/{home}-{away}-{day:%d-%m-%y}/xg-statistics"
            if path in missing_pages:                  # not there a few days ago: not asked again yet
                continue
            body = fetch(path)
            page = parse_match_page(body) if body else None
            if page and (teams.resolve(page["home"])[0], teams.resolve(page["away"])[0]) == (g["home"], g["away"]):
                found_past.append((g, page))
    except FetchError as exc:
        log(f"xgscore.io bittet um eine Pause (HTTP {exc.status}) – der Rest folgt beim nächsten Lauf")
    if site.refused:
        log(f"xgscore.io: robots.txt sperrt {site.refused} der gewünschten Seiten – nicht abgerufen")

    entered, notes = 0, []
    with db.transaction(conn):
        db.set_meta(conn, CACHE, cache)
        db.set_meta(conn, MISSING, missing_pages)
        for g, page in [(wanted[pair], page) for pair, page in found.items()] + found_past:
            kickoff = datetime.strptime(g["kickoff"][:10], "%Y-%m-%d").date()
            page_day = datetime.strptime(page["day"], "%Y-%m-%d").date()
            name = f"{g['home_name']} – {g['away_name']}"
            if abs(page_day - kickoff) > timedelta(days=1):
                notes.append(f"{name}: Seite zeigt noch das Spiel vom {page_day:%d.%m.%Y}")
                continue
            real = (g["goals_home"], g["goals_away"])
            if None not in real and tuple(real) != page["goals"]:
                notes.append(f"{name}: Ergebnis {page['goals'][0]}:{page['goals'][1]} passt nicht zu "
                             f"{real[0]}:{real[1]} – übersprungen")
                continue
            if None in real:       # a game known only from an old copy: the score from the page
                conn.execute("UPDATE matches SET goals_home = ?, goals_away = ? WHERE id = ?",
                             (*page["goals"], g["id"]))
            manual.set_xg(conn, g["id"], *page["xg"], source=SOURCE)
            entered += 1
    missing = len(wanted) + len(past) - entered
    log(f"xgscore.io: {entered} Spiel{'' if entered == 1 else 'e'} mit xG eingetragen"
        + (f", {missing} noch ohne ({site.asked} Seiten abgerufen)" if missing else f" ({site.asked} Seiten abgerufen)"))
    for note in notes:
        log("  " + note)
    return entered
