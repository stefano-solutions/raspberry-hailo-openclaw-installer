"""Official matchdays from OpenLigaDB."""

import json
import unittest

from xgelo import db
from xgelo.sources import MatchRow, openligadb, store_matches
from xgelo.web import queries


class MatchdayTest(unittest.TestCase):
    GAMES = [("2020-01-10 19:30:00", "FC Schalke 04", "1. FC Köln", 17), ("2020-01-17 19:30:00", "FC Schalke 04", "SC Freiburg", 18),
             ("2020-03-11 17:30:00", "1. FC Köln", "SC Freiburg", 16)]      # re-scheduled

    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id=f"t:{i}", season=2019, kickoff=k, home_name=h, away_name=a, is_result=False,
                                               xg_home=None, xg_away=None, goals_home=None, goals_away=None, source="t")
                                      for i, (k, h, a, _) in enumerate(self.GAMES)])

    def tearDown(self):
        self.conn.close()

    def numbers(self):
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM matches ORDER BY kickoff")]
        return [r["matchday"] for r in queries.with_matchdays(self.conn, rows)]

    def test_official_numbers_replace_the_estimate(self):
        self.assertEqual(self.numbers(), [1, 2, 3])
        asked = []

        class Client:
            def get(self, url, **kw):
                asked.append(url)
                return json.dumps([{"team1": {"teamName": h}, "team2": {"teamName": a}, "group": {"groupOrderID": n}}
                                   for _, h, a, n in MatchdayTest.GAMES] + [{"team1": None}]).encode()
        self.assertEqual(openligadb.fill_matchdays(self.conn, lambda *a: None, Client(), pause=0), 3)
        self.assertEqual(self.numbers(), [17, 18, 16])
        self.assertEqual(openligadb.fill_matchdays(self.conn, lambda *a: None, Client(), pause=0), 0)
        self.assertEqual(len(asked), 1)                                     # known: nothing asked again

    def test_unreachable_keeps_an_estimate_up_to_34(self):
        class Down:
            def get(self, url, **kw):
                raise OSError("down")
        self.assertEqual(openligadb.fill_matchdays(self.conn, lambda *a: None, Down(), pause=0), 0)
        rows = [{"season": 2019, "home": "a", "away": "b"} for _ in range(40)]
        self.assertEqual(max(r["matchday"] for r in queries.with_matchdays(self.conn, rows)), 34)


if __name__ == "__main__":
    unittest.main()
