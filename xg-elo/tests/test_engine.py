import json
import os
import tempfile
import unittest
from collections import defaultdict
from unittest import mock

from xgelo import config, db, engine, evaluate, model, promotions
from tests import synthetic


class EngineTest(unittest.TestCase):
    """Synthetic seasons 2014/15-2016/17, last four matchdays still open."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = os.path.join(cls.tmp.name, "t.sqlite")
        cls.conn = synthetic.build_db(cls.path, last_season=2016, unplayed_last=30)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.tmp.cleanup()

    def played(self):
        return self.conn.execute(
            "SELECT m.*, c.* FROM matches m JOIN match_calc c ON c.match_id = m.id "
            "WHERE m.is_result = 1 ORDER BY m.kickoff, m.id").fetchall()

    def test_every_match_is_calculated(self):
        n_matches = self.conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        n_calc = self.conn.execute("SELECT COUNT(*) FROM match_calc").fetchone()[0]
        self.assertEqual(n_matches, 3 * 306)
        self.assertEqual(n_calc, n_matches)

    def test_result_is_rounded_xg(self):
        for r in self.played():
            self.assertEqual((r["xr_home"], r["xr_away"]),
                             (model.round_half_up(r["xg_home"]), model.round_half_up(r["xg_away"])))

    def test_zero_sum_exchange(self):
        for r in self.played():
            self.assertAlmostEqual(r["elo_home_post"] - r["elo_home"], r["delta"], places=9)
            self.assertAlmostEqual(r["elo_away_post"] - r["elo_away"], -r["delta"], places=9)
            self.assertAlmostEqual(r["e_home"], model.expected(r["elo_home"] - r["elo_away"] + r["hfa"]))
            self.assertAlmostEqual(r["dr"], r["elo_home"] - r["elo_away"] + r["hfa"])

    def test_ratings_carry_over_between_games(self):
        last = {}
        for r in self.played():
            for team, before, after in ((r["home"], r["elo_home"], r["elo_home_post"]),
                                        (r["away"], r["elo_away"], r["elo_away_post"])):
                if team in last and last[team][1] == r["season"]:
                    self.assertAlmostEqual(before, last[team][0], places=9)
                last[team] = (after, r["season"])

    def test_hfa_updates_daily(self):
        day_sum = defaultdict(float)
        hfa_used = {}
        for r in self.played():
            day = r["kickoff"][:10]
            day_sum[day] += r["delta"]
            hfa_used.setdefault(day, r["hfa"])
        hist = self.conn.execute("SELECT date, hfa FROM hfa_history ORDER BY rowid").fetchall()
        self.assertEqual([h["date"] for h in hist], sorted(day_sum))
        previous = config.HFA_START
        for h in hist:
            self.assertAlmostEqual(hfa_used[h["date"]], previous, places=9)
            self.assertAlmostEqual(h["hfa"] - previous, day_sum[h["date"]] * config.HFA_UPDATE_RATE, places=9)
            previous = h["hfa"]

    def test_promoted_club_inherits_by_place(self):
        curated = promotions.load_curated()
        for season in (2015, 2016):
            rows = self.conn.execute("SELECT * FROM transitions WHERE season = ? ORDER BY promoted_pos",
                                     (season,)).fetchall()
            self.assertEqual({r["promoted"] for r in rows}, {k for k, _ in curated[season]["promoted"]})
            rel_by_pos = sorted(curated[season]["relegated"], key=lambda x: x[1])
            for r, (rel, pos) in zip(rows, rel_by_pos):
                self.assertEqual((r["relegated"], r["relegated_pos"], r["source"]), (rel, pos, "curated"))
                last_elo = self.conn.execute(
                    "SELECT elo FROM team_history WHERE team = ? AND date < ? ORDER BY seq DESC LIMIT 1",
                    (rel, f"{season}-07-01")).fetchone()[0]
                start = self.conn.execute(
                    "SELECT elo, tilt FROM team_history WHERE team = ? AND kind = 'promoted' AND date = ?",
                    (r["promoted"], f"{season}-07-01")).fetchone()
                self.assertAlmostEqual(start["elo"], last_elo, places=9)
                self.assertAlmostEqual(r["elo"], last_elo, places=9)
                self.assertEqual(start["tilt"], config.TILT_START)

    def test_fixtures_are_predicted(self):
        rows = self.conn.execute(
            "SELECT c.* FROM matches m JOIN match_calc c ON c.match_id = m.id WHERE m.is_result = 0").fetchall()
        self.assertEqual(len(rows), 4 * 9)
        for r in rows:
            self.assertIsNone(r["xr_home"])
            self.assertAlmostEqual(r["p_home"] + r["p_draw"] + r["p_away"], 1.0)

    def test_pairings_cover_every_current_club_pair(self):
        clubs = {r[0] for r in self.conn.execute("SELECT team FROM team_seasons WHERE season = 2016")}
        rows = self.conn.execute("SELECT * FROM pairings").fetchall()
        self.assertEqual(len(rows), 18 * 17)
        self.assertEqual({(r["home"], r["away"]) for r in rows}, {(a, b) for a in clubs for b in clubs if a != b})
        for r in rows:
            self.assertAlmostEqual(r["p_home"] + r["p_draw"] + r["p_away"], 1.0)
            self.assertAlmostEqual(sum(map(sum, json.loads(r["buckets"]))), 1.0)

    def test_pairings_equal_the_forecast_of_scheduled_games(self):
        fixtures = self.conn.execute(
            "SELECT m.home, m.away, c.* FROM matches m JOIN match_calc c ON c.match_id = m.id "
            "WHERE m.is_result = 0").fetchall()
        for f in fixtures:
            p = self.conn.execute("SELECT * FROM pairings WHERE home = ? AND away = ?", (f["home"], f["away"])).fetchone()
            for col in ("elo_home", "elo_away", "hfa", "dr", "p_home", "p_draw", "p_away", "exp_total"):
                self.assertAlmostEqual(p[col], f[col], places=9, msg=col)
            self.assertEqual(json.loads(p["buckets"]), json.loads(f["buckets"]))

    def test_compute_is_deterministic(self):
        before = self.conn.execute("SELECT team, elo FROM team_history ORDER BY seq").fetchall()
        engine.compute(self.conn, log=lambda *_: None)
        after = self.conn.execute("SELECT team, elo FROM team_history ORDER BY seq").fetchall()
        self.assertEqual([tuple(r) for r in before], [tuple(r) for r in after])

    def test_forecast_evaluation_is_stored(self):
        stored = db.get_meta(self.conn, "forecast")
        walk, inside = (evaluate.from_json(stored[k]) for k in ("walk_forward", "in_sample"))
        played = self.conn.execute("SELECT COUNT(*) FROM matches WHERE is_result = 1 AND season >= 2015").fetchone()[0]
        self.assertEqual((walk["from_season"], walk["total"].n), (2015, played))
        self.assertEqual((inside["from_season"], inside["total"].n), (2015, played))
        self.assertEqual([s for s, _ in walk["seasons"]], [2015, 2016])
        self.assertNotEqual(walk["total"].rps, inside["total"].rps)   # different histograms
        self.assertLess(walk["total"].rps, walk["total"].rps_base)     # Elo helps even without hindsight

    def test_walk_forward_forecasts_never_see_later_results(self):
        games = engine.load_games(self.conn)
        seasons = sorted({g.season for g in games})
        members = {s: set() for s in seasons}
        for g in games:
            members[g.season].update((g.home, g.away))
        transitions = promotions.resolve(self.conn, seasons, members, lambda _: None)

        def forecasts(changed=None, refit=True):
            run = [g if g.id != changed else engine.Game(g.id, g.season, g.kickoff, g.home, g.away, True,
                                                         g.xg_away + 2.0, g.xg_home) for g in games]
            sim = engine.simulate(run, seasons, members, transitions, model.Histogram.default(), predict=True,
                                  refit=refit)
            return {c["match_id"]: (c["p_home"], c["p_draw"], c["buckets"]) for c in sim.calcs if "xr_home" in c}

        last_2015 = max((g for g in games if g.season == 2015 and g.is_result), key=lambda g: (g.kickoff, g.id))
        before, after = forecasts(), forecasts(changed=last_2015.id)
        order = [g.id for g in games if g.is_result]
        cut = order.index(last_2015.id)
        for mid in order[:cut + 1]:   # everything up to the changed game itself: identical
            self.assertEqual(before[mid], after[mid], mid)
        self.assertTrue(any(before[mid] != after[mid] for mid in order[cut + 1:]))   # later ones learn from it
        # the histogram really is re-estimated: from 2015 on the forecasts differ from the start histogram
        fixed = forecasts(refit=False)
        first_2014 = [g.id for g in games if g.is_result and g.season == 2014]
        later = [g.id for g in games if g.is_result and g.season >= 2015]
        self.assertTrue(all(before[mid] == fixed[mid] for mid in first_2014))
        self.assertTrue(all(before[mid] != fixed[mid] for mid in later[:50]))

    def test_meta(self):
        self.assertEqual(db.get_meta(self.conn, "seasons"), [2014, 2015, 2016])
        self.assertEqual(db.get_meta(self.conn, "warnings"), [])
        hist = db.get_meta(self.conn, "histogram")
        self.assertEqual(hist["games"], 3 * 306 - 36)
        self.assertEqual(len(hist["support"]), 2)


class AutomaticPromotionTest(unittest.TestCase):
    """Without curated entries: relegated order from the real table, promoted order
    from stored 2. Bundesliga tables, otherwise flagged as unverified."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.sqlite")

    def tearDown(self):
        self.tmp.cleanup()

    def build(self):
        with mock.patch.object(promotions, "load_curated", return_value={}):
            return synthetic.build_db(self.path, last_season=2015, unplayed_last=None)

    def test_unverified_without_second_division(self):
        conn = self.build()
        rows = conn.execute("SELECT * FROM transitions").fetchall()
        self.assertEqual({r["source"] for r in rows}, {"unverified"})
        warnings = db.get_meta(conn, "warnings")
        self.assertTrue(any("unbestätigt" in w for w in warnings))
        # readable: season label and club names, no Python lists of internal keys
        self.assertTrue(any(w.startswith("Wechsel in die Saison 2015/16:") for w in warnings), warnings)
        self.assertFalse(any("['" in w for w in warnings), warnings)
        real = promotions.real_table(conn, 2014)
        relegated = sorted((r["relegated"] for r in rows), key=real.index)
        self.assertEqual([r["relegated"] for r in sorted(rows, key=lambda r: r["relegated_pos"])], relegated)
        conn.close()

    def test_order_from_second_division_table(self):
        conn = self.build()
        promoted = [r["promoted"] for r in conn.execute("SELECT promoted FROM transitions")]
        # 2. BL table 2014/15 with the promoted clubs on 2nd and 1st place (reverse alphabetical)
        order = ["Unbekannt A"] + sorted(promoted, reverse=True)
        names = {"sv-darmstadt-98": "SV Darmstadt 98"}
        with db.transaction(conn):
            conn.executemany("INSERT INTO second_division(season, position, team, source) VALUES(?,?,?,?)",
                             [(2014, i + 1, names.get(t, t), "test") for i, t in enumerate(order)])
        with mock.patch.object(promotions, "load_curated", return_value={}):
            engine.compute(conn, log=lambda *_: None)
        rows = conn.execute("SELECT * FROM transitions ORDER BY promoted_pos").fetchall()
        self.assertEqual({r["source"] for r in rows}, {"openligadb"})
        self.assertEqual([r["promoted"] for r in rows], sorted(promoted, reverse=True))
        self.assertEqual([r["promoted_pos"] for r in rows], [2, 3])
        rel_pos = [r["relegated_pos"] for r in rows]
        self.assertEqual(rel_pos, sorted(rel_pos))      # best promoted <- best relegated
        conn.close()

    def test_best_to_worst_option(self):
        with mock.patch.object(config, "INHERIT_ORDER", "best_to_worst"):
            conn = synthetic.build_db(self.path, last_season=2015, unplayed_last=None)
        rows = conn.execute("SELECT * FROM transitions ORDER BY promoted_pos").fetchall()
        rel_pos = [r["relegated_pos"] for r in rows]
        self.assertEqual(rel_pos, sorted(rel_pos, reverse=True))
        conn.close()


class SkipUnchangedTest(unittest.TestCase):
    def test_computes_only_when_an_input_changed(self):
        from xgelo import config, kicktipp
        with tempfile.TemporaryDirectory() as tmp:
            conn = synthetic.build_db(os.path.join(tmp, "s.sqlite"), last_season=2015, unplayed_last=20)
            quiet = lambda *_: None
            stand = lambda: db.get_meta(conn, "computed_at")
            with db.transaction(conn):
                db.set_meta(conn, "computed_at", "before")
            self.assertFalse(engine.compute_if_changed(conn, quiet))
            self.assertEqual(stand(), "before")

            # a new odds reading alone: only the market tip follows
            mid, kickoff = conn.execute("SELECT id, kickoff FROM matches WHERE is_result = 0 LIMIT 1").fetchone()
            with db.transaction(conn):
                conn.execute("INSERT INTO odds VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (mid, "stand", "test", "2000-01-01 00:00:00", .2, .2, .6, .5, .05, 1, "{}"))
            self.assertFalse(engine.compute_if_changed(conn, quiet))
            self.assertEqual(stand(), "before")
            tip = db.get_meta(conn, "kicktipp")["advice"][mid]["market"]["tip"]
            self.assertLess(tip[0], tip[1])

            # a corrected xG, then a changed setting: everything is computed again
            with db.transaction(conn):
                conn.execute("UPDATE matches SET xg_home = xg_home + 1 WHERE id = "
                             "(SELECT id FROM matches WHERE is_result = 1 LIMIT 1)")
            self.assertTrue(engine.compute_if_changed(conn, quiet))
            self.assertNotEqual(stand(), "before")
            self.assertFalse(engine.compute_if_changed(conn, quiet))
            with mock.patch.object(config, "KICKTIPP_POINTS", (5, 3, 1)):
                self.assertTrue(engine.compute_if_changed(conn, quiet))
            conn.close()


if __name__ == "__main__":
    unittest.main()
