import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from xgelo import db, evaluate
from xgelo.sources import MatchRow, store_matches
from xgelo.web import queries, render

from . import synthetic


N = evaluate.N


def row(season, p, xr, buckets=None):
    flat = buckets or [1 / N ** 2] * N ** 2
    return {"season": season, "p_home": p[0], "p_draw": p[1], "p_away": p[2],
            "buckets": [flat[i * N:(i + 1) * N] for i in range(N)], "xr_home": xr[0], "xr_away": xr[1]}


class ScoringTest(unittest.TestCase):
    def test_rps(self):
        self.assertEqual(evaluate.rps((1, 0, 0), 0), 0.0)
        self.assertEqual(evaluate.rps((1, 0, 0), 2), 1.0)
        self.assertAlmostEqual(evaluate.rps((1 / 3, 1 / 3, 1 / 3), 0), 5 / 18)
        self.assertAlmostEqual(evaluate.rps((1 / 3, 1 / 3, 1 / 3), 1), 1 / 9)

    def test_start_season(self):
        self.assertEqual(evaluate.start_season([2014, 2015, 2016]), 2015)        # tests, CSV imports
        self.assertEqual(evaluate.start_season(range(2014, 2027)), 2019)        # the displayed seasons
        self.assertIsNone(evaluate.start_season([]))

    def test_report_survives_json(self):
        rows = [{"season": 2015, "p_home": 0.5, "p_draw": 0.3, "p_away": 0.2,
                 "buckets": [[0.1, 0.05, 0.02, 0.01, 0.01]] * 5, "xr_home": h, "xr_away": a}
                for h, a in ((1, 0), (1, 1), (0, 2), (3, 1))]
        rep = evaluate.report(rows, 2015)
        back = evaluate.from_json(json.loads(json.dumps(evaluate.to_json(rep))))
        self.assertEqual(back["total"], rep["total"])
        self.assertEqual(back["seasons"], rep["seasons"])
        self.assertEqual(back["calibration"], rep["calibration"])
        self.assertIsNone(evaluate.from_json(None))
        self.assertIsNone(evaluate.from_json({"total": {"n": 1}}))   # malformed: ignored

    def test_outcome_and_field(self):
        self.assertEqual(evaluate.tendency(2, 1), 0)
        self.assertEqual(evaluate.tendency(1, 1), 1)
        self.assertEqual(evaluate.tendency(0, 3), 2)
        self.assertEqual(evaluate.field(5, 0), 20)   # X:0 (X = 4 or more)
        self.assertEqual(evaluate.field(1, 2), 7)
        self.assertEqual(evaluate.field(3, 1), 16)   # 3 has its own row
        self.assertEqual(evaluate.field(4, 7), 24)   # X:X

    def test_base_rate_forecast_scores_like_the_yardstick(self):
        results = [(2, 0), (1, 1), (0, 1), (1, 0), (3, 3), (2, 1)]
        items = evaluate.scored([row(2020, (0, 0, 0), r) for r in results])
        base_t, base_f = evaluate.base_rates(items)
        same = evaluate.score(evaluate.scored([row(2020, base_t, r, base_f) for r in results]))
        self.assertAlmostEqual(same.rps, same.rps_base)
        self.assertAlmostEqual(same.field_p, same.field_p_base)
        self.assertAlmostEqual(same.rps_gain, 0.0)
        self.assertAlmostEqual(same.hit_base, 3 / 6)  # home wins are the most frequent tendency

    def test_sharper_correct_forecasts_beat_the_yardstick(self):
        rows = [row(2020, (0.7, 0.2, 0.1), (2, 0)), row(2020, (0.1, 0.2, 0.7), (0, 2)),
                row(2020, (0.25, 0.5, 0.25), (1, 1))]
        s = evaluate.score(evaluate.scored(rows))
        self.assertEqual(s.hit, 1.0)
        self.assertLess(s.rps, s.rps_base)
        self.assertGreater(s.rps_gain, 0)

    def test_calibration_pools_all_three_probabilities(self):
        rows = [row(2020, (0.55, 0.25, 0.2), (1, 0)), row(2020, (0.52, 0.28, 0.2), (0, 0))]
        cal = {round(b["lo"], 1): b for b in evaluate.calibration(evaluate.scored(rows))}
        self.assertEqual(sum(b["n"] for b in cal.values()), 6)
        self.assertEqual(cal[0.5]["n"], 2)
        self.assertAlmostEqual(cal[0.5]["freq"], 0.5)     # one of the two favourites won
        self.assertAlmostEqual(cal[0.2]["freq"], 1 / 4)   # draw happened once among four 20-30 % forecasts

    def test_report_uses_one_yardstick_for_all_seasons(self):
        rows = [row(2018, (0.5, 0.3, 0.2), (1, 0)), row(2019, (0.5, 0.3, 0.2), (0, 0)),
                row(2020, (0.5, 0.3, 0.2), (0, 2)), row(2020, (0.4, 0.3, 0.3), (2, 2))]
        rep = evaluate.report(rows, 2019)
        self.assertEqual(rep["total"].n, 3)
        self.assertEqual([s for s, _ in rep["seasons"]], [2019, 2020])
        base = evaluate.base_rates(evaluate.scored(rows[1:]))
        self.assertAlmostEqual(rep["seasons"][0][1].rps_base, evaluate.rps(base[0], 1))
        self.assertIsNone(evaluate.report(rows, 2030))


def _match(i, kickoff, xg=None):
    # one pairing per season, as in the real league: each game gets its own opponent
    away = ("Freiburg", "Mainz 05", "Augsburg")[i - 1]
    return MatchRow(id=f"t:{i}", season=2026, kickoff=kickoff, home_name="Bayern Munich", away_name=away,
                    is_result=xg is not None, xg_home=xg, xg_away=xg, goals_home=None, goals_away=None, source="t")


class FreshnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(os.path.join(self.tmp.name, "f.sqlite"))
        db.init(self.conn)
        with db.transaction(self.conn):
            store_matches(self.conn, [_match(1, "2026-12-12 14:30:00", 1.2), _match(2, "2026-12-13 16:30:00"),
                                      _match(3, "2026-12-20 14:30:00")])
        self.now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def set_import(self, text):
        with db.transaction(self.conn):
            db.set_meta(self.conn, "imported_at", text)

    def test_stuck_updates_are_reported(self):
        self.set_import("2026-12-12 22:40:00")
        f = queries.freshness(self.conn, self.now)
        self.assertEqual((f["overdue"], f["overdue_since"][:10], f["stale"]), (1, "2026-12-13", True))
        html = render.page("Test", "", "/", {"freshness": f})
        self.assertIn("Daten nicht aktuell", html)
        self.assertIn("13.12.2026", html)

    def test_postponed_game_with_working_updates_is_fine(self):
        self.set_import("2026-12-15 06:20:00")
        self.assertFalse(queries.freshness(self.conn, self.now)["stale"])

    def test_never_imported_counts_as_stuck(self):
        self.assertTrue(queries.freshness(self.conn, self.now)["stale"])

    def test_nothing_overdue_is_fine_even_without_imports(self):
        early = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)   # game 2 is not 36 h old yet
        self.assertFalse(queries.freshness(self.conn, early)["stale"])
        self.assertNotIn("Daten nicht aktuell", render.page("Test", "", "/", {"freshness": {"stale": False}}))


class StatusCommandTest(unittest.TestCase):
    def test_status_prints_forecast_quality_and_staleness(self):
        from xgelo import __main__ as cli
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s.sqlite")
            synthetic.build_db(path, last_season=2016, unplayed_last=30).close()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["--db", path, "status"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("Prognosegüte ab 2015/16", text)   # no 2019/20 in this database
        self.assertIn("WARNUNG: Daten nicht aktuell", text)   # open 2017 games, never imported


if __name__ == "__main__":
    unittest.main()
