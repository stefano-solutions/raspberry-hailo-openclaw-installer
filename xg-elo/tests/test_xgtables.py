"""Understat's own xG of finished seasons from xgtables.io (no network: rows given)."""

import unittest

from xgelo import db
from xgelo.sources import MatchRow, store_matches, xgtables


def row(uid, day, home, away, score, xh, xa):
    return {"understat_id": uid, "date": day, "home": home, "away": away, "score": score,
            "home_published_xg": str(xh), "away_published_xg": str(xa), "home_xg": str(xh), "away_xg": str(xa)}


class FillTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)
        games = [  # id, kickoff, home, away, xg, goals, source, played
            ("us:1", "2026-03-06 19:30:00", "FC Bayern München", "Borussia Mönchengladbach", None, (4, 1), "openligadb", False),
            ("us:2", "2026-03-07 14:30:00", "FC St. Pauli", "Eintracht Frankfurt", (1.1, 0.9), (0, 0), "xgscore.io", True),
            ("us:3", "2026-03-08 14:30:00", "SV Werder Bremen", "1. FSV Mainz 05", None, (0, 2), "openligadb", False),
            ("us:4", "2026-02-01 14:30:00", "VfB Stuttgart", "SC Freiburg", (1.5, 1.2), (2, 1), "understat-archiv", True),
        ]
        with db.transaction(self.conn):
            store_matches(self.conn, [MatchRow(id=i, season=2025, kickoff=k, home_name=h, away_name=a, is_result=p,
                                               xg_home=x[0] if x else None, xg_away=x[1] if x else None,
                                               goals_home=g[0], goals_away=g[1], source=s)
                                      for i, k, h, a, x, g, s, p in games])
        self.rows = [row("1", "2026-03-06", "Bayern Munich", "Borussia M.Gladbach", "4-1", 2.9, 0.8),
                     row("2", "2026-03-07", "St. Pauli", "Eintracht Frankfurt", "0-0", 0.7, 1.4),
                     row("3", "2026-03-08", "Werder Bremen", "Mainz 05", "1-2", 0.6, 2.1),     # other score: skipped
                     row("4", "2026-02-01", "VfB Stuttgart", "Freiburg", "2-1", 9.9, 9.9)]

    def tearDown(self):
        self.conn.close()

    def get(self, mid):
        return tuple(self.conn.execute("SELECT xg_home, xg_away, source, is_result FROM matches WHERE id = ?",
                                       (mid,)).fetchone())

    def test_gaps_filled_other_model_replaced(self):
        log = []
        n = xgtables.fill(self.conn, 2025, log=log.append, rows=self.rows)
        self.assertEqual(n, 2)
        self.assertEqual(self.get("us:1"), (2.9, 0.8, "understat-xgtables", 1))      # gap filled
        self.assertEqual(self.get("us:2"), (0.7, 1.4, "understat-xgtables", 1))      # xgscore.io -> Understat
        self.assertEqual(self.get("us:3")[3], 0)                                     # score differs: left alone
        self.assertEqual(self.get("us:4"), (1.5, 1.2, "understat-archiv", 1))        # Understat already: untouched
        self.assertEqual(log, ["xgtables.io 2025/26: 1 Spiele mit Understat-xG nachgetragen, "
                               "1 von xgscore.io auf Understat umgestellt, 1 ohne passenden Eintrag"])

    def test_nothing_to_do_means_no_request(self):
        with db.transaction(self.conn):
            self.conn.execute("UPDATE matches SET is_result = 1, xg_home = 1, xg_away = 1, source = 'understat'")
        self.assertEqual(xgtables.fill(self.conn, 2025, log=lambda *a: None, client=object()), 0)


if __name__ == "__main__":
    unittest.main()
