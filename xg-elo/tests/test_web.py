import csv
import gzip
import io
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from xgelo import promotions, teams
from xgelo.web import server
from tests import synthetic


def setUpModule():
    global TMP, BASE, SRV, MATCH_ID, FIXTURE_ID
    TMP = tempfile.TemporaryDirectory()
    path = os.path.join(TMP.name, "web.sqlite")
    conn = synthetic.build_db(path, last_season=2016, unplayed_last=30)
    MATCH_ID = conn.execute("SELECT id FROM matches WHERE is_result = 1 AND season = 2016 LIMIT 1").fetchone()[0]
    FIXTURE_ID = conn.execute("SELECT id FROM matches WHERE is_result = 0 LIMIT 1").fetchone()[0]
    conn.close()
    SRV = server.make_server("127.0.0.1", 0, path, quiet=True)
    threading.Thread(target=SRV.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{SRV.server_address[1]}"


def tearDownModule():
    SRV.shutdown()
    SRV.server_close()
    TMP.cleanup()


def get(path, headers=None):
    req = urllib.request.Request(BASE + path, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


class PagesTest(unittest.TestCase):
    def test_pages_render(self):
        paths = ["/", "/?datum=2015-03-01", "/spiele", "/spiele?saison=2014", "/spiele?saison=alle&verein=fc-koeln",
                 "/spiele?saison=kaputt", f"/spiel/{MATCH_ID}", f"/spiel/{FIXTURE_ID}", "/verein/bayern-muenchen",
                 "/verein/fc-koeln?ab=alle", "/vorschau", "/tabelle", "/tabelle?saison=2015", "/aufstieg",
                 "/system", "/api", "/kicktipp", "/kicktipp/eintragen", "/kicktipp/widget", "/fakten", "/fakten?saison=2016", "/duell", "/duell?heim=fc-koeln&gast=bayern-muenchen",
                 "/duell?heim=kaputt&gast=bayern-muenchen", "/duell?heim=fc-koeln&gast=fc-koeln"]
        for p in paths:
            status, headers, body = get(p)
            self.assertEqual(status, 200, p)
            self.assertIn("text/html", headers["Content-Type"], p)
            text = body.decode("utf-8")
            self.assertIn("</html>", text, p)
            self.assertNotIn("Traceback", text, p)

    def test_match_page_shows_grid_and_history(self):
        text = get(f"/spiel/{MATCH_ID}")[2].decode()
        self.assertIn('class="pg big"', text)
        self.assertEqual(len(re.findall(r'<td class="c( hit)?"', text)), 25)      # the 5x5 grid
        self.assertIn('class="c hit"', text)
        self.assertIn('id="match-chart"', text)

    def test_real_result_next_to_the_xg_result(self):
        text = get(f"/spiel/{MATCH_ID}")[2].decode()
        self.assertRegex(text, r"xG-Ergebnis · echt \d+:\d+")
        self.assertIn("xG von synthetic", text)                       # the source of this game
        matches = get("/spiele?saison=2016")[2].decode()
        self.assertRegex(matches, r'<small class="real" title="echtes Ergebnis">echt \d+:\d+</small>')

    def test_footer_names_the_real_sources(self):
        text = get("/")[2].decode()
        self.assertNotIn("xG-Daten: Understat", text)
        self.assertRegex(text, r"xG-Daten 2016/17: synthetic \(\d+\)")

    def test_matches_open_on_the_current_matchday(self):
        text = get("/spiele")[2].decode()
        self.assertIn('<nav class="md-jump"', text)
        self.assertEqual(len(re.findall(r'<h2 id="st\d+" data-jump>', text)), 1)
        self.assertNotIn('" data-jump>', get("/spiele?saison=2014")[2].decode())   # an old season opens at the top

    def test_numbers_for_every_part_of_the_1x2_bar(self):
        text = get("/")[2].decode()
        self.assertIn('<div class="bar-cap"><span class="bh"><em>1 · </em>', text)
        self.assertIn('href="/system#tilt"', text)
        self.assertIn('id="tilt"', get("/system")[2].decode())

    def test_pager_says_what_it_links(self):
        text = get(f"/spiel/{MATCH_ID}")[2].decode()
        self.assertRegex(text, r"(voriges|nächstes) Spiel: (gegen|bei) ")

    def test_grid_of_an_older_version(self):
        from xgelo.web import render
        html = render.prob_grid([[0.1, 0.1, 0.05, 0.05]] * 4, (3, 0))      # 4x4, X = 3 or more
        self.assertEqual(re.findall(r"<th>([^<]*)</th>", html)[:4], ["0", "1", "2", "X"])
        self.assertEqual(len(re.findall(r'<td class="c( hit)?"', html)), 16)
        self.assertEqual(html.count("c hit"), 1)

    def test_kicktipp_csv(self):
        status, headers, body = get("/api/kicktipp.csv")
        self.assertEqual(status, 200)
        lines = body.decode().strip().splitlines()
        self.assertEqual(lines[0].split(",")[:5], ["Date", "Home", "Away", "Tip", "ExpectedPoints"])
        self.assertGreater(len(lines), 1)
        self.assertRegex(lines[1].split(",")[3], r"^[0-4]:[0-4]$")
        self.assertEqual(lines[0].split(",")[9:], ["FavouriteTip", "FavouriteExpectedPoints", "KickoffGermanTime",
                                                   "MarketTip", "MarketExpectedPoints"])

    def test_tips_for_the_fill_helper(self):
        status, headers, body = get("/api/kicktipp.json")
        data = json.loads(body)
        self.assertEqual((status, headers["Access-Control-Allow-Origin"]), (200, "https://www.kicktipp.de"))
        t = data["tips"][0]
        self.assertEqual(t["source"], "xg")
        self.assertEqual(data["clubs"][teams.normalize(teams.display_name(t["home"]))], t["home"])
        self.assertIsNone(get("/api/kicktipp.csv")[1]["Access-Control-Allow-Origin"])

    def test_widget_data(self):
        data = json.loads(get("/api/widget.json")[2])
        self.assertEqual(len(data["games"]), 9)
        g = data["games"][0]
        self.assertRegex(g["kickoff"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertRegex(g["tip"], r"^\d:\d$")
        self.assertTrue(g["home_short"] and g["home"] and g["fresh"] is False)
        self.assertIsNone(data["record"])
        self.assertNotIn("__BASE__", get("/kicktipp/widget")[2].decode())

    def test_fill_helper_knows_its_own_address(self):
        ask = {"Host": "pi.example.ts.net", "X-Forwarded-Proto": "https"}
        self.assertIn('const base = "https://pi.example.ts.net"', get("/kicktipp.user.js", ask)[2].decode())
        page = get("/kicktipp/eintragen", ask)[2].decode()
        self.assertIn("javascript:", page)
        self.assertNotIn("__BASE__", page)
        self.assertNotIn("__FILL__", page)
        self.assertNotIn("alert(1)", get("/kicktipp.user.js", {"Host": 'x";alert(1);"'})[2].decode())

    def test_xg_table_shows_luck(self):
        text = get("/tabelle?saison=2015")[2].decode()
        self.assertIn("Glück / Pech", text)
        self.assertRegex(text, r'<td class="n">\d+</td><td class="n">(<span[^>]*>)?[+−]?\d+')

    def test_team_page_has_chart_data(self):
        text = get("/verein/bayern-muenchen?ab=alle")[2].decode()
        start = text.index('class="chart-data"')
        payload = text[text.index(">", start) + 1:text.index("</script>", start)]
        series = json.loads(payload)
        self.assertEqual(series[0]["name"], "FC Bayern München")
        self.assertGreater(len(series[0]["pts"]), 90)

    def test_team_extremes_skip_the_burn_in(self):
        from unittest import mock
        from xgelo import config, db
        from xgelo.web import queries
        conn = db.connect(SRV.RequestHandlerClass.db_path, readonly=True)
        try:
            # the test data ends before the displayed seasons: extremes over everything
            t = queries.team(conn, "borussia-dortmund")
            self.assertIsNone(t["extremes_since"])
            self.assertEqual(t["worst"]["elo"], min(r["elo"] for r in t["history"] if r["kind"] == "match"))
            with mock.patch.object(config, "DISPLAY_FROM_SEASON", 2015):
                t = queries.team(conn, "borussia-dortmund")
            later = [r for r in t["history"] if r["date"] >= "2015-07-01" and r["kind"] == "match"]
            self.assertEqual(t["extremes_since"], 2015)
            self.assertEqual((t["best"]["elo"], t["worst"]["elo"]),
                             (max(r["elo"] for r in later), min(r["elo"] for r in later)))
            self.assertGreaterEqual(t["worst"]["date"], "2015-07-01")
            for r in (t["best"], t["worst"]):
                self.assertEqual(r["match"]["id"], r["match_id"])
        finally:
            conn.close()

    def test_system_page_shows_forecast_quality(self):
        text = get("/system")[2].decode()
        self.assertIn("Prognosegüte", text)
        self.assertIn("ohne Blick in die Zukunft", text)
        self.assertIn("Über dieselben Spiele läge ihr RPS bei", text)
        self.assertIn('id="calibration-chart"', text)
        self.assertIn("2015/16", text)
        last = max(promotions.load_curated())
        self.assertIn(f"bis zum Wechsel in die Saison {last}/{(last + 1) % 100:02d} sind sie kuratiert", text)

    def test_forecast_quality_of_a_database_from_an_older_version(self):
        import sqlite3
        from xgelo import db
        from xgelo.web import queries, render
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.sqlite")
            src, dst = sqlite3.connect(SRV.RequestHandlerClass.db_path), sqlite3.connect(path)
            src.backup(dst)
            src.close()
            dst.execute("DELETE FROM meta WHERE key = 'forecast'")   # computed before the walk-forward existed
            dst.commit()
            dst.close()
            conn = db.connect(path, readonly=True)
            try:
                rep = queries.forecast_report(conn)
                self.assertFalse(rep["walk_forward"])
                self.assertEqual(rep["from_season"], 2015)
                self.assertIn("leicht geschönt", render._forecast_section(conn))
            finally:
                conn.close()

    def test_stale_banner_for_visitors_details_for_the_operator(self):
        for p in ("/", "/spiele"):
            text = get(p)[2].decode()
            self.assertIn("Daten nicht aktuell", text, p)
            self.assertNotIn("journalctl", text, p)          # no commands for visitors
        self.assertNotIn("Daten nicht aktuell", get("/duell")[2].decode())
        system = get("/system")[2].decode()
        self.assertIn('id="betrieb"', system)
        self.assertRegex(system, r"<summary>Die \d+ Spiele ohne xG</summary>")      # the list behind the note
        self.assertIn("journalctl -u xgelo-update", system)

    def test_duel_page(self):
        text = get("/duell?heim=fc-koeln&gast=bayern-muenchen")[2].decode()
        self.assertIn("1. FC Köln – FC Bayern München", text)
        self.assertEqual(len(re.findall(r'<td class="m( hit)?"', text)), 18 * 17)
        self.assertEqual(len(re.findall(r'<td class="m hit"', text)), 1)
        self.assertIn('href="/duell?heim=bayern-muenchen&amp;gast=fc-koeln"', text)   # swap home advantage
        self.assertIn('<td class="c', text)   # the 5x5 grid of the selected pairing
        default = get("/duell?heim=fc-koeln&gast=fc-koeln")[2].decode()   # invalid pair: top two clubs
        self.assertEqual(len(re.findall(r'<td class="m hit"', default)), 1)

    def test_duel_page_lists_earlier_meetings(self):
        import sqlite3
        conn = sqlite3.connect(SRV.RequestHandlerClass.db_path)
        rows = conn.execute(
            "SELECT m.home, c.xr_home, c.xr_away FROM matches m LEFT JOIN match_calc c ON c.match_id = m.id "
            "WHERE (m.home = 'fc-koeln' AND m.away = 'bayern-muenchen') "
            "OR (m.home = 'bayern-muenchen' AND m.away = 'fc-koeln')").fetchall()
        conn.close()
        played = [(h, a) if home == "fc-koeln" else (a, h) for home, h, a in rows if h is not None]
        w = sum(f > a for f, a in played)
        d = sum(f == a for f, a in played)
        self.assertGreater(len(played), 2)
        text = get("/duell?heim=fc-koeln&gast=bayern-muenchen")[2].decode()
        section = re.search(r'<section id="bilanz">(.*?)</section>', text, re.S).group(1)
        self.assertIn("seit 2014/15", section)   # the test data ends before the displayed seasons
        self.assertEqual(section.count('<tr><td class="when">'), len(rows))   # played and scheduled
        self.assertIn(f"{len(played)} Duelle gespielt", section)
        self.assertIn(f"{d} Remis", section)
        self.assertIn(f"{w} Sieg", section)
        card = re.search(r'<section class="card" id="detail">(.*?)</section>', text, re.S).group(1)
        self.assertIn(f'Seit 2014/15: {len(played)} Duelle gespielt', card)   # summary next to the forecast
        self.assertIn('<a href="#bilanz">alle Spiele</a>', card)
        from xgelo import db
        from xgelo.web import render
        conn = db.connect(SRV.RequestHandlerClass.db_path, readonly=True)
        try:   # a club that never played in the league
            line, section = render._meetings(conn, "fc-koeln", "sv-elversberg", "Köln")
            self.assertEqual(line, "Seit 2014/15 kein Bundesliga-Duell.")
            self.assertIn(line, section)
        finally:
            conn.close()

    def test_duel_page_before_first_compute_with_pairings(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.sqlite")
            src = sqlite3.connect(SRV.RequestHandlerClass.db_path)
            dst = sqlite3.connect(path)
            src.backup(dst)
            src.close()
            dst.execute("DROP TABLE pairings")
            dst.commit()
            dst.close()
            from xgelo import db
            from xgelo.web import queries, render
            conn = db.connect(path, readonly=True)
            try:
                self.assertEqual(queries.pairings(conn), [])
                self.assertIn("Noch nicht berechnet", render.duel_page(conn, queries.meta(conn), None, None))
            finally:
                conn.close()

    def test_not_found(self):
        for p in ("/nix", "/verein/gibt-es-nicht", "/spiel/us:0", "/static/../server.py", "/static/%2e%2e/server.py"):
            self.assertEqual(get(p)[0], 404, p)

    def test_html_escaping_of_query(self):
        text = get('/?datum=2015-03-01"><script>alert(1)</script>')[2].decode()
        self.assertNotIn("<script>alert(1)</script>", text)

    def test_ranking_date_is_checked(self):
        for raw in ("garbage", "2020-13-01", "2021-02-29", "%3Ci%3Ex"):
            status, _, body = get("/?datum=" + raw)
            self.assertEqual(status, 200, raw)
            self.assertIn("kein gültiges Datum", body.decode(), raw)
        self.assertIn("„&lt;i&gt;x“", body.decode())   # the input is shown escaped
        text = get("/?datum=1999-01-01")[2].decode()
        self.assertIn("Die Wertung beginnt am", text)
        self.assertIn("Heimvorteil 50 Elo-Punkte", text)   # the HFA of that day, not today's
        self.assertIn('<table class="rank">', text)   # a ranking, not the empty-database page
        self.assertIn("in der Zukunft", get("/?datum=2999-12-31")[2].decode())
        text = get("/?datum=2015-3-1")[2].decode()     # single-digit month and day are fine
        self.assertIn('value="2015-03-01"', text)
        self.assertNotIn('class="info"', text)
        for p in ("/api/rangliste.csv?datum=garbage", "/api/2020-02-30"):
            self.assertEqual(get(p)[0], 400, p)
        self.assertEqual(get("/api/rangliste.csv?datum=2015-3-1")[0], 200)

    def test_static_links_follow_the_file_contents(self):
        import hashlib
        from pathlib import Path
        from xgelo.web import render
        static = Path(render.__file__).resolve().parent / "static"
        digest = hashlib.sha256()
        for f in sorted(static.iterdir()):
            if f.is_file():
                digest.update(f.name.encode() + b"\0" + f.read_bytes())
        token = digest.hexdigest()[:12]
        text = get("/")[2].decode()
        # stylesheet and script are in the page itself (no second request to fail)
        self.assertIn("<style>" + (static / "style.css").read_text(encoding="utf-8") + "</style>", text)
        self.assertIn("<script>" + (static / "app.js").read_text(encoding="utf-8") + "</script>", text)
        self.assertNotIn('href="/static/', text)
        self.assertEqual(render.ASSET_TOKEN, token)
        self.assertEqual(get(f"/static/style.css?v={token}")[0], 200)      # still served

    def test_gzip(self):
        status, headers, body = get("/spiele", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertIn(b"</html>", gzip.decompress(body))

    def test_static_and_health(self):
        self.assertEqual(get("/static/style.css")[0], 200)
        self.assertEqual(get("/static/app.js")[0], 200)
        self.assertEqual(get("/healthz")[2], b"ok\n")


class ApiTest(unittest.TestCase):
    def rows(self, path):
        status, headers, body = get(path)
        self.assertEqual(status, 200, path)
        self.assertIn("text/csv", headers["Content-Type"])
        return list(csv.reader(io.StringIO(body.decode("utf-8"))))

    def test_ranking(self):
        rows = self.rows("/api/2016-12-01")
        self.assertEqual(rows[0], ["Rank", "Club", "Country", "Level", "Elo", "From", "To"])
        self.assertEqual(len(rows), 19)
        self.assertEqual([r[0] for r in rows[1:]], [str(i) for i in range(1, 19)])
        elos = [float(r[4]) for r in rows[1:]]
        self.assertEqual(elos, sorted(elos, reverse=True))
        for r in rows[1:]:
            self.assertLessEqual(r[5], "2016-12-01")
            self.assertGreaterEqual(r[6], "2016-12-01")

    def test_club_history(self):
        a = self.rows("/api/verein/fc-koeln.csv")
        b = self.rows("/api/Koeln")
        self.assertEqual(a, b)
        for prev, cur in zip(a[1:], a[2:]):
            self.assertLess(prev[6], cur[5])

    def test_matches_and_fixtures(self):
        rows = self.rows("/api/spiele.csv?saison=2016")
        self.assertEqual(len(rows), 1 + 306)
        self.assertIn("R:X-X", rows[0])
        fx = self.rows("/api/Fixtures")
        self.assertEqual(len(fx), 1 + 36)
        for r in fx[1:]:
            self.assertAlmostEqual(sum(float(x) for x in r[7:]), 1.0, places=2)

    def test_duels_csv(self):
        rows = self.rows("/api/duelle.csv")
        self.assertEqual(rows[0][:9], ["Home", "Away", "Elo_Home", "Elo_Away", "HFA", "EloPct", "P_Home", "P_Draw",
                                       "P_Away"])
        self.assertEqual(len(rows), 1 + 18 * 17)
        for r in rows[1:]:
            self.assertAlmostEqual(sum(float(x) for x in r[9:]), 1.0, places=2)

    def test_status(self):
        data = json.loads(get("/api/status.json")[2])
        self.assertEqual(data["seasons"], [2014, 2015, 2016])
        self.assertIsNotNone(data["computed_at"])
        # the synthetic 2016/17 games from matchday 31 on lie in the past without xG and were never imported
        self.assertEqual((data["overdue_matches"], data["stale"]), (36, True))
        self.assertEqual(data["missing_seasons"], self.since_2017())

    @staticmethod
    def since_2017():
        """Seasons after the synthetic 2016/17 up to (excluding) the current one."""
        from datetime import date
        from xgelo.sources import season_of
        return list(range(2017, season_of(date.today().isoformat())))

    def test_missing_seasons(self):
        from datetime import datetime, timezone
        from xgelo import db
        from xgelo.web import queries
        conn = db.connect(SRV.RequestHandlerClass.db_path, readonly=True)
        try:
            at = lambda y, m: datetime(y, m, 1, tzinfo=timezone.utc)   # noqa: E731
            self.assertEqual(queries.freshness(conn, at(2017, 3))["missing"], [])   # 2016/17 running
            self.assertEqual(queries.freshness(conn, at(2017, 8))["missing"], [])   # 2017/18 just begun
            self.assertEqual(queries.freshness(conn, at(2019, 3))["missing"], [2017])
        finally:
            conn.close()
        text = get("/")[2].decode()
        self.assertIn("Daten unvollständig", text)
        self.assertIn("Die Saisons " + queries.season_list(self.since_2017()) + " fehlen", text)

    def test_season_list(self):
        from xgelo.web.queries import season_list
        self.assertEqual(season_list([2015]), "2015/16")
        self.assertEqual(season_list([2016, 2015]), "2015/16 und 2016/17")
        self.assertEqual(season_list([2014, 2016, 2017, 2018, 2021]), "2014/15, 2016/17 bis 2018/19 und 2021/22")


class EmptyDatabaseTest(unittest.TestCase):
    def test_missing_database_shows_hint(self):
        tmp = tempfile.TemporaryDirectory()
        srv = server.make_server("127.0.0.1", 0, os.path.join(tmp.name, "none", "x.sqlite"), quiet=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
            with urllib.request.urlopen(url, timeout=10) as r:
                self.assertIn("python3 -m xgelo update", r.read().decode())
        finally:
            srv.shutdown()
            srv.server_close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
