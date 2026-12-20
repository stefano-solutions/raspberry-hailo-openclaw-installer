"""Free sources while Understat is down: copies in the web archive, the OpenLigaDB
fixture list, and xG entered by hand - against local stand-ins, never the internet."""

import contextlib
import dataclasses
import http.server
import io
import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest import mock

from xgelo import __main__ as cli, teams
from xgelo import config, db, manual
from xgelo.sources import MatchRow, openligadb, store_matches, understat, wayback, xgscore
from xgelo.web import queries, render
from tests import synthetic
from tests.test_http import direct_client

HOLDING = b"<!doctype html><html><body><h1>We will come back soon</h1></body></html>"


def understat_dates(rows, played_until=None):
    out = []
    for n, r in enumerate(rows):
        played = r.is_result and (played_until is None or n < played_until)
        out.append({"id": f"{r.season}{n:04d}", "isResult": played,
                    "datetime": r.kickoff, "h": {"title": r.home_name}, "a": {"title": r.away_name},
                    "xG": {"h": str(r.xg_home), "a": str(r.xg_away)} if played else {"h": None, "a": None},
                    "goals": {"h": str(r.goals_home), "a": str(r.goals_away)} if played else {"h": None, "a": None}})
    return out


def embedded_page(dates) -> bytes:
    raw = json.dumps(dates).encode("utf-8").decode("latin-1")
    escaped = "".join(f"\\x{ord(c):02X}" if c in "[]{}\"'" else c for c in raw)
    return f"<html><script>var datesData = JSON.parse('{escaped}');</script></html>".encode("latin-1")


def openligadb_matches(rows, first_id=50000):
    out = []
    for n, r in enumerate(rows):
        day, time = r.kickoff.split(" ")
        out.append({"matchID": first_id + n, "matchDateTimeUTC": f"{day}T{time}Z",
                    "matchDateTime": f"{day}T{time}", "team1": {"teamName": r.home_name},
                    "team2": {"teamName": r.away_name}, "matchIsFinished": True,
                    "matchResults": [
                        {"resultTypeID": 1, "resultOrderID": 1, "pointsTeam1": 0, "pointsTeam2": 0},
                        {"resultTypeID": 2, "resultOrderID": 2, "pointsTeam1": r.goals_home,
                         "pointsTeam2": r.goals_away}]})
    return out


class _Free(http.server.BaseHTTPRequestHandler):
    """Stand-in for understat.com (down), web.archive.org and api.openligadb.de."""
    pages: dict = {}     # path -> (status, content type, body)
    cdx: dict = {}       # archived address -> [[timestamp, original], ...]
    copies: dict = {}    # (timestamp, original) -> body
    refused: set = set()  # archived addresses whose CDX lookup answers 403
    hits: list = []

    def do_GET(self):
        self.hits.append(self.path)
        parts = urllib.parse.urlsplit(self.path)
        if parts.path == "/cdx/search/cdx":
            query = dict(urllib.parse.parse_qsl(parts.query))
            rows = self.cdx.get(query.get("url"), [])
            answer = (403 if query.get("url") in self.refused else 200, "application/json",
                      json.dumps([["timestamp", "original"], *rows] if rows else []).encode())
        elif self.path.startswith("/web/"):
            stamp, _, original = self.path[len("/web/"):].partition("id_/")
            body = self.copies.get((stamp, original))
            answer = (200, "text/html", body) if body is not None else (404, "text/plain", b"")
        else:
            answer = self.pages.get(self.path, (404, "text/plain", b""))
        status, kind, body = answer
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def setUpModule():
    global SERVER, BASE
    SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Free)
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()


def quiet_client():
    return direct_client(sleep=lambda s: None)


class OpenLigaDbTest(unittest.TestCase):
    def test_fixture_list_with_real_results_but_no_xg(self):
        data = [
            {"matchID": 1, "matchDateTimeUTC": "2026-12-13T14:30:00Z", "matchIsFinished": True,
             "team1": {"teamName": "FC Bayern München"}, "team2": {"teamName": "Borussia Dortmund"},
             "matchResults": [{"resultTypeID": 2, "resultOrderID": 2, "pointsTeam1": 2, "pointsTeam2": 1},
                              {"resultTypeID": 1, "resultOrderID": 1, "pointsTeam1": 1, "pointsTeam2": 0}]},
            {"matchID": 2, "matchDateTime": "2026-12-20T15:30:00", "matchIsFinished": False,
             "team1": {"teamName": "1. FC Köln"}, "team2": {"teamName": "Hamburger SV"}, "matchResults": []},
            {"matchID": 3, "matchDateTimeUTC": "2026-12-21T16:30:00Z", "team1": {"teamName": ""},
             "team2": {"teamName": "SC Freiburg"}},
            "kaputt",
        ]
        rows = openligadb.parse_matches(data, 2026)
        self.assertEqual([r.id for r in rows], ["oldb:1", "oldb:2"])
        self.assertEqual((rows[0].kickoff, rows[0].goals_home, rows[0].goals_away), ("2026-12-13 14:30:00", 2, 1))
        self.assertFalse(rows[0].is_result)
        self.assertIsNone(rows[0].xg_home)
        self.assertEqual(rows[1].kickoff, "2026-12-20 14:30:00")   # German time to UTC
        self.assertEqual((rows[1].goals_home, rows[1].goals_away), (None, None))
        with self.assertRaises(RuntimeError):
            openligadb.parse_matches({"error": "x"}, 2026)

    def test_fetch(self):
        _Free.pages = {"/getmatchdata/bl1/2026": (200, "application/json", b"[]")}
        with mock.patch.object(openligadb, "BASE", BASE):
            with self.assertRaises(RuntimeError):     # empty list: no schedule
                openligadb.fetch_matches(2026, quiet_client())
            _Free.pages["/getmatchdata/bl1/2026"] = (200, "application/json", json.dumps(
                openligadb_matches(synthetic.all_rows(2014)[:3])).encode())
            self.assertEqual(len(openligadb.fetch_matches(2026, quiet_client())), 3)


class WaybackTest(unittest.TestCase):
    def setUp(self):
        _Free.pages, _Free.cdx, _Free.copies, _Free.hits, _Free.refused = {}, {}, {}, [], set()
        self.season = [r for r in synthetic.all_rows(2014)]
        self.data = "https://understat.com/getLeagueData/Bundesliga/2014"
        self.page = "https://understat.com/league/Bundesliga/2014"

    def fetch(self):
        with mock.patch.object(wayback, "ARCHIVE", BASE):
            return wayback.fetch_season(2014, quiet_client(), sleep=lambda s: None)

    def test_newest_copy_with_a_match_list_wins(self):
        _Free.cdx[self.data] = [["20250601000000", self.data], ["20261120000000", self.data]]
        _Free.copies[("20261120000000", self.data)] = HOLDING          # after the shutdown
        _Free.copies[("20250601000000", self.data)] = json.dumps({"dates": understat_dates(self.season)}).encode()
        dates, stamp = self.fetch()
        self.assertEqual((len(dates), stamp), (306, "20250601000000"))
        tried = [h for h in _Free.hits if h.startswith("/web/")]
        self.assertEqual(len(tried), 2)
        self.assertIn("20261120000000", tried[0])                     # newest first

    def test_older_page_copy_with_embedded_data(self):
        _Free.cdx[self.page] = [["20190801000000", self.page]]
        _Free.copies[("20190801000000", self.page)] = embedded_page(understat_dates(self.season))
        dates, stamp = self.fetch()
        self.assertEqual((len(dates), stamp), (306, "20190801000000"))

    def test_copy_with_more_played_games_wins(self):
        _Free.cdx[self.data] = [["20251001000000", self.data]]
        _Free.copies[("20251001000000", self.data)] = json.dumps(
            {"dates": understat_dates(self.season, played_until=100)}).encode()
        _Free.cdx[self.page] = [["20150601000000", self.page]]
        _Free.copies[("20150601000000", self.page)] = embedded_page(understat_dates(self.season))
        dates, stamp = self.fetch()
        self.assertEqual(stamp, "20150601000000")
        self.assertEqual(sum(d["isResult"] for d in dates), 306)

    def test_nothing_usable(self):
        _Free.cdx[self.data] = [["20261120000000", self.data]]
        _Free.copies[("20261120000000", self.data)] = HOLDING
        with self.assertRaises(RuntimeError):
            self.fetch()

    def test_import_labels_the_source_and_reports_the_copy(self):
        _Free.cdx[self.data] = [["20250601000000", self.data]]
        _Free.copies[("20250601000000", self.data)] = json.dumps({"dates": understat_dates(self.season)}).encode()
        log = []
        with mock.patch.object(wayback, "ARCHIVE", BASE):
            rows, failed = wayback.import_seasons([2014, 2015], log=log.append, client=quiet_client(),
                                                  sleep=lambda s: None)
        self.assertEqual((len(rows), failed), (306, [2015]))
        self.assertEqual({r.source for r in rows}, {"understat-archiv"})
        self.assertTrue(all(r.id.startswith("us:") for r in rows))
        self.assertIn("Webarchiv 2014/15: Understat-Kopie vom 01.06.2025, 306 Spiele, 306 mit xG", log)
        self.assertTrue(any(line.startswith("Webarchiv 2015/16:") for line in log))


    def test_unreachable_archive_ends_the_run_quickly(self):
        with socket.socket() as probe:              # a port nobody listens on
            probe.bind(("127.0.0.1", 0))
            closed = f"http://127.0.0.1:{probe.getsockname()[1]}"
        client, asked, log = quiet_client(), [], []
        real_get = client.get
        client.get = lambda url, **kw: asked.append(url) or real_get(url, **kw)
        with mock.patch.object(wayback, "ARCHIVE", closed):
            rows, failed = wayback.import_seasons([2014, 2015, 2016, 2017], log=log.append, client=client,
                                                  sleep=lambda s: None)
        self.assertEqual((rows, failed), ([], [2014, 2015, 2016, 2017]))
        self.assertEqual(len(asked), 2)              # one lookup per season, then the run gives up
        self.assertTrue(log[0].startswith("Webarchiv 2014/15: nicht erreichbar"))
        self.assertIn("Webarchiv zwei Saisons in Folge nicht erreichbar", log[-1])

    def test_archive_refusing_every_lookup_is_not_reachable(self):
        _Free.refused = {self.data, self.page}
        with self.assertRaises(wayback.FetchError) as cm:
            self.fetch()
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(len([h for h in _Free.hits if h.startswith("/cdx/")]), 2)   # both addresses asked

    def test_only_unreachable_seasons_in_a_row_end_the_run(self):
        for season in (2014, 2016):
            _Free.refused |= {f"https://understat.com/getLeagueData/Bundesliga/{season}",
                              f"https://understat.com/league/Bundesliga/{season}"}
        data = "https://understat.com/getLeagueData/Bundesliga/2017"
        _Free.cdx[data] = [["20250601000000", data]]
        _Free.copies[("20250601000000", data)] = json.dumps(
            {"dates": understat_dates([r for r in synthetic.all_rows(2017) if r.season == 2017])}).encode()
        with mock.patch.object(wayback, "ARCHIVE", BASE):      # 2015/16 answers, without a copy
            rows, failed = wayback.import_seasons([2014, 2015, 2016, 2017], log=lambda line: None,
                                                  client=quiet_client(), sleep=lambda s: None)
        self.assertEqual((len(rows), failed), (306, [2014, 2015, 2016]))

    def test_a_season_without_copies_does_not_end_the_run(self):
        _Free.cdx["https://understat.com/getLeagueData/Bundesliga/2016"] = [["20250601000000", "x"]]
        log = []
        with mock.patch.object(wayback, "ARCHIVE", BASE):
            rows, failed = wayback.import_seasons([2014, 2015, 2016], log=log.append, client=quiet_client(),
                                                  sleep=lambda s: None)
        self.assertEqual(failed, [2014, 2015, 2016])
        self.assertEqual(sum("keine verwertbare Understat-Kopie" in line for line in log), 3)



def xgscore_page(home, away, goals, xg, day):
    """A match page as xgscore.io shows it (structure from its page titles and text)."""
    title = (f"{home} {goals[0]} - {goals[1]} {away} xG (Expected goals) Stats, Bundesliga, {day}"
             if goals else f"{home} vs {away} xG (Expected goals) Stats, Bundesliga, {day}")
    score = (f"<div class=score><span>{goals[0]}</span><b>{xg[0]:.2f}</b><span>{goals[1]}</span>"
             f"<b>{xg[1]:.2f}</b></div>" if goals else "")
    decoy = f"{goals[0]} 9.99 {goals[1]} 9.99" if goals else ""      # script text is no page text
    return (f"<!doctype html><html><head><title>{title}</title><script>var x = '{decoy}';</script>"
            f"</head><body><h1>{home} vs {away}</h1>{score}<p>xG on target 1.10</p></body></html>").encode()


class XgscoreTest(unittest.TestCase):
    """xG of the running season from xgscore.io, against a stand-in of the site."""

    def setUp(self):
        _Free.pages, _Free.cdx, _Free.copies, _Free.hits, _Free.refused = {}, {}, {}, [], set()
        self.conn = db.connect(":memory:")
        db.init(self.conn)
        games = [("oldb:1", "2026-12-12 14:30:00", "FC Bayern München", "Borussia Dortmund", 2, 1),
                 ("oldb:2", "2026-12-13 16:30:00", "1. FC Köln", "Hamburger SV", 0, 0),
                 ("oldb:3", "2026-12-14 18:30:00", "SC Freiburg", "VfB Stuttgart", None, None),
                 ("oldb:4", "2099-01-01 14:30:00", "RB Leipzig", "FC Augsburg", None, None)]
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id=i, season=2026, kickoff=k, home_name=h, away_name=a,
                                               is_result=False, xg_home=None, xg_away=None, goals_home=gh,
                                               goals_away=ga, source="openligadb") for i, k, h, a, gh, ga in games])
        self.now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        html = lambda body: (200, "text/html", body)
        links = ["/bundesliga/rb-leipzig-augsburg/xg-statistics", "/bundesliga/augsburg-mainz/xg-statistics",
                 "/bundesliga/bayern-munich-borussia-dortmund/xg-statistics",
                 "https://xgscore.io/bundesliga/koln-hamburg/xg-statistics",
                 "/bundesliga/freiburg-stuttgart/xg-statistics/"]
        _Free.pages.update({
            "/robots.txt": (200, "text/plain", b"User-agent: *\nDisallow: /account/\n"),
            "/xg-statistics/bundesliga": html(("<html><body>" + "".join(
                f'<a href="{link}">Spiel</a>' for link in links) + "</body></html>").encode()),
            "/bundesliga/bayern-munich-borussia-dortmund/xg-statistics": html(xgscore_page(
                "Bayern Munich", "Borussia Dortmund", (2, 1), (2.31, 0.87), "December 12, 2026")),
            "/bundesliga/koln-hamburg/xg-statistics": html(xgscore_page(
                "Koln", "Hamburg", (1, 0), (1.4, 0.6), "December 13, 2026")),          # not our score
            "/bundesliga/freiburg-stuttgart/xg-statistics": html(xgscore_page(
                "Freiburg", "Stuttgart", (0, 2), (0.9, 1.7), "April 4, 2026")),        # last season's game
            "/bundesliga/rb-leipzig-augsburg/xg-statistics": html(xgscore_page(
                "Red Bull Leipzig", "Augsburg", None, None, "January 1, 2099")),
        })

    def tearDown(self):
        self.conn.close()

    def fill(self):
        log = []
        with mock.patch.object(xgscore, "BASE", BASE):
            n = xgscore.fill(self.conn, 2026, log=log.append, client=quiet_client(), sleep=lambda s: None,
                             now=self.now)
        return n, log

    def test_page_reading(self):
        page = xgscore.parse_match_page(xgscore_page("Borussia M'gladbach", "Augsburg", (4, 0), (3.06, 1.61),
                                                     "January 11, 2026"))
        self.assertEqual(page, {"home": "Borussia M'gladbach", "away": "Augsburg", "day": "2026-01-11",
                                "goals": (4, 0), "xg": (3.06, 1.61)})
        self.assertIsNone(xgscore.parse_match_page(xgscore_page("A", "B", None, None, "May 1, 2027")))

    def test_club_names_of_the_site(self):
        # as they appear in xgscore.io's page titles
        for name in ("Bayern Munich", "Union Berlin", "Borussia M'gladbach", "Augsburg", "Hamburg", "Stuttgart",
                     "Red Bull Leipzig", "Freiburg", "Hoffenheim", "St. Pauli", "Wolfsburg", "Koln"):
            self.assertTrue(teams.resolve(name)[3], name)
        self.assertEqual(teams.resolve("Bayer")[0], "bayer-leverkusen")
        self.assertEqual(teams.resolve("Eintracht")[0], "eintracht-frankfurt")

    def test_club_spelling_in_page_addresses(self):
        cache = {"/bundesliga/bayern-munich-werder/xg-statistics": ["bayern-muenchen", "werder-bremen"],
                 "/bundesliga/rb-leipzig-borussia-d/xg-statistics": ["rb-leipzig", "borussia-dortmund"],
                 "/bundesliga/schalke-borussia-m/xg-statistics": ["schalke-04", "borussia-moenchengladbach"],
                 "/bundesliga/koln-hamburg/xg-statistics": ["fc-koeln", "hamburger-sv"]}
        self.assertEqual(xgscore.club_slugs(cache), {
            "bayern-muenchen": "bayern-munich", "werder-bremen": "werder", "rb-leipzig": "rb-leipzig",
            "borussia-dortmund": "borussia-d", "schalke-04": "schalke", "borussia-moenchengladbach": "borussia-m",
            "fc-koeln": "koln", "hamburger-sv": "hamburg"})

    def test_games_of_earlier_matchdays_are_found_from_the_club_spellings(self):
        # the league page links only the current matchday; this game is not linked anywhere
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id="oldb:5", season=2026, kickoff="2026-11-01 15:30:00",
                                               home_name="Hamburger SV", away_name="FC Bayern München",
                                               is_result=False, xg_home=None, xg_away=None, goals_home=1,
                                               goals_away=3, source="openligadb")])
        _Free.pages["/bundesliga/hamburg-bayern-munich/xg-statistics"] = (200, "text/html", xgscore_page(
            "Hamburg", "Bayern Munich", (1, 3), (0.8, 2.9), "November 1, 2026"))
        n, log = self.fill()
        self.assertEqual(n, 2)
        row = self.conn.execute("SELECT xg_home, xg_away FROM matches WHERE id = 'oldb:5'").fetchone()
        self.assertEqual(tuple(row), (0.8, 2.9))

    def test_pages_of_games_to_come_teach_the_club_spelling(self):
        body = xgscore_page("Freiburg", "Stuttgart", None, None, "December 20, 2026").replace(
            b"Freiburg vs Stuttgart xG", "Freiburg — Stuttgart  xG".encode())   # as the site writes it
        self.assertIsNone(xgscore.parse_match_page(body))
        self.assertEqual(xgscore.page_pairing(body), ("Freiburg", "Stuttgart"))
        self.assertEqual(xgscore.page_pairing(xgscore_page("Bayern Munich", "Union Berlin", (7, 0), (3.81, 0.41),
                                                           "September 18, 2026")), ("Bayern Munich", "Union Berlin"))
        # unplayed page on the league page -> remembered, so the clubs' spelling is known
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id="oldb:6", season=2026, kickoff="2026-11-01 15:30:00",
                                               home_name="VfB Stuttgart", away_name="Hamburger SV",
                                               is_result=False, xg_home=None, xg_away=None, goals_home=2,
                                               goals_away=0, source="openligadb")])
        _Free.pages["/bundesliga/freiburg-stuttgart/xg-statistics"] = (200, "text/html", body)
        _Free.pages["/bundesliga/stuttgart-hamburg/xg-statistics"] = (200, "text/html", xgscore_page(
            "Stuttgart", "Hamburg", (2, 0), (1.9, 0.4), "November 1, 2026"))
        n, _log = self.fill()
        self.assertIn("/bundesliga/stuttgart-hamburg/xg-statistics", _Free.hits)
        self.assertEqual(n, 2)

    def test_games_of_last_season_come_from_the_dated_page(self):
        # known only from an old archive copy: no score, no xG
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id=f"us:{i}", season=2025, kickoff=k, home_name=h, away_name=a,
                                               is_result=False, xg_home=None, xg_away=None, goals_home=None,
                                               goals_away=None, source="understat") for i, k, h, a in (
                (1, "2026-02-13 19:30:00", "FC Bayern München", "VfL Wolfsburg"),
                (2, "2026-03-01 14:30:00", "Hamburger SV", "FC Bayern München"))])
        _Free.pages["/bundesliga/bayern-munich-wolfsburg-13-02-26/xg-statistics"] = (200, "text/html", xgscore_page(
            "Bayern Munich", "Wolfsburg", (4, 0), (3.2, 0.5), "February 13, 2026"))
        log = []
        with mock.patch.object(xgscore, "BASE", BASE):
            n = xgscore.fill(self.conn, 2026, log=log.append, client=quiet_client(), sleep=lambda s: None,
                             now=self.now, earlier=[2025])
        self.assertEqual(n, 2)          # oldb:1 of this season and us:1
        row = self.conn.execute("SELECT goals_home, goals_away, xg_home, xg_away, is_result FROM matches "
                                "WHERE id = 'us:1'").fetchone()
        self.assertEqual(tuple(row), (4, 0, 3.2, 0.5, 1))
        self.assertIn("/bundesliga/hamburg-bayern-munich-01-03-26/xg-statistics", _Free.hits)   # asked, not there
        self.assertIn("3 noch ohne", log[0])
        # the page that was not there is not asked again for a while
        _Free.hits = []
        with mock.patch.object(xgscore, "BASE", BASE):
            xgscore.fill(self.conn, 2026, log=log.append, client=quiet_client(), sleep=lambda s: None,
                         now=self.now, earlier=[2025])
        self.assertNotIn("/bundesliga/hamburg-bayern-munich-01-03-26/xg-statistics", _Free.hits)
        with mock.patch.object(xgscore, "BASE", BASE):
            xgscore.fill(self.conn, 2026, log=log.append, client=quiet_client(), sleep=lambda s: None,
                         now=self.now + timedelta(days=15), earlier=[2025])
        self.assertIn("/bundesliga/hamburg-bayern-munich-01-03-26/xg-statistics", _Free.hits)

    def test_last_seasons_real_dates_and_scores_come_from_openligadb(self):
        placeholder = MatchRow(id="us:1", season=2025, kickoff="2026-02-14 14:30:00", home_name="FC Bayern München",
                               away_name="VfL Wolfsburg", is_result=False, xg_home=None, xg_away=None,
                               goals_home=None, goals_away=None, source="understat")
        with db.transaction(self.conn):
            store_matches(self.conn, [placeholder])
        real = dataclasses.replace(placeholder, kickoff="2026-02-13 19:30:00", goals_home=4, goals_away=0)
        with mock.patch.object(openligadb, "fetch_matches", return_value=openligadb_matches([real])) as fetch:
            log = []
            self.assertEqual(cli.last_season_schedule(self.conn, 2026, log=log.append), 1)
            self.assertEqual(cli.last_season_schedule(self.conn, 2026, log=log.append), 0)   # once is enough
        self.assertEqual(fetch.call_count, 1)
        row = self.conn.execute("SELECT kickoff, goals_home, goals_away, is_result FROM matches WHERE season = 2025"
                                ).fetchall()
        self.assertEqual([tuple(r) for r in row], [("2026-02-13 19:30:00", 4, 0, 0)])   # one game, still no xG

    def test_a_page_remembered_with_unknown_clubs_is_read_again(self):
        with db.transaction(self.conn):   # learned before "Bayern"/"Borussia" were known names
            db.set_meta(self.conn, xgscore.CACHE,
                        {"/bundesliga/bayern-munich-borussia-dortmund/xg-statistics": ["bayern", "borussia"]})
        n, _log = self.fill()
        self.assertEqual(n, 1)

    def test_played_games_get_their_xg_and_the_pages_are_remembered(self):
        n, log = self.fill()
        self.assertEqual(n, 1)
        row = self.conn.execute("SELECT xg_home, xg_away, source, is_result FROM matches WHERE id = 'oldb:1'").fetchone()
        self.assertEqual(tuple(row), (2.31, 0.87, "xgscore.io", 1))
        self.assertEqual(log[0], "xgscore.io: 1 Spiel mit xG eingetragen, 2 noch ohne (5 Seiten abgerufen)")   # 2 league pages, 3 games
        self.assertIn("  1. FC Köln – Hamburger SV: Ergebnis 1:0 passt nicht zu 0:0 – übersprungen", log)
        self.assertIn("  SC Freiburg – VfB Stuttgart: Seite zeigt noch das Spiel vom 04.04.2026", log)
        fetched = [h for h in _Free.hits if h.startswith("/bundesliga/")]
        self.assertNotIn("/bundesliga/rb-leipzig-augsburg/xg-statistics", fetched)   # not needed, not asked
        self.assertNotIn("/bundesliga/augsburg-mainz/xg-statistics", fetched)
        # next run: straight to the known pages, no league page
        _Free.hits = []
        n, log = self.fill()
        self.assertEqual(n, 0)
        self.assertEqual(sorted(h for h in _Free.hits if h != "/robots.txt"),
                         ["/bundesliga/freiburg-stuttgart/xg-statistics", "/bundesliga/koln-hamburg/xg-statistics"])
        _Free.hits = []
        with mock.patch.object(xgscore, "MAX_PAGES", 1):       # the budget holds for known pages too
            self.fill()
        self.assertEqual(len([h for h in _Free.hits if h != "/robots.txt"]), 1)

    def test_nothing_to_do_means_no_request(self):
        with db.transaction(self.conn):
            self.conn.execute("UPDATE matches SET is_result = 1, xg_home = 1, xg_away = 1")
        self.assertEqual(self.fill(), (0, []))
        self.assertEqual(_Free.hits, [])

    def test_robots_txt_is_obeyed(self):
        _Free.pages["/robots.txt"] = (200, "text/plain", b"User-agent: *\nDisallow: /bundesliga/\n")
        n, log = self.fill()
        self.assertEqual(n, 0)
        self.assertFalse([h for h in _Free.hits if h.startswith("/bundesliga/")])
        self.assertIn("xgscore.io: robots.txt sperrt", log[0])

    def test_pages_per_run_are_limited(self):
        with mock.patch.object(xgscore, "MAX_PAGES", 2):
            n, log = self.fill()
        self.assertEqual(len([h for h in _Free.hits if h != "/robots.txt"]), 2)

    def test_site_down(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            closed = f"http://127.0.0.1:{probe.getsockname()[1]}"
        log = []
        with mock.patch.object(xgscore, "BASE", closed):
            n = xgscore.fill(self.conn, 2026, log=log.append, client=quiet_client(), sleep=lambda s: None,
                             now=self.now)
        self.assertEqual(n, 0)
        self.assertTrue(log[0].startswith("xgscore.io nicht erreichbar"))

class UpdateWithoutUnderstatTest(unittest.TestCase):
    """`xgelo update` with understat.com down: old seasons from the archive, the
    running one from an archive copy (first half) plus the OpenLigaDB fixture list."""

    def setUp(self):
        _Free.pages, _Free.cdx, _Free.copies, _Free.hits, _Free.refused = {}, {}, {}, [], set()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "f.sqlite")
        by_season: dict = {}
        for r in synthetic.all_rows(2016):
            by_season.setdefault(r.season, []).append(r)
        self.by_season = by_season
        for season, rows in by_season.items():
            address = f"https://understat.com/getLeagueData/Bundesliga/{season}"
            stamp = f"{season + 1}0701000000" if season < 2016 else "20161101000000"
            _Free.cdx[address] = [[stamp, address]]
            dates = understat_dates(rows, played_until=None if season < 2016 else 153)
            _Free.copies[(stamp, address)] = json.dumps({"dates": dates}).encode()
        _Free.pages["/getmatchdata/bl1/2016"] = (200, "application/json",
                                                 json.dumps(openligadb_matches(by_season[2016])).encode())

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(understat, "BASE", BASE), \
                mock.patch.object(wayback, "ARCHIVE", BASE), \
                mock.patch.object(openligadb, "BASE", BASE), \
                mock.patch.object(xgscore, "BASE", BASE), \
                mock.patch.object(xgscore, "Client", quiet_client), \
                mock.patch.object(xgscore, "time", mock.Mock()), \
                mock.patch.object(understat, "Client", quiet_client), \
                mock.patch.object(wayback, "Client", quiet_client), \
                mock.patch.object(openligadb, "Client", quiet_client), \
                mock.patch.object(understat, "time", mock.Mock()), \
                mock.patch.object(wayback, "time", mock.Mock()), \
                mock.patch.object(openligadb, "fetch_second_division_table", side_effect=RuntimeError("offline")), \
                mock.patch.object(cli, "current_season", return_value=2016), \
                mock.patch.object(config, "FIRST_SEASON", 2014), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, *argv])
        return code, out.getvalue() + err.getvalue()

    def counts(self):
        conn = db.connect(self.path, readonly=True)
        try:
            return {tuple(r)[:3]: r[3] for r in conn.execute(
                "SELECT season, source, is_result, COUNT(*) FROM matches GROUP BY 1, 2, 3 ORDER BY 1, 2, 3")}
        finally:
            conn.close()

    def test_free_sources_fill_in_for_understat(self):
        code, text = self.run_cli("update")
        self.assertEqual(code, 0, text)
        self.assertIn("versuche Kopien im Webarchiv", text)
        self.assertIn("Webarchiv 2014/15: Understat-Kopie vom 01.07.2015, 306 Spiele, 306 mit xG", text)
        self.assertIn("Webarchiv 2016/17: Understat-Kopie vom 01.11.2016, 306 Spiele, 153 mit xG", text)
        self.assertIn("OpenLigaDB 2016/17: Spielplan mit 306 Spielen, 306 davon gespielt", text)
        self.assertIn("xgscore.io: 0 Spiele mit xG eingetragen, 153 noch ohne", text)   # the site has none here
        self.assertEqual(self.counts(), {
            (2014, "understat-archiv", 1): 306, (2015, "understat-archiv", 1): 306,
            (2016, "openligadb", 0): 153, (2016, "understat-archiv", 1): 153})

        conn = db.connect(self.path, readonly=True)
        try:
            fresh = queries.freshness(conn)
            self.assertEqual((fresh["unrated"], fresh["stale"]), (153, False))
            html = render.page("Test", "", "/", {"freshness": fresh})
            self.assertIn("xG fehlen:", html)
            self.assertIn("153 gespielte Spiele", html)
            self.assertEqual(queries.fixtures(conn), [])   # played games are no fixtures, xG or not
            waiting = conn.execute("SELECT id, goals_home, goals_away FROM matches WHERE source = 'openligadb' "
                                   "ORDER BY kickoff, id LIMIT 1").fetchone()
            page_html = render.match_page(conn, {}, waiting["id"])
            self.assertIn(f"gespielt {waiting['goals_home']}:{waiting['goals_away']}, xG fehlen noch", page_html)
            self.assertEqual(len(queries.matches(conn, season=2016, played=False)), 153)
            open_game = conn.execute("SELECT m.home, m.away FROM matches m WHERE m.source = 'openligadb' "
                                     "ORDER BY m.kickoff, m.id LIMIT 1").fetchone()
        finally:
            conn.close()

        # one game by hand; a second run keeps it and adds nothing twice
        code, text = self.run_cli("xg", open_game["home"], open_game["away"], "1,8", "0,6", "--season", "2016")
        self.assertEqual(code, 0, text)
        self.assertIn("xG 1.80:0.60 eingetragen", text)
        code, text = self.run_cli("update")
        self.assertEqual(code, 0, text)
        self.assertIn("Import: 0 neu, 0 geändert, 459 unverändert", text)   # no back and forth
        counts = self.counts()
        self.assertEqual(counts[(2016, "manuell", 1)], 1)
        self.assertEqual(counts[(2016, "openligadb", 0)], 152)
        self.assertEqual(sum(v for (season, _s, _r), v in counts.items() if season == 2016), 306)

    def test_every_source_down(self):
        _Free.cdx, _Free.pages = {}, {}
        code, text = self.run_cli("update")
        self.assertEqual(code, 2)
        self.assertIn("Keine Daten erhalten", text)

    def test_switches_off(self):
        with mock.patch.object(config, "USE_WAYBACK", False), \
                mock.patch.object(config, "USE_OPENLIGADB_FIXTURES", False), \
                mock.patch.object(config, "USE_XGSCORE", False):
            code, text = self.run_cli("update")
        self.assertEqual(code, 2)
        self.assertFalse([h for h in _Free.hits if h.startswith(("/cdx", "/web", "/getmatchdata"))])


class ManualTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)
        games = [("oldb:1", "2026-12-12 14:30:00", "FC Bayern München", "Borussia Dortmund", 2, 1),
                 ("oldb:2", "2026-12-13 16:30:00", "1. FC Köln", "Hamburger SV", 0, 0),
                 ("oldb:3", "2026-12-14 18:30:00", "SC Freiburg", "VfB Stuttgart", None, None),
                 ("oldb:4", "2099-01-01 14:30:00", "RB Leipzig", "FC Augsburg", None, None)]
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id=i, season=2026, kickoff=k, home_name=h, away_name=a,
                                               is_result=False, xg_home=None, xg_away=None, goals_home=gh,
                                               goals_away=ga, source="openligadb") for i, k, h, a, gh, ga in games])
        self.now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.conn.close()

    def test_pairs(self):
        for text, pair in (("1,8 0,6", (1.8, 0.6)), ("1.8:0.6", (1.8, 0.6)), ("1,8-0,6", (1.8, 0.6)),
                           ("1.8,0.6", (1.8, 0.6)), ("2 1", (2.0, 1.0)), (" 0,35 / 2,4 ", (0.35, 2.4))):
            self.assertEqual(manual.parse_pair(text), pair, text)
        for text in ("", "1,8", "1,8,0,6", "a b", "-1 2", "16 0", "1 2 3"):
            self.assertIsNone(manual.parse_pair(text), text)

    def test_games_in_copied_text(self):
        text = ("Sa 12.12. 15:30  FC Bayern München 2 2,31 - 0,87 1 Borussia Dortmund\n"
                "RB Leipzig\n1.45\n0.98\nVfB Stuttgart\n"
                "Union Berlin  Werder Bremen  1.12  1.60  Ballbesitz 54 %\n"
                "Mainz 05 12.3 4.4 SC Freiburg\n")                      # season sums, not a game
        self.assertEqual(manual.games_in_text(text), [
            ("bayern-muenchen", "borussia-dortmund", 2.31, 0.87), ("rb-leipzig", "vfb-stuttgart", 1.45, 0.98),
            ("union-berlin", "werder-bremen", 1.12, 1.6)])

    def test_team_tables_are_no_games(self):
        for text in ("1 Bayern 2.10 0.90\n2 Dortmund 1.95 1.20\n3 Leipzig 1.80 1.10\n",
                     "Union Berlin\n1 Bayern 2.10 0.90\n2 Dortmund 1.95 1.20\n",   # a club just before it
                     "Bayern 2.1 Dortmund 1.9 Leipzig 1.8 Stuttgart 1.7\n",
                     "Bayern 45.21 12.33 Dortmund 38.10 20.50\n",
                     "Bayern 2.10 0.90 Dortmund 1.95\n",                              # a third column
                     "FC Bayern München 2.31 0.87 Borussia Dortmund 4.5 % Ballverluste\n"[:0]):
            self.assertEqual(manual.games_in_text(text), [], text)

    def test_percentages_are_no_xg(self):
        self.assertEqual(manual.games_in_text("FC Bayern München 2.31 0.87 Borussia Dortmund 4.5 % Ballverluste"),
                         [("bayern-muenchen", "borussia-dortmund", 2.31, 0.87)])

    def test_plan_from_text(self):
        text = ("FC Bayern München 2.31 0.87 Borussia Dortmund\n"
                "1. FC Köln 0.95 1.10 Hamburger SV\n"
                "RB Leipzig 1.20 0.40 FC Augsburg\n"                 # still to come
                "SC Freiburg 1.50 0.70 VfB Stuttgart\nSC Freiburg 1.55 0.70 VfB Stuttgart\n"
                "Mainz 05 1.00 1.00 Union Berlin\n"                  # not in this season
                "Borussia Dortmund 0.80 1.90 FC Bayern München\n")   # the return game, not played
        todo, notes = manual.plan_from_text(self.conn, text, 2026, self.now)
        self.assertEqual([(r["id"], xh, xa) for r, xh, xa in todo], [("oldb:1", 2.31, 0.87), ("oldb:2", 0.95, 1.1)])
        self.assertEqual(notes, [
            "RB Leipzig – FC Augsburg: noch nicht gespielt – übersprungen",
            "SC Freiburg – VfB Stuttgart: verschiedene Werte im Text (1.50:0.70, 1.55:0.70) – übersprungen",
            "2 Paarung(en) im Text ohne Spiel in der Saison 2026/27 (andere Saison oder Gastteam zuerst genannt)"])
        with db.transaction(self.conn):
            manual.set_xg(self.conn, "oldb:1", 2.31, 0.87)
            self.conn.execute("UPDATE matches SET is_result = 1, xg_home = 1, xg_away = 1, source = 'understat' "
                              "WHERE id = 'oldb:2'")
        todo, notes = manual.plan_from_text(self.conn, text, 2026, self.now)
        self.assertEqual(todo, [])                     # same values again: nothing to do
        self.assertIn("1. FC Köln – Hamburger SV: hat schon xG 1.00:1.00 (understat) – unverändert", notes)

    def test_played_games_without_xg(self):
        rows = manual.played_without_xg(self.conn, self.now)
        self.assertEqual([r["id"] for r in rows], ["oldb:1", "oldb:2", "oldb:3"])   # not the future one
        self.assertEqual(manual.describe(rows[0]), "Sa 12.12.2026 15:30  FC Bayern München – Borussia Dortmund  (2:1)")

    def test_asking_game_by_game(self):
        answers = iter(["", "kaputt", "0,9 1,4", "q"])
        out = []
        rows = manual.played_without_xg(self.conn, self.now)
        entered = manual.ask(self.conn, rows, read=lambda prompt: next(answers), write=out.append)
        self.assertEqual(entered, 1)
        row = self.conn.execute("SELECT is_result, xg_home, xg_away, source FROM matches WHERE id = 'oldb:2'").fetchone()
        self.assertEqual(tuple(row), (1, 0.9, 1.4, "manuell"))
        self.assertTrue(any("nicht verstanden" in line for line in out))
        self.assertEqual(self.conn.execute("SELECT SUM(is_result) FROM matches").fetchone()[0], 1)

    def test_a_late_fixture_list_keeps_the_values(self):
        manual.set_xg(self.conn, "oldb:1", 2.2, 0.7)
        again = MatchRow(id="oldb:1", season=2026, kickoff="2026-12-12 14:30:00", home_name="FC Bayern München",
                         away_name="Borussia Dortmund", is_result=False, xg_home=None, xg_away=None,
                         goals_home=2, goals_away=1, source="openligadb")
        self.assertEqual(store_matches(self.conn, [again])["unchanged"], 1)
        understat_row = MatchRow(id="us:99", season=2026, kickoff="2026-12-12 14:30:00", home_name="Bayern Munich",
                                 away_name="Dortmund", is_result=True, xg_home=2.31, xg_away=0.66,
                                 goals_home=2, goals_away=1, source="understat")
        store_matches(self.conn, [understat_row])   # Understat back: its numbers replace the typed ones
        row = self.conn.execute("SELECT xg_home, source FROM matches WHERE id = 'oldb:1'").fetchone()
        self.assertEqual(tuple(row), (2.31, "understat"))

    def test_find_match_errors(self):
        self.assertEqual(manual.find_match(self.conn, 2026, "Bayern", "BVB")["id"], "oldb:1")
        with self.assertRaises(RuntimeError) as cm:
            manual.find_match(self.conn, 2026, "FC Phantasia", "BVB")
        self.assertIn("unbekannt", str(cm.exception))
        with self.assertRaises(RuntimeError) as cm:
            manual.find_match(self.conn, 2026, "BVB", "Bayern")       # the return game is not in the list
        self.assertIn("Kein Spiel Borussia Dortmund – FC Bayern München", str(cm.exception))


class XgCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "x.sqlite")
        conn = db.connect(self.path)
        try:
            db.init(conn)
            with db.transaction(conn):
                store_matches(conn, [MatchRow(id="oldb:1", season=2026, kickoff="2026-12-12 14:30:00",
                                              home_name="FC Bayern München", away_name="Borussia Dortmund",
                                              is_result=False, xg_home=None, xg_away=None, goals_home=2,
                                              goals_away=1, source="openligadb")])
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv, tty=False):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "current_season", return_value=2026), \
                mock.patch("sys.stdin", mock.Mock(isatty=lambda: tty)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_list_and_errors(self):
        code, out, _ = self.run_cli("xg", "--list")
        self.assertEqual(code, 0)
        self.assertIn("FC Bayern München – Borussia Dortmund  (2:1)", out)
        code, _, err = self.run_cli("xg")
        self.assertEqual(code, 2)
        self.assertIn("braucht ein Terminal", err)
        code, _, err = self.run_cli("xg", "Bayern", "Dortmund", "1,8")
        self.assertEqual(code, 2)
        self.assertIn("Erwartet: HEIM GAST XG_HEIM XG_GAST", err)
        code, _, err = self.run_cli("xg", "Bayern", "Dortmund", "viel", "0,6")
        self.assertEqual(code, 2)
        self.assertIn("nicht lesbar", err)

    def test_correction_names_the_old_value(self):
        code, out, err = self.run_cli("xg", "Bayern", "Dortmund", "1,8", "0,6", "--no-compute")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("xg", "Bayern", "Dortmund", "1,9", "0,6", "--no-compute")
        self.assertIn("vorher 1.80:0.60, Quelle manuell", out)
        code, out, _ = self.run_cli("xg", "--list")
        self.assertIn("Alle gespielten Spiele haben xG-Werte.", out)


if __name__ == "__main__":
    unittest.main()

    def test_text_with_preview_then_yes(self):
        text = os.path.join(self.tmp.name, "kopiert.txt")
        with open(text, "w", encoding="utf-8") as fh:
            fh.write("Bundesliga 14. Spieltag\nFC Bayern München 2 2.31 – 0.87 1 Borussia Dortmund\n")
        code, out, _ = self.run_cli("xg", "--text", text)
        self.assertEqual(code, 0)
        self.assertIn("FC Bayern München – Borussia Dortmund  (2:1)  xG 2.31:0.87", out)
        self.assertIn("Nichts gespeichert – 1 Spiel gefunden. Prüfen und mit --yes übernehmen.", out)
        with mock.patch("builtins.input", return_value="j"):
            code, out, _ = self.run_cli("xg", "--text", text, "--no-compute", tty=True)
        self.assertIn("1 Spiel eingetragen.", out)
        conn = db.connect(self.path)
        try:
            row = conn.execute("SELECT xg_home, xg_away, source, is_result FROM matches").fetchone()
        finally:
            conn.close()
        self.assertEqual(tuple(row), (2.31, 0.87, "manuell", 1))
        code, out, _ = self.run_cli("xg", "--text", text, "--yes")
        self.assertIn("Keine neuen xG-Werte", out)
