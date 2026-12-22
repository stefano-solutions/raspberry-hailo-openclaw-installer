"""Kicktipp advice: the points rule, the favourite's tip, the backtest and the page."""

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from xgelo import db, kicktipp, model
from xgelo.web import queries, render
from tests import synthetic

# a user's table of the standard rule (rows: tip, columns: result) for the 15 results up to four goals
FIFTEEN = ["0-0", "0-1", "1-0", "0-2", "1-1", "2-0", "0-3", "1-2", "2-1", "3-0", "0-4", "1-3", "2-2", "3-1", "4-0"]
TABLE = {
    "0-0": [4, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0], "0-1": [0, 4, 0, 2, 0, 0, 2, 3, 0, 0, 2, 2, 0, 0, 0],
    "1-0": [0, 0, 4, 0, 0, 2, 0, 0, 3, 2, 0, 0, 0, 2, 2], "0-2": [0, 2, 0, 4, 0, 0, 2, 2, 0, 0, 2, 3, 0, 0, 0],
    "1-1": [2, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0], "2-0": [0, 0, 2, 0, 0, 4, 0, 0, 2, 2, 0, 0, 0, 3, 2],
    "0-3": [0, 2, 0, 2, 0, 0, 4, 2, 0, 0, 2, 2, 0, 0, 0], "1-2": [0, 3, 0, 2, 0, 0, 2, 4, 0, 0, 2, 2, 0, 0, 0],
    "2-1": [0, 0, 3, 0, 0, 2, 0, 0, 4, 2, 0, 0, 0, 2, 2], "3-0": [0, 0, 2, 0, 0, 2, 0, 0, 2, 4, 0, 0, 0, 2, 2],
    "0-4": [0, 2, 0, 2, 0, 0, 2, 2, 0, 0, 4, 2, 0, 0, 0], "1-3": [0, 2, 0, 3, 0, 0, 2, 2, 0, 0, 2, 4, 0, 0, 0],
    "2-2": [2, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 4, 0, 0], "3-1": [0, 0, 2, 0, 0, 3, 0, 0, 2, 2, 0, 0, 0, 4, 2],
    "4-0": [0, 0, 2, 0, 0, 2, 0, 0, 2, 2, 0, 0, 0, 2, 4],
}


def score(text):
    h, a = text.split("-")
    return int(h), int(a)


class RuleTest(unittest.TestCase):
    def test_points_match_the_kicktipp_table(self):
        for res, column in TABLE.items():
            for tip, want in zip(FIFTEEN, column):
                self.assertEqual(kicktipp.points(score(tip), score(res), (4, 3, 2)), want, f"{tip} bei {res}")

    def test_other_rules(self):
        self.assertEqual(kicktipp.points((2, 1), (3, 2), (5, 3, 1)), 3)
        self.assertEqual(kicktipp.points((2, 1), (1, 1), (5, 3, 1)), 0)

    def test_favourite_tip(self):
        self.assertEqual(kicktipp.favourite_tip(0.55, 0.20), (2, 1))
        self.assertEqual(kicktipp.favourite_tip(0.30, 0.45), (1, 2))

    def test_expected_points_of_a_sure_result(self):
        P = [1.0 if c == (2, 1) else 0.0 for c in model.CELLS]
        ev = kicktipp.expected_points(P)
        self.assertEqual((ev[(2, 1)], ev[(1, 0)], ev[(3, 1)], ev[(1, 1)]), (4, 3, 2, 0))


class AdviceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.conn = synthetic.build_db(os.path.join(cls._tmp.name, "kt.sqlite"), last_season=2016, unplayed_last=30)
        cls.data = db.get_meta(cls.conn, "kicktipp")

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls._tmp.cleanup()

    def test_every_open_game_has_advice(self):
        open_games = self.conn.execute("SELECT COUNT(*) FROM matches WHERE is_result = 0 AND goals_home IS NULL").fetchone()[0]
        self.assertEqual(len(self.data["advice"]), open_games)
        self.assertEqual(self.data["basis"], "goals")
        for a in self.data["advice"].values():
            self.assertEqual(a["favourite"], [2, 1] if a["p_home"] >= a["p_away"] else [1, 2])
            self.assertAlmostEqual(a["p_home"] + a["p_draw"] + a["p_away"], 1.0, places=6)
            self.assertNotEqual(a["tip"][0], a["tip"][1])                         # never a draw
            self.assertEqual(a["p_tendency"], a["p_home"] if a["tip"][0] > a["tip"][1] else a["p_away"])

    def test_tip_from_xg_numbers_from_real_scores(self):
        level = [1.0 if c == (1, 1) else 0.0 for c in model.CELLS]
        away = [0.6 if c == (0, 1) else 0.4 if c == (2, 0) else 0.0 for c in model.CELLS]
        P = [0.6 * x + 0.4 * y for x, y in zip(level, away)]                      # a draw scores the most in P ...
        self.assertEqual(max(kicktipp.expected_points(P), key=kicktipp.expected_points(P).get), (1, 1))
        real = [0.5 if c == (0, 1) else 0.5 if c == (3, 3) else 0.0 for c in model.CELLS]
        a = kicktipp.advise(P, real)
        self.assertEqual(a["tip"], [0, 1])                                        # ... the best win is tipped
        self.assertAlmostEqual(a["ev"], 0.5 * 4)
        self.assertAlmostEqual(a["p_draw"], 0.5)

    def test_shown_probabilities_follow_the_real_scores(self):
        rows = self.conn.execute(
            "SELECT c.dr, m.goals_home, m.goals_away FROM matches m JOIN match_calc c ON c.match_id = m.id "
            "WHERE m.is_result = 1 AND m.goals_home IS NOT NULL ORDER BY m.kickoff, m.id").fetchall()
        hist = model.Histogram.build([tuple(r) for r in rows])
        for mid, a in list(self.data["advice"].items())[:10]:
            dr, th, ta = self.conn.execute(
                "SELECT dr, tilt_home, tilt_away FROM match_calc WHERE match_id = ?", (mid,)).fetchone()
            want = kicktipp._outcomes(kicktipp.distribution(hist, dr, th, ta))
            for got, w in zip((a["p_home"], a["p_draw"], a["p_away"]), want):
                self.assertAlmostEqual(got, w, places=9)

    def test_backtest_only_looks_back(self):
        self.assertIsNone(self.data["backtest"])          # synthetic seasons end before 2019/20
        rows = [tuple(r) for r in self.conn.execute(
            "SELECT m.season, c.dr, c.tilt_home, c.tilt_away, c.xr_home, c.xr_away, m.goals_home, m.goals_away "
            "FROM matches m JOIN match_calc c ON c.match_id = m.id WHERE m.is_result = 1 ORDER BY m.kickoff")]
        seen = []
        real_build = model.Histogram.build
        with mock.patch.object(kicktipp, "BACKTEST_FROM", 2015), \
                mock.patch.object(model.Histogram, "build",
                                  side_effect=lambda samples: seen.append(len(samples)) or real_build(samples)):
            bt = kicktipp.backtest(rows)
        per_season = {s: sum(1 for r in rows if r[0] == s) for s in (2014, 2015)}
        first, second = per_season[2014], per_season[2014] + per_season[2015]
        self.assertEqual(seen, [first, first, second, second])      # xG and real scores, only earlier games
        self.assertEqual([s["season"] for s in bt["seasons"]], [2015, 2016])
        self.assertEqual(bt["games"], sum(s["games"] for s in bt["seasons"]))
        self.assertEqual(set(bt["overall"]), {"favourite", "expected", "without_draws", "real", "likely", "home"})
        self.assertNotIn(bt["recommended"], bt["vs_recommended"])

    def test_page(self):
        html = render.kicktipp_page(self.conn, {})
        self.assertIn("<h1>Kicktipp</h1>", html)
        self.assertIn('<b class="tip">', html)
        self.assertIn('href="/kicktipp"', html)

    def test_tip_to_enter(self):
        a = {"tip": [2, 1], "market": {"tip": [1, 2], "taken_at": "2027-01-09 13:30:00"}}
        self.assertEqual(kicktipp.final_tip(a, "2027-01-09 14:30:00"), ([1, 2], "market"))
        self.assertEqual(kicktipp.final_tip(a, "2027-01-10 14:30:00"), ([2, 1], "xg"))       # odds from the day before
        self.assertEqual(kicktipp.final_tip({"tip": [2, 1]}, "2027-01-09 14:30:00"), ([2, 1], "xg"))

    def test_tips_to_copy(self):
        g = lambda i, k, h, a: {"id": i, "kickoff": k, "home": h, "away": a}
        games = [g(1, "2026-12-18 19:30:00", "bayern-muenchen", "werder-bremen"),
                 g(2, "2026-12-19 14:30:00", "bayer-leverkusen", "eintracht-frankfurt"),
                 g(3, "2026-12-19 17:30:00", "sv-elversberg", "hamburger-sv"),
                 g(4, "2026-12-19 23:30:00", "union-berlin", "tsg-hoffenheim")]           # already the 20th in Germany
        advice = {1: {"tip": [3, 1]}, 2: {"tip": [2, 1]}, 3: {"tip": [1, 2]}, 4: {"tip": [1, 2]}}
        self.assertEqual(render.tips_text(games, advice), "2026-12-18\nBayern – Werder Bremen → 3:1\n2026-12-19\n"
                         "Leverkusen – Frankfurt → 2:1\nElversberg – Hamburger SV → 1:2\n2026-12-20\nUnion Berlin – Hoffenheim → 1:2")
        self.assertIn('data-copy="tips-text"', render.kicktipp_page(self.conn, {}))

    def test_record_of_tips(self):
        from datetime import datetime, timezone
        conn = db.connect(":memory:")
        db.init(conn)
        conn.execute("INSERT INTO teams(key, name, short) VALUES('fc-koeln','1. FC Köln','KOE'), ('mainz-05','Mainz','M05')")
        conn.execute("INSERT INTO matches VALUES('a',2026,'2027-01-09 14:30:00','fc-koeln','mainz-05',0,NULL,NULL,NULL,NULL,'t','')")
        at = lambda hour: datetime(2027, 1, 9, hour, 0, tzinfo=timezone.utc)
        db.set_meta(conn, "kicktipp", {"advice": {"a": {"tip": [2, 1]}}})
        conn.commit()
        self.assertEqual(kicktipp.record_tips(conn, at(8)), 1)
        self.assertIsNone(kicktipp.record(conn, 2026))
        self.assertIn("<h2>Bilanz</h2>", render._record_section(conn, 2026))
        fresh = {"tip": [2, 1], "market": {"tip": [1, 2], "taken_at": "2027-01-09 13:30:00"}}
        db.set_meta(conn, "kicktipp", {"advice": {"a": fresh}})
        conn.commit()
        self.assertEqual(kicktipp.record_tips(conn, at(14)), 1)
        db.set_meta(conn, "kicktipp", {"advice": {"a": {"tip": [4, 0]}}})
        conn.commit()
        self.assertEqual(kicktipp.record_tips(conn, at(15)), 0)             # kicked off: stays
        conn.execute("UPDATE matches SET id = 'us:1', goals_home = 1, goals_away = 2")
        conn.commit()
        r = kicktipp.record(conn, 2026)
        self.assertEqual((r["games"], r["final"], r["xg"], r["market"], r["fresh"]), (1, 4, 0, 4, 1))
        self.assertIn("Köln – Mainz", render._record_section(conn, 2026))
        conn.close()

    def test_calendar(self):
        game = {"id": "a", "kickoff": "2027-01-09 14:30:00", "home": "fc-koeln", "away": "mainz-05", "timed": True}
        with mock.patch.object(queries, "fixtures", return_value=[game, {**game, "id": "b", "timed": False}]), \
                mock.patch.object(db, "get_meta", return_value={"advice": {"a": {}, "b": {}}}):
            ics = render.calendar(None, "https://pi.example.ts.net")
        self.assertEqual(ics.count("BEGIN:VEVENT"), 1)
        self.assertIn("DTSTART:20270109T134000Z\r\nDTEND:20270109T143000Z", ics)
        self.assertIn("Anpfiff 15:30 Uhr", ics.replace("\r\n ", ""))
        self.assertTrue(all(len(line.encode()) <= 75 for line in ics.split("\r\n")))

    def test_market_tip_marks(self):
        self.assertEqual(render._market_class([2, 1], (2, 1)), "")
        self.assertEqual(render._market_class([2, 1], (1, 0)), "diff")
        self.assertEqual(render._market_class([2, 1], (1, 2)), "other")
        m = {"tip": [1, 0], "ev": 1.2, "p_over": None, "taken_at": "2026-12-22 08:00:00", "source": "x"}
        self.assertIn("vorläufig", render._market_cell(m, [2, 1]))
        self.assertNotIn("vorläufig", render._market_cell({**m, "p_over": 0.5}, [2, 1]))

    def test_match_page_shows_the_tip(self):
        mid, a = next(iter(self.data["advice"].items()))
        html = render.match_page(self.conn, {}, mid)
        self.assertIn("<h2>Kicktipp</h2>", html)
        self.assertIn(f'<b class="tip">{a["tip"][0]}:{a["tip"][1]}</b>', html)

    def test_kickoff_time_only_where_fixed(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE matches(season, kickoff)")
        far = "2099-03-07 14:30:00"
        conn.executemany("INSERT INTO matches VALUES(2098, ?)", [(far,)] * 9 + [("2099-01-10 19:30:00",)])
        self.assertFalse(queries.kickoff_fixed(conn, {"season": 2098, "kickoff": far}))
        self.assertTrue(queries.kickoff_fixed(conn, {"season": 2098, "kickoff": "2099-01-10 19:30:00"}))
        conn.close()
        m = {"kickoff": "2026-12-22 19:30:00", "timed": True}
        self.assertEqual(render.when_de(m), "Di 22.12.2026 · 20:30")
        self.assertNotIn("20:30", render.when_de({**m, "timed": False}))

    def test_reading_time_in_german_time(self):
        self.assertEqual(render.local_time("2026-12-22 23:29:49"), "23.12.2026 00:29")
        self.assertEqual(render.local_time("2026-07-01 08:00:00"), "01.07.2026 10:00")


if __name__ == "__main__":
    unittest.main()
