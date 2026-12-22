"""Bookmaker odds: storage, readings, the market's score distribution, the model comparison."""

import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from xgelo import config, db, kicktipp, model
from xgelo.sources import MatchRow, odds, store_matches
from xgelo.web import render
from tests import synthetic


class FakeClient:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, headers=None, retries=0):
        self.asked.append(url)
        return self.pages[url]


SEASON_CSV = (
    "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,PSH,PSD,PSA,P>2.5,P<2.5,PSCH,PSCD,PSCA,PC>2.5,PC<2.5,AvgH,AvgD,AvgA\n"
    "D1,06/03/2026,Bayern Munich,M'gladbach,4,1,1.25,6.5,11,1.4,3.0,1.22,7.0,12,1.38,3.1,1.24,6.4,10.5\n"
    "D1,07/03/2026,Ein Frankfurt,FC Koln,1,1,2.0,3.6,3.8,1.8,2.0,,,,,,2.1,3.5,3.6\n"
    "D1,07/03/2026,Unknown FC,Bayern Munich,0,3,9,6,1.3,1.5,2.6,9,6,1.3,1.5,2.6,9,6,1.3\n").encode()
FIXTURES_CSV = ("﻿Div,Date,Time,HomeTeam,AwayTeam,AvgH,AvgD,AvgA,Avg>2.5,Avg<2.5\n"
                "D1,09/01/2027,14:30,Stuttgart,Augsburg,1.7,4.0,4.8,1.6,2.3\n"
                "E0,09/01/2027,15:00,Arsenal,Chelsea,2.0,3.5,3.8,1.8,2.0\n").encode()


class OddsTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)
        games = [("us:1", 2025, "2026-03-06 19:30:00", "FC Bayern München", "Borussia Mönchengladbach"),
                 ("us:2", 2025, "2026-03-07 14:30:00", "Eintracht Frankfurt", "1. FC Köln"),
                 ("oldb:9", 2026, "2027-01-09 14:30:00", "VfB Stuttgart", "FC Augsburg")]
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id=i, season=s, kickoff=k, home_name=h, away_name=a, is_result=False,
                                               xg_home=None, xg_away=None, goals_home=None, goals_away=None,
                                               source="test") for i, s, k, h, a in games])

    def tearDown(self):
        self.conn.close()

    def test_probabilities_without_margin(self):
        p = odds.probabilities((2.0, 3.6, 3.8), (1.8, 2.0))
        self.assertAlmostEqual(p["p_home"] + p["p_draw"] + p["p_away"], 1.0)
        self.assertAlmostEqual(p["margin"], 1 / 2 + 1 / 3.6 + 1 / 3.8 - 1)
        self.assertAlmostEqual(p["p_over"], (1 / 1.8) / (1 / 1.8 + 1 / 2.0))
        self.assertIsNone(odds.probabilities((2.0, None, 3.8)))

    def test_season_file(self):
        client = FakeClient({f"{odds.FD_BASE}/mmz4281/2526/D1.csv": SEASON_CSV})
        n = odds.import_history(self.conn, 2025, client, log=lambda *a: None)
        self.assertEqual(n, 3)          # Bayern: early and closing; Frankfurt: early only (no closing odds)
        kinds = self.conn.execute("SELECT match_id, kind, source FROM odds ORDER BY match_id, kind").fetchall()
        self.assertEqual([tuple(r) for r in kinds], [("us:1", "schluss", "football-data"), ("us:1", "vorab", "football-data"),
                                                     ("us:2", "vorab", "football-data")])
        p = self.conn.execute("SELECT p_home FROM odds WHERE match_id = 'us:1' AND kind = 'schluss'").fetchone()[0]
        inv = [1 / 1.22, 1 / 7.0, 1 / 12]
        self.assertAlmostEqual(p, inv[0] / sum(inv))     # Pinnacle's closing odds first

    def test_readings_of_coming_games(self):
        client = FakeClient({f"{odds.FD_BASE}/fixtures.csv": FIXTURES_CSV})
        for day in ("2027-01-05 06:20:00", "2027-01-06 06:20:00", "2027-01-08 06:20:00"):
            now = datetime.strptime(day, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            self.assertEqual(odds.snapshot_fixtures(self.conn, 2026, client, log=lambda *a: None, now=now), 1)
        self.assertEqual(odds.reading(self.conn, "oldb:9")["taken_at"], "2027-01-08 06:20:00")           # latest
        self.assertEqual(odds.reading(self.conn, "oldb:9", 72)["taken_at"], "2027-01-06 06:20:00")       # ~3 days
        late = datetime(2027, 1, 9, 15, 0, tzinfo=timezone.utc)                                         # kicked off
        self.assertEqual(odds.snapshot_fixtures(self.conn, 2026, client, log=lambda *a: None, now=late), 0)

    def test_odds_api(self):
        import json
        event = {"home_team": "VfB Stuttgart", "away_team": "FC Augsburg", "bookmakers": [
            {"markets": [{"key": "h2h", "outcomes": [{"name": "VfB Stuttgart", "price": 1.7}, {"name": "Draw", "price": 4.0},
                                                    {"name": "FC Augsburg", "price": 4.8}]},
                         {"key": "totals", "outcomes": [{"name": "Over", "price": 1.6, "point": 2.5},
                                                       {"name": "Under", "price": 2.3, "point": 2.5}]}]},
            {"markets": [{"key": "h2h", "outcomes": [{"name": "VfB Stuttgart", "price": 1.8}, {"name": "Draw", "price": 3.8},
                                                    {"name": "FC Augsburg", "price": 4.6}]}]}]}
        url = f"{odds.ODDS_API}?apiKey=k&regions=eu&markets=h2h,totals&oddsFormat=decimal"
        client = FakeClient({url: json.dumps([event]).encode()})
        now = datetime(2027, 1, 6, 6, 20, tzinfo=timezone.utc)
        self.assertEqual(odds.snapshot_odds_api(self.conn, 2026, "k", client, log=lambda *a: None, now=now), 1)
        r = odds.reading(self.conn, "oldb:9")
        self.assertEqual((r["source"], r["bookmakers"]), ("the-odds-api", 2))
        inv = [1 / 1.75, 1 / 3.9, 1 / 4.7]                  # the bookmakers' average
        self.assertAlmostEqual(r["p_home"], inv[0] / sum(inv))

    def test_key_stays_out_of_the_log(self):
        from xgelo.sources.http import FetchError

        class Failing:
            def get(self, url, headers=None, retries=0):
                raise FetchError(url, OSError("down"))
        lines = []
        with mock.patch.object(config, "ODDS_API_KEY", "secret123"), mock.patch.object(config, "USE_ODDS", True), \
                mock.patch.object(odds, "PAUSE", 0):
            odds.update(self.conn, 2026, log=lines.append, client=Failing())
        self.assertIn("The Odds API", lines[-1])
        self.assertIn("apiKey=***", lines[-1])
        self.assertNotIn("secret123", "".join(lines))

    def test_one_reading_before_every_kickoff(self):
        import json
        event = {"home_team": "VfB Stuttgart", "away_team": "FC Augsburg", "bookmakers": [{"markets": [
            {"key": "h2h", "outcomes": [{"name": "VfB Stuttgart", "price": 1.7}, {"name": "Draw", "price": 4.0},
                                        {"name": "FC Augsburg", "price": 4.8}]}]}]}
        client = FakeClient({f"{odds.ODDS_API}?apiKey=k&regions=eu&markets=h2h,totals&oddsFormat=decimal": json.dumps([event]).encode()})
        client.headers = {"x-requests-remaining": "480"}

        def call(hour, minute):
            return odds.before_kickoff(self.conn, 2026, lambda *a: None, client, datetime(2027, 1, 9, hour, minute, tzinfo=timezone.utc))
        with mock.patch.object(config, "ODDS_API_KEY", "k"), mock.patch.object(config, "USE_ODDS", True):
            self.assertFalse(call(13, 25))                  # kickoff 14:30, still 65 minutes
            self.assertTrue(call(13, 30))
            self.assertFalse(call(13, 35))                  # once is enough
            self.assertFalse(call(14, 35))                  # kicked off
            self.assertEqual(len(client.asked), 1)
            self.assertEqual(odds.reading(self.conn, "oldb:9", 0)["taken_at"], "2027-01-09 13:30:00")
            with db.transaction(self.conn):
                db.set_meta(self.conn, "odds_read_for", "")
                db.set_meta(self.conn, "odds_credits", {"left": 49, "at": "2027-01-09 06:20:00"})
            self.assertFalse(call(13, 40))                  # credits nearly used up
            with db.transaction(self.conn):
                db.set_meta(self.conn, "odds_credits", {"left": 3, "at": "2026-12-31 22:40:00"})
            self.assertTrue(call(13, 45))                   # a new month, new credits
            odds.snapshot_odds_api(self.conn, 2026, "k", client, lambda *a: None, datetime(2027, 1, 9, 15, 0, tzinfo=timezone.utc))
            self.assertEqual(odds.reading(self.conn, "oldb:9")["taken_at"], "2027-01-09 13:45:00")   # no live odds

    def test_switched_off(self):
        with mock.patch.object(config, "USE_ODDS", False):
            odds.update(self.conn, 2026, log=lambda *a: None, client=FakeClient({}))     # asks nothing


class MarketTest(unittest.TestCase):
    def test_distribution_matches_the_market(self):
        P = kicktipp.market_distribution(0.55, 0.25, 0.20, 0.52)
        self.assertAlmostEqual(sum(P), 1.0, places=9)
        ph, pd, pa = kicktipp._outcomes(P)
        self.assertAlmostEqual(ph, 0.55, places=9)
        self.assertAlmostEqual(pd, 0.25, places=9)
        over = sum(p for (h, a), p in zip(model.CELLS, P) if h + a >= 3)
        self.assertAlmostEqual(over, 0.52, delta=0.03)          # via the Poisson total, close
        tip = kicktipp.advise(P)["tip"]
        self.assertGreater(tip[0], tip[1])                       # the favourite at home wins


class ComparisonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.conn = synthetic.build_db(os.path.join(cls._tmp.name, "o.sqlite"), last_season=2016, unplayed_last=30)
        # odds for every played game of 2015 and 2016: the real result made a bit more likely
        rows = cls.conn.execute("SELECT id, kickoff, goals_home, goals_away FROM matches WHERE is_result = 1 "
                                "AND season >= 2015").fetchall()
        with db.transaction(cls.conn):
            for mid, kickoff, gh, ga in rows:
                ph, pd, pa = (0.5, 0.25, 0.25) if gh > ga else (0.25, 0.5, 0.25) if gh == ga else (0.25, 0.25, 0.5)
                for kind in ("vorab", "schluss"):
                    cls.conn.execute("INSERT INTO odds VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                     (mid, kind, "test", kickoff, ph, pd, pa, 0.5, 0.05, 1, "{}"))

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls._tmp.cleanup()

    def test_models_side_by_side(self):
        from xgelo import engine
        with mock.patch.object(kicktipp, "BACKTEST_FROM", 2015):
            engine.compute(self.conn, log=lambda *a: None)
        m = db.get_meta(self.conn, "kicktipp")["models"]
        self.assertNotIn("error", m)
        self.assertEqual(m["seasons"], [2015, 2016])
        self.assertEqual(set(m["models"]), {"xg", "clubelo", "market_early", "market_close", "blend"})
        # odds that lean to the real result beat the ratings
        self.assertLess(m["models"]["market_close"]["rps"], m["models"]["xg"]["rps"])
        html = render.kicktipp_page(self.conn, {})
        self.assertIn("Modelle im Vergleich", html)
        self.assertIn("Woher die Quoten kommen", html)


if __name__ == "__main__":
    unittest.main()
