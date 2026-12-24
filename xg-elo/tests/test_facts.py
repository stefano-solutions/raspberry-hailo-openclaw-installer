"""The /fakten page: records of the rated seasons."""

import os
import tempfile
import unittest
from unittest import mock

from xgelo import config
from xgelo.web import facts, render
from tests import synthetic


def game(i, kickoff, home, away, xr, goals=None, p=(0.5, 0.25, 0.25), delta=1.0, xg=None):
    return {"id": f"g{i}", "kickoff": kickoff, "home": home, "away": away, "home_name": home.upper(),
            "away_name": away.upper(), "xr_home": xr[0], "xr_away": xr[1],
            "xg_home": (xg or xr)[0], "xg_away": (xg or xr)[1],
            "goals_home": goals[0] if goals else None, "goals_away": goals[1] if goals else None,
            "p_home": p[0], "p_draw": p[1], "p_away": p[2], "delta": delta}


class LogicTest(unittest.TestCase):
    def test_streaks(self):
        rows = [game(1, "2020-01-01", "a", "b", (2, 1)), game(2, "2020-01-08", "b", "a", (1, 1)),
                game(3, "2020-01-15", "a", "c", (3, 0)), game(4, "2020-01-22", "c", "a", (2, 1)),
                game(5, "2020-01-29", "a", "b", (1, 0))]
        st = facts.streaks(rows)
        a_unbeaten = next(r for r in st["unbeaten"] if r["key"] == "a")
        self.assertEqual((a_unbeaten["length"], a_unbeaten["from"], a_unbeaten["to"]), (3, "2020-01-01", "2020-01-15"))
        a_wins = next(r for r in st["wins"] if r["key"] == "a")
        self.assertEqual(a_wins["length"], 1)

    def test_upsets_and_luck(self):
        rows = [game(1, "2020-01-01", "a", "b", (0, 1), p=(0.8, 0.15, 0.05)),        # b won with 5 %
                game(2, "2020-01-08", "c", "d", (2, 0), p=(0.3, 0.3, 0.4), goals=(0, 1), xg=(2.4, 0.3)),
                game(3, "2020-01-15", "e", "f", (1, 1), goals=(3, 0))]                # xG draw: no luck case
        self.assertEqual(facts.upsets(rows)[0]["id"], "g1")
        self.assertAlmostEqual(facts.upsets(rows)[0]["p_win"], 0.05)
        self.assertEqual([m["id"] for m in facts.luck(rows)], ["g2"])

    def test_top_xg_names_the_team(self):
        rows = [game(1, "2020-01-01", "a", "b", (1, 4), xg=(0.8, 4.2))]
        top = facts.top_xg(rows)[0]
        self.assertEqual((top["team"], top["xg"]), ("b", 4.2))


class PageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.conn = synthetic.build_db(os.path.join(cls._tmp.name, "f.sqlite"), last_season=2016, unplayed_last=30)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls._tmp.cleanup()

    def test_only_rated_seasons(self):
        with mock.patch.object(config, "DISPLAY_FROM_SEASON", 2015):
            seasons, sel = facts.period(self.conn, None)
            self.assertEqual((seasons, sel), ([2015, 2016], None))
            self.assertEqual(facts.period(self.conn, "2014"), ([2015, 2016], None))   # burn-in: not offered
            self.assertEqual(facts.period(self.conn, "2016"), ([2016], 2016))
            for season in (None, "2016"):
                html = render.facts_page(self.conn, {}, season)
                self.assertIn("<h1>Fakten</h1>", html)
                for part in ("Höchststände", "Tiefststände", "Größte Überraschungen", "Serien", 'id="facts-chart"'):
                    self.assertIn(part, html)
            self.assertIn("xG-Meister und echter Meister", render.facts_page(self.conn, {}, None))
            self.assertNotIn("xG-Meister und echter Meister", render.facts_page(self.conn, {}, "2016"))

    def test_highs_and_lows_name_the_game(self):
        for lowest in (False, True):
            rows = facts.peaks(self.conn, [2015, 2016], limit=30, lowest=lowest)
            self.assertEqual([r["elo"] for r in rows], sorted((r["elo"] for r in rows), reverse=not lowest))
            for r in rows:
                m = r["match"]
                self.assertEqual(r["date"], m["kickoff"][:10])
                self.assertAlmostEqual(r["elo"], m["elo_home_post"] if m["home"] == r["key"] else m["elo_away_post"])

    def test_no_rated_season(self):
        html = render.facts_page(self.conn, {}, None)       # tests pin the display start to 2019
        self.assertIn("Noch keine Daten", html)


if __name__ == "__main__":
    unittest.main()
