"""Kicktipp advice: the points rule, the favourite's tip, the backtest and the page."""

import os
import tempfile
import unittest
from unittest import mock

from xgelo import db, kicktipp, model
from xgelo.web import render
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
        self.assertEqual(self.data["basis"], "xg")
        for a in self.data["advice"].values():
            self.assertEqual(a["favourite"], [2, 1] if a["p_home"] >= a["p_away"] else [1, 2])
            self.assertAlmostEqual(a["p_home"] + a["p_draw"] + a["p_away"], 1.0, places=6)
            self.assertGreaterEqual(a["ev"], a["favourite_ev"] - 1e-12)          # the most expected points
            self.assertTrue(all(a["ev"] >= ev - 1e-12 for _h, _g, ev in a["alternatives"]))
            if a["tip"][0] == a["tip"][1]:                                        # a draw: best win tip shown
                self.assertNotEqual(a["win_tip"][0], a["win_tip"][1])
                self.assertLessEqual(a["win_tip"][2], a["ev"] + 1e-12)
            else:
                self.assertIsNone(a["win_tip"])

    def test_probabilities_are_the_sites_xg_results(self):
        # the same distribution as the 1X2 and the 5x5 grid stored for the game
        for mid, a in list(self.data["advice"].items())[:10]:
            row = self.conn.execute("SELECT p_home, p_draw, p_away FROM match_calc WHERE match_id = ?", (mid,)).fetchone()
            for got, want in zip((a["p_home"], a["p_draw"], a["p_away"]), row):
                self.assertAlmostEqual(got, want, places=9)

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
        self.assertEqual(seen, [per_season[2014], per_season[2014] + per_season[2015]])   # only earlier games
        self.assertEqual([s["season"] for s in bt["seasons"]], [2015, 2016])
        self.assertEqual(bt["games"], sum(s["games"] for s in bt["seasons"]))
        self.assertEqual(set(bt["overall"]), {"favourite", "expected", "without_draws", "likely", "home"})
        self.assertNotIn("expected", bt["vs_recommended"])

    def test_page(self):
        html = render.kicktipp_page(self.conn, {})
        self.assertIn("<h1>Kicktipp</h1>", html)
        self.assertIn('<b class="tip">', html)
        self.assertIn('href="/kicktipp"', html)


if __name__ == "__main__":
    unittest.main()
