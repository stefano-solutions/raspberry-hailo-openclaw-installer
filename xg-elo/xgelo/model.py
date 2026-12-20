"""ClubElo mathematics applied to rounded xG results.

A match "result" in this system is the end-of-match xG of both teams, each
rounded to the nearest integer (half up): 1.49 : 0.51 -> 1 : 1.
"""

import math

from . import config

N = config.GOAL_CAP + 1          # goals 0..GOAL_CAP per team in the histogram
CELLS = [(h, a) for h in range(N) for a in range(N)]


def round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def expected(dr: float) -> float:
    """ClubElo: E = 1 / (10^(-dr/400) + 1); dr includes the home field advantage."""
    return 1.0 / (10.0 ** (-dr / config.ELO_SCALE) + 1.0)


def result_value(gh: int, ga: int) -> float:
    return 1.0 if gh > ga else 0.5 if gh == ga else 0.0


def _margin_summary(P: list[float]) -> tuple[dict, float, float, float, float]:
    """Goal-difference distribution, expected total and the ClubElo margin
    normalisation sum(sqrt(m) * p_m / p_1X2) for wins and for losses."""
    gd: dict[int, float] = {}
    total = 0.0
    for (h, a), p in zip(CELLS, P):
        gd[h - a] = gd.get(h - a, 0.0) + p
        total += p * (h + a)
    p_win = sum(p for d, p in gd.items() if d > 0)
    p_loss = sum(p for d, p in gd.items() if d < 0)
    s_win = sum(math.sqrt(d) * p for d, p in gd.items() if d > 0) / p_win if p_win > 0 else 1.0
    s_loss = sum(math.sqrt(-d) * p for d, p in gd.items() if d < 0) / p_loss if p_loss > 0 else 1.0
    return gd, total, s_win, s_loss, p_win


class Histogram:
    """Result histogram for the Elo difference (ClubElo: "The match odds are based
    on a result histogram for the two club's Elo difference").

    ClubElo builds it from about a century of matches. Our sample is a few
    thousand Bundesliga games, so the histogram is smoothed over the Elo
    difference (local-linear Gaussian kernel, see build). Every game enters
    twice (as played and mirrored with -dr), because the home advantage is
    already part of dr.
    """

    def __init__(self, grid: list[float], dists: list[list[float]], n_games: int, source: str,
                 support: tuple[float, float] | None = None):
        self.grid = grid
        self.dists = dists
        self.n_games = n_games
        self.source = source
        self.support = support or (grid[0], grid[-1])
        self.summaries = [_margin_summary(P) for P in dists]

    # --- construction ---------------------------------------------------------
    @classmethod
    def default(cls) -> "Histogram":
        """Starting point before any data-driven histogram exists: independent
        Poisson goals whose means move with the Elo difference."""
        grid = cls._grid()
        dists = []
        for g in grid:
            lam_h = 1.3 * math.exp(0.0022 * g)
            lam_a = 1.3 * math.exp(-0.0022 * g)
            ph = [math.exp(-lam_h) * lam_h ** k / math.factorial(k) for k in range(N)]
            pa = [math.exp(-lam_a) * lam_a ** k / math.factorial(k) for k in range(N)]
            ph[-1] += 1.0 - sum(ph)
            pa[-1] += 1.0 - sum(pa)
            dists.append([ph[h] * pa[a] for h, a in CELLS])
        return cls(grid, dists, 0, "poisson-start")

    @classmethod
    def build(cls, samples: list[tuple[float, int, int]]) -> "Histogram":
        """Local-linear kernel estimate of every score probability over dr.

        A plain kernel average (local constant) is biased at the ends of the data:
        at dr = +500 the window mostly reaches games with smaller dr, so the
        favourite's chances would fall again. Fitting a line inside the window
        (p(x) = a + b * (x - dr), weighted least squares, estimate = a) removes that
        first-order bias. The window widens until enough games carry weight;
        a small pseudo-count of the overall distribution keeps sparse cells stable.
        Negative estimates are clipped and the distribution renormalised.
        """
        if len(samples) < 50:
            return cls.default()
        step = config.HIST_GRID_STEP
        bins: dict[float, list[float]] = {}
        overall = [0.0] * len(CELLS)
        for dr, h, a in samples:
            h, a = min(h, config.GOAL_CAP), min(a, config.GOAL_CAP)
            for d, x, y in ((dr, h, a), (-dr, a, h)):
                center = round(d / step) * step
                counts = bins.setdefault(center, [0.0] * len(CELLS))
                idx = x * N + y
                counts[idx] += 1.0
                overall[idx] += 1.0
        total = sum(overall)
        prior = [c / total for c in overall]
        bin_items = [(center, [(i, c) for i, c in enumerate(counts) if c], sum(counts))
                     for center, counts in sorted(bins.items())]

        grid = cls._grid()
        dists: list[list[float] | None] = []
        alpha = config.HIST_PRIOR_WEIGHT

        def n_eff_at(g: float, bw: float) -> tuple[float, list[float]]:
            weights = [math.exp(-0.5 * ((c - g) / bw) ** 2) for c, _, _ in bin_items]
            s1 = sum(w * n for w, (_, _, n) in zip(weights, bin_items))
            s2 = sum(w * w * n for w, (_, _, n) in zip(weights, bin_items))
            return (s1 * s1 / s2 if s2 > 0 else 0.0), weights

        # Support: the contiguous range around dr = 0 where the plain window still
        # holds enough games. Beyond it the distribution at the edge is used
        # unchanged (no extrapolation into differences that never occurred).
        supported = [n_eff_at(g, config.HIST_BANDWIDTH)[0] >= config.HIST_SUPPORT_N for g in grid]
        mid = min(range(len(grid)), key=lambda i: abs(grid[i]))
        lo_i = hi_i = mid
        while lo_i > 0 and supported[lo_i - 1]:
            lo_i -= 1
        while hi_i < len(grid) - 1 and supported[hi_i + 1]:
            hi_i += 1
        for gi, g in enumerate(grid):
            if gi < lo_i or gi > hi_i:
                dists.append(None)
                continue
            bw = config.HIST_BANDWIDTH
            while True:
                n_eff, weights = n_eff_at(g, bw)
                if n_eff >= config.HIST_MIN_EFFECTIVE_N or bw > 2000:
                    break
                bw *= 1.25
            S0, S1, S2 = alpha, 0.0, 0.0
            T0 = [alpha * p for p in prior]
            T1 = [0.0] * len(CELLS)
            for w, (c, nz, n) in zip(weights, bin_items):
                if w < 1e-12:
                    continue
                u = c - g
                S0 += w * n
                S1 += w * n * u
                S2 += w * n * u * u
                for i, cnt in nz:
                    T0[i] += w * cnt
                    T1[i] += w * cnt * u
            det = S0 * S2 - S1 * S1
            if det <= 1e-9 * max(S0 * S2, 1e-300):
                est = [t / S0 for t in T0]
            else:
                est = [(S2 * t0 - S1 * t1) / det for t0, t1 in zip(T0, T1)]
            est = [max(v, 0.0) for v in est]
            z = sum(est)
            dists.append([v / z for v in est])
        for gi in range(len(grid)):
            if dists[gi] is None:
                dists[gi] = list(dists[lo_i] if gi < lo_i else dists[hi_i])
        return cls(grid, dists, len(samples), "local-linear kernel", (grid[lo_i], grid[hi_i]))

    @staticmethod
    def _grid() -> list[float]:
        return [float(x) for x in range(config.HIST_GRID_MIN, config.HIST_GRID_MAX + 1,
                                        config.HIST_GRID_STEP)]

    # --- lookup ---------------------------------------------------------------
    def _locate(self, dr: float) -> tuple[int, int, float]:
        g0, step = self.grid[0], config.HIST_GRID_STEP
        pos = (min(max(dr, self.grid[0]), self.grid[-1]) - g0) / step
        i = min(int(pos), len(self.grid) - 2)
        return i, i + 1, pos - i

    def distribution(self, dr: float) -> list[float]:
        i, j, f = self._locate(dr)
        return [(1 - f) * p + f * q for p, q in zip(self.dists[i], self.dists[j])]

    def margin_norm(self, dr: float, home_won: bool) -> float:
        i, j, f = self._locate(dr)
        k = 2 if home_won else 3
        return (1 - f) * self.summaries[i][k] + f * self.summaries[j][k]

    def exp_total(self, dr: float) -> float:
        """ClubElo: expected total goals = long-term average at the same Elo difference."""
        i, j, f = self._locate(dr)
        return (1 - f) * self.summaries[i][1] + f * self.summaries[j][1]

    def outcome_curve(self, step: int = 50, limit: int = 600) -> list[dict]:
        rows = []
        for dr in range(-limit, limit + 1, step):
            P = self.distribution(dr)
            ph = sum(p for (h, a), p in zip(CELLS, P) if h > a)
            pd = sum(p for (h, a), p in zip(CELLS, P) if h == a)
            rows.append({"dr": dr, "home": ph, "draw": pd, "away": 1 - ph - pd,
                         "total": self.exp_total(dr), "elo": expected(dr)})
        return rows


def rating_change(dr: float, gh: int, ga: int, hist: Histogram) -> tuple[float, float, float]:
    """ClubElo margin rule.

    dElo_1X2   = (R - E) * k
    dElo_1goal = dElo_1X2 / sum_m(sqrt(m) * p_m / p_1X2)   (over winning or losing margins)
    dElo       = dElo_1goal * sqrt(margin)

    Returns (d_1x2, normaliser, delta) from the home team's view.
    """
    d_1x2 = (result_value(gh, ga) - expected(dr)) * config.K_FACTOR
    if gh == ga:
        return d_1x2, 1.0, d_1x2
    norm = hist.margin_norm(dr, home_won=gh > ga)
    return d_1x2, norm, d_1x2 * math.sqrt(abs(gh - ga)) / norm


def update_tilt(own: float, opponent: float, total_goals: int, exp_total: float) -> float:
    """ClubElo: New_tilt = 0.98 * Old_tilt + 0.02 * Game_total_goals / Opposition_tilt
    / Exp_Game_total_goals."""
    return (config.TILT_KEEP * own
            + config.TILT_LEARN * total_goals / opponent / max(exp_total, 1e-6))


# Cells grouped by goal difference, with the total goals of every cell (for the tilt).
_BY_DIFF = []
for _d in sorted({h - a for h, a in CELLS}):
    _idx = [i for i, (h, a) in enumerate(CELLS) if h - a == _d]
    _BY_DIFF.append((_idx, [CELLS[i][0] + CELLS[i][1] for i in _idx]))


def tilted_distribution(P: list[float], target_total: float) -> list[float]:
    """Shift the expected number of goals to `target_total` while keeping the
    goal-difference probabilities (Elo's job) untouched: inside every goal
    difference the scores are re-weighted by theta^(h+a). log(theta) is found by
    Newton's method (the mean's derivative is the summed within-group variance),
    kept inside the bracket [-3, 3]; an unreachable target ends at its edge."""
    parts = []
    for idx, totals in _BY_DIFF:
        ps = [P[i] for i in idx]
        mass = sum(ps)
        if mass > 0:
            parts.append((idx, totals, ps, mass))
    base = sum(p * t for _, totals, ps, _ in parts for p, t in zip(ps, totals))
    if abs(base - target_total) < 1e-6:
        return list(P)

    def weights(log_theta: float) -> list[list[float]]:
        return [[p * math.exp(log_theta * t) for p, t in zip(ps, totals)] for _, totals, ps, _ in parts]

    lo, hi, x = -3.0, 3.0, 0.0
    for _ in range(60):
        mean = var = 0.0
        for (_, totals, _, mass), w in zip(parts, weights(x)):
            z = sum(w)
            m1 = sum(wi * t for wi, t in zip(w, totals)) / z
            m2 = sum(wi * t * t for wi, t in zip(w, totals)) / z
            mean += mass * m1
            var += mass * (m2 - m1 * m1)
        err = mean - target_total
        if abs(err) < 1e-12:
            break
        if err < 0:
            lo = x
        else:
            hi = x
        if hi - lo < 1e-12:
            break
        step = x - err / var if var > 1e-15 else None
        x = step if step is not None and lo < step < hi else (lo + hi) / 2
    out = [0.0] * len(CELLS)
    for (idx, _, _, mass), w in zip(parts, weights(x)):
        z = sum(w)
        for i, wi in zip(idx, w):
            out[i] = mass * wi / z
    return out


def bucket_grid(P: list[float]) -> list[list[float]]:
    """Display grid: home goals 0,1,2,3,X (rows) x away goals 0,1,2,3,X (columns); X = 4+
    (config.BUCKET_LABELS)."""
    top = config.BUCKET_TOP
    grid = [[0.0] * (top + 1) for _ in range(top + 1)]
    for (h, a), p in zip(CELLS, P):
        grid[min(h, top)][min(a, top)] += p
    return grid


def bucket_of(h: int, a: int) -> tuple[int, int]:
    return min(h, config.BUCKET_TOP), min(a, config.BUCKET_TOP)


def predict(dr: float, tilt_home: float, tilt_away: float, hist: Histogram) -> dict:
    P = hist.distribution(dr)
    target = hist.exp_total(dr) * tilt_home * tilt_away
    Q = tilted_distribution(P, target)
    p_home = sum(p for (h, a), p in zip(CELLS, Q) if h > a)
    p_draw = sum(p for (h, a), p in zip(CELLS, Q) if h == a)
    top = sorted(((p, h, a) for (h, a), p in zip(CELLS, Q)), reverse=True)[:3]
    return {
        "p_home": p_home, "p_draw": p_draw, "p_away": max(0.0, 1.0 - p_home - p_draw),
        "buckets": bucket_grid(Q), "exp_total": target,
        "top_scores": [[h, a, p] for p, h, a in top],
    }
