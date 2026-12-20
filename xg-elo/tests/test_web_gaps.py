"""A club chart over a stretch of played games without xG: the line is dashed there."""

import os
import tempfile
import unittest

from xgelo import engine
from xgelo.web import render
from tests import synthetic


class GapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.conn = synthetic.build_db(os.path.join(cls._tmp.name, "gap.sqlite"), last_season=2015, unplayed_last=None)
        # one Köln game in the middle of 2015/16 lost its xG (played, real goals known)
        cls.game = cls.conn.execute(
            "SELECT id FROM matches WHERE season = 2015 AND (home = 'fc-koeln' OR away = 'fc-koeln') "
            "ORDER BY kickoff LIMIT 1 OFFSET 15").fetchone()[0]
        cls.conn.execute("UPDATE matches SET is_result = 0, xg_home = NULL, xg_away = NULL WHERE id = ?", (cls.game,))
        cls.conn.commit()
        engine.compute(cls.conn, log=lambda *a: None)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls._tmp.cleanup()

    def test_team_chart_is_dashed_over_the_gap(self):
        html = render.team_page(self.conn, {}, "fc-koeln", "alle", None)
        self.assertIn('class="line s0 gap"', html)
        self.assertIn(render.GAP_NOTE, html)
        uninvolved = self.conn.execute(
            "SELECT team FROM team_seasons WHERE season = 2015 AND team NOT IN (?, ?) LIMIT 1",
            tuple(self.opponents())).fetchone()[0]
        self.assertNotIn(render.GAP_NOTE, render.team_page(self.conn, {}, uninvolved, "alle", None))

    def test_series_has_one_bridge(self):
        series, _ = render.team_series(self.conn, "fc-koeln", "1. FC Köln", "s0")
        self.assertEqual(len(series["gaps"]), 1)
        (x0, _), (x1, _) = series["gaps"][0]
        self.assertLess(x0, x1)

    def opponents(self):
        row = self.conn.execute("SELECT home, away FROM matches WHERE id = ?", (self.game,)).fetchone()
        return {row[0], row[1]}
