import math
import random
import unittest

from xgelo import config, model


def synthetic_samples(n=3000, seed=3):
    """(dr, rounded home xG, rounded away xG) with a clear strength effect."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        dr = rng.gauss(60, 150)
        lam_h = math.exp(0.33 + dr / 900)
        lam_a = math.exp(0.33 - dr / 900)
        out.append((dr, model.round_half_up(lam_h * rng.gammavariate(5, 0.2)),
                    model.round_half_up(lam_a * rng.gammavariate(5, 0.2))))
    return out


class RoundingTest(unittest.TestCase):
    def test_round_half_up(self):
        self.assertEqual([model.round_half_up(x) for x in (0.0, 0.49, 0.5, 1.49, 1.5, 2.5, 3.51)],
                         [0, 0, 1, 1, 2, 3, 4])


class EloFormulaTest(unittest.TestCase):
    def test_expected(self):
        self.assertAlmostEqual(model.expected(0), 0.5)
        self.assertAlmostEqual(model.expected(400), 10 / 11)
        for d in (35, 120, 333):
            self.assertAlmostEqual(model.expected(d) + model.expected(-d), 1.0)

    def test_result_value(self):
        self.assertEqual((model.result_value(2, 1), model.result_value(1, 1), model.result_value(0, 3)),
                         (1.0, 0.5, 0.0))

    def test_draw_has_no_margin_weight(self):
        hist = model.Histogram.build(synthetic_samples())
        d_1x2, norm, delta = model.rating_change(80, 1, 1, hist)
        self.assertAlmostEqual(d_1x2, (0.5 - model.expected(80)) * config.K_FACTOR)
        self.assertEqual(norm, 1.0)
        self.assertAlmostEqual(delta, d_1x2)

    def test_margin_rule_keeps_expected_exchange(self):
        """ClubElo normalisation: averaged over the histogram's own score
        distribution, the margin-weighted change equals the plain 1X2 change."""
        hist = model.Histogram.build(synthetic_samples())
        for dr in (-250, -40, 0, 90, 310):
            P = hist.distribution(dr)
            e_delta = e_1x2 = 0.0
            for (h, a), p in zip(model.CELLS, P):
                d_1x2, _, delta = model.rating_change(dr, h, a, hist)
                e_delta += p * delta
                e_1x2 += p * d_1x2
            self.assertAlmostEqual(e_delta, e_1x2, places=6)

    def test_bigger_margin_moves_more(self):
        hist = model.Histogram.build(synthetic_samples())
        one = model.rating_change(50, 2, 1, hist)[2]
        three = model.rating_change(50, 4, 1, hist)[2]
        self.assertAlmostEqual(three / one, math.sqrt(3))


class HistogramTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hist = model.Histogram.build(synthetic_samples())

    def test_distributions_are_normalised(self):
        for P in self.hist.dists[::17]:
            self.assertAlmostEqual(sum(P), 1.0)
            self.assertTrue(all(p >= 0 for p in P))

    def test_mirror_symmetry(self):
        for dr in (0, 70, 260):
            P, Q = self.hist.distribution(dr), self.hist.distribution(-dr)
            for (h, a), p in zip(model.CELLS, P):
                self.assertAlmostEqual(p, Q[a * model.N + h], places=9)

    def test_home_win_probability_rises_with_dr(self):
        curve = self.hist.outcome_curve(step=25, limit=1000)
        homes = [r["home"] for r in curve]
        for a, b in zip(homes, homes[1:]):
            self.assertGreaterEqual(b, a - 0.01)
        self.assertGreater(curve[-1]["home"], curve[len(curve) // 2]["home"] + 0.2)

    def test_support_and_flat_edges(self):
        lo, hi = self.hist.support
        self.assertLess(lo, 0)
        self.assertGreater(hi, 0)
        self.assertLess(hi, config.HIST_GRID_MAX)
        self.assertEqual(self.hist.distribution(hi + 200), self.hist.distribution(config.HIST_GRID_MAX))

    def test_too_few_samples_fall_back_to_default(self):
        self.assertEqual(model.Histogram.build(synthetic_samples(20)).source, "poisson-start")


class PredictionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hist = model.Histogram.build(synthetic_samples())

    def test_tilt_moves_goals_not_outcome(self):
        P = self.hist.distribution(120)
        base_total = self.hist.exp_total(120)
        Q = model.tilted_distribution(P, base_total * 1.25)
        total = sum(p * (h + a) for (h, a), p in zip(model.CELLS, Q))
        self.assertAlmostEqual(total, base_total * 1.25, places=3)
        gd = lambda D: {d: sum(p for (h, a), p in zip(model.CELLS, D) if h - a == d) for d in range(-6, 7)}
        for d, p in gd(P).items():
            self.assertAlmostEqual(p, gd(Q)[d], places=9)

    def test_tilt_matches_the_plain_bisection(self):
        """Newton must land where a plain bisection on log(theta) in [-3, 3] lands,
        also for targets out of reach (both end at the edge of the bracket)."""
        def bisection(P, target):
            groups = {}
            for i, (h, a) in enumerate(model.CELLS):
                groups.setdefault(h - a, []).append(i)

            def shaped(x):
                out = [0.0] * len(model.CELLS)
                for idx in groups.values():
                    mass = sum(P[i] for i in idx)
                    if mass > 0:
                        w = [P[i] * math.exp(x * sum(model.CELLS[i])) for i in idx]
                        for i, wi in zip(idx, w):
                            out[i] = mass * wi / sum(w)
                return out, sum(p * (h + a) for p, (h, a) in zip(out, model.CELLS))
            lo, hi = -3.0, 3.0
            for _ in range(60):
                out, mean = shaped((lo + hi) / 2)
                lo, hi = ((lo + hi) / 2, hi) if mean < target else (lo, (lo + hi) / 2)
            return out

        for dr in (-450, -120, 0, 35, 260, 600):
            P = self.hist.distribution(dr)
            base = self.hist.exp_total(dr)
            for factor in (0.3, 0.8, 0.97, 1.0, 1.04, 1.3, 2.0, 6.0):
                new, ref = model.tilted_distribution(P, base * factor), bisection(P, base * factor)
                for a, b in zip(new, ref):
                    self.assertAlmostEqual(a, b, places=6, msg=(dr, factor))

    def test_buckets(self):
        P = [0.0] * len(model.CELLS)
        P[5 * model.N + 0] = 0.25    # 5:0 -> X:0
        P[1 * model.N + 4] = 0.25    # 1:4 -> 1:X
        P[3 * model.N + 1] = 0.5     # 3:1 -> its own field
        grid = model.bucket_grid(P)
        self.assertEqual((len(grid), len(grid[0])), (5, 5))
        self.assertEqual(grid[4][0], 0.25)
        self.assertEqual(grid[1][4], 0.25)
        self.assertEqual(grid[3][1], 0.5)
        self.assertEqual(model.bucket_of(7, 2), (4, 2))
        self.assertEqual(model.bucket_of(3, 3), (3, 3))

    def test_predict_sums_to_one(self):
        pr = model.predict(75, 1.05, 0.97, self.hist)
        self.assertAlmostEqual(pr["p_home"] + pr["p_draw"] + pr["p_away"], 1.0)
        self.assertAlmostEqual(sum(sum(r) for r in pr["buckets"]), 1.0)
        self.assertEqual(len(pr["top_scores"]), 3)
        self.assertAlmostEqual(pr["exp_total"], self.hist.exp_total(75) * 1.05 * 0.97)

    def test_tilt_update(self):
        # more goals than expected against a neutral opponent -> tilt rises
        self.assertGreater(model.update_tilt(1.0, 1.0, 5, 2.6), 1.0)
        self.assertAlmostEqual(model.update_tilt(1.0, 1.0, 2.6, 2.6), 1.0)


if __name__ == "__main__":
    unittest.main()
