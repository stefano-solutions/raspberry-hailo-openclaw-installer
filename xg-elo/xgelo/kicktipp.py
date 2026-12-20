"""What to tip in Kicktipp, from xG-Elo's own xG-result probabilities.

The probabilities are the site's: the histogram of rounded xG results over the
pre-match Elo difference dr, tilted to both clubs' tilt (model.predict, the full
7x7 distribution behind the 4x4 grids). Every tip's expected Kicktipp points are
computed against it as if the xG result were the real one.

Points: Kicktipp's default rule, exact result 4, right goal difference 3 (not for
draws), right tendency 2 (configurable: XGELO_KICKTIPP="4,3,2").

The recommendation is the favourite's 2:1 (1:2 away), the favourite being the
side whose win is more likely in that distribution. A walk-forward backtest on this
database (see backtest, shown on /kicktipp) finds no choice of score that beats it;
the points come from the tendency. Taking the tip with the most expected points
instead also tips 1:1 at times (rounded xG often end 1:1) and scored a little less.
That tip is shown next to the recommendation when it differs.
"""

import math
from collections import defaultdict

from . import config, model

TIPS = [(h, a) for h in range(5) for a in range(5)]
BACKTEST_FROM = config.DISPLAY_FROM_SEASON


def rule() -> tuple[int, int, int]:
    return config.KICKTIPP_POINTS


def points(tip: tuple[int, int], res: tuple[int, int], pts: tuple[int, int, int] | None = None) -> int:
    exact, diff, tendency = pts or rule()
    if tuple(tip) == tuple(res):
        return exact
    if tip[0] - tip[1] == res[0] - res[1] and res[0] != res[1]:
        return diff
    sign = lambda x: (x > 0) - (x < 0)
    return tendency if sign(tip[0] - tip[1]) == sign(res[0] - res[1]) else 0


def distribution(hist: model.Histogram, dr: float, tilt_home: float, tilt_away: float) -> list[float]:
    """The full xG-result distribution of a game, as model.predict builds it."""
    return model.tilted_distribution(hist.distribution(dr), hist.exp_total(dr) * tilt_home * tilt_away)


def expected_points(P: list[float]) -> dict[tuple[int, int], float]:
    return {t: sum(p * points(t, r) for r, p in zip(model.CELLS, P)) for t in TIPS}


def favourite_tip(p_home: float, p_away: float) -> tuple[int, int]:
    return (2, 1) if p_home >= p_away else (1, 2)


def _outcomes(P: list[float]) -> tuple[float, float, float]:
    p_home = sum(p for (h, a), p in zip(model.CELLS, P) if h > a)
    p_draw = sum(p for (h, a), p in zip(model.CELLS, P) if h == a)
    return p_home, p_draw, max(0.0, 1.0 - p_home - p_draw)


def advise(P: list[float]) -> dict:
    ev = expected_points(P)
    p_home, p_draw, p_away = _outcomes(P)
    tip = favourite_tip(p_home, p_away)
    best = max(ev, key=ev.get)
    others = sorted((t for t in ev if t != tip), key=lambda t: -ev[t])[:4]
    return {"tip": list(tip), "ev": ev[tip], "p_tendency": p_home if tip[0] > tip[1] else p_away,
            "p_home": p_home, "p_draw": p_draw, "p_away": p_away,
            "best": list(best), "best_ev": ev[best],
            "alternatives": [[t[0], t[1], ev[t]] for t in others]}


def backtest(rows: list[tuple]) -> dict | None:
    """Walk-forward: every season from BACKTEST_FROM is tipped with an xG-result
    histogram of the seasons before it only (and the clubs' tilt before the game).
    rows: (season, dr, tilt_home, tilt_away, xr_home, xr_away, goals_home, goals_away)
    of rated games in time order. Tips are scored against the real goals."""
    seasons = sorted({r[0] for r in rows if r[0] >= BACKTEST_FROM})
    names = ("favourite", "expected", "likely", "home")
    total, per = defaultdict(float), defaultdict(lambda: defaultdict(float))
    games, diffs = defaultdict(int), defaultdict(list)
    promised = 0.0                     # expected points of the favourite's tip, on xG results
    for season in seasons:
        past = [(r[1], r[4], r[5]) for r in rows if r[0] < season]
        if len(past) < 300:
            continue
        hist = model.Histogram.build(past)
        for s, dr, th, ta, _xh, _xa, gh, ga in (r for r in rows if r[0] == season):
            P = distribution(hist, dr, th, ta)
            ev = expected_points(P)
            p_home, _p_draw, p_away = _outcomes(P)
            tips = {"favourite": favourite_tip(p_home, p_away), "expected": max(ev, key=ev.get),
                    "likely": model.CELLS[max(range(len(P)), key=P.__getitem__)], "home": (2, 1)}
            fav = points(tips["favourite"], (gh, ga))
            promised += ev[tips["favourite"]]
            for n in names:
                p = points(tips[n], (gh, ga))
                total[n] += p
                per[n][season] += p
                diffs[n].append(p - fav)
            games[season] += 1
    n_all = sum(games.values())
    if not n_all:
        return None

    def ci(d):
        m = sum(d) / len(d)
        sd = math.sqrt(sum((x - m) ** 2 for x in d) / (len(d) - 1)) if len(d) > 1 else 0.0
        return [m, 1.96 * sd / math.sqrt(len(d))]
    return {"games": n_all, "rule": list(rule()),
            "overall": {n: total[n] / n_all for n in names},
            "promised": promised / n_all,
            "vs_favourite": {n: ci(diffs[n]) for n in names if n != "favourite"},
            "seasons": [{"season": s, "games": games[s], **{n: per[n][s] / games[s] for n in names}}
                        for s in sorted(games)]}


def compute(conn, hist: model.Histogram) -> dict:
    """Advice for every open game (with the histogram of the ratings just computed)
    and the backtest; stored by engine.compute."""
    advice = {}
    for mid, dr, th, ta in conn.execute(
            "SELECT m.id, c.dr, c.tilt_home, c.tilt_away FROM matches m JOIN match_calc c ON c.match_id = m.id "
            "WHERE m.is_result = 0 AND m.goals_home IS NULL AND c.dr IS NOT NULL"):
        advice[mid] = advise(distribution(hist, dr, th, ta))
    rows = [tuple(r) for r in conn.execute(
        "SELECT m.season, c.dr, c.tilt_home, c.tilt_away, c.xr_home, c.xr_away, m.goals_home, m.goals_away "
        "FROM matches m JOIN match_calc c ON c.match_id = m.id WHERE m.is_result = 1 AND m.goals_home IS NOT NULL "
        "AND m.goals_away IS NOT NULL AND c.dr IS NOT NULL ORDER BY m.kickoff, m.id")]
    return {"advice": advice, "backtest": backtest(rows), "rule": list(rule()), "basis": "xg"}
