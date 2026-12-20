"""What to tip in Kicktipp: real-score probabilities from the xG-Elo difference.

xG-Elo rates teams by their rounded xG, but Kicktipp scores real goals. So the
score distribution here is a separate histogram of *real* results over the
pre-match Elo difference dr (same local-linear kernel as the xG histogram),
with its goal level moved to the recent seasons' level: goals per game have risen
in the Bundesliga, and a histogram of older seasons over-rates 1:0 against 2:1.

Points: Kicktipp's default rule, exact result 4, right goal difference 3 (not for
draws), right tendency 2 (configurable: XGELO_KICKTIPP="4,3,2").

The recommendation is the favourite's 2:1 (1:2 away): a walk-forward backtest on
this database (see backtest, shown on /kicktipp) finds no score choice that beats
it; the points come from the tendency. The expected points of every tip are shown
next to it, so a different rule or taste can be weighed.
"""

import math
from collections import defaultdict

from . import config, model

TIPS = [(h, a) for h in range(5) for a in range(5)]
RECENT_GAMES = 306            # goal level: the last season's worth of games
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


class Predictor:
    """Real-score distribution for an Elo difference."""

    def __init__(self, samples: list[tuple[float, int, int]], level_games: list[tuple[int, int]]):
        self.hist = model.Histogram.build(samples)
        mean_all = sum(h + a for _, h, a in samples) / len(samples) if samples else 0.0
        mean_now = sum(h + a for h, a in level_games) / len(level_games) if level_games else 0.0
        self.level = mean_now / mean_all if mean_all and mean_now else 1.0

    def distribution(self, dr: float) -> list[float]:
        P = self.hist.distribution(dr)
        if abs(self.level - 1.0) < 1e-9:
            return P
        return model.tilted_distribution(P, self.hist.exp_total(dr) * self.level)


def expected_points(P: list[float]) -> dict[tuple[int, int], float]:
    return {t: sum(p * points(t, r) for r, p in zip(model.CELLS, P)) for t in TIPS}


def favourite_tip(e_home: float) -> tuple[int, int]:
    return (2, 1) if e_home >= 0.5 else (1, 2)


def advise(pred: Predictor, dr: float, e_home: float) -> dict:
    P = pred.distribution(dr)
    ev = expected_points(P)
    tip = favourite_tip(e_home)
    p_home = sum(p for (h, a), p in zip(model.CELLS, P) if h > a)
    p_draw = sum(p for (h, a), p in zip(model.CELLS, P) if h == a)
    p_away = max(0.0, 1.0 - p_home - p_draw)
    best = max(ev, key=ev.get)
    others = sorted((t for t in ev if t != tip), key=lambda t: -ev[t])[:4]
    return {"tip": list(tip), "ev": ev[tip], "p_tendency": p_home if tip[0] > tip[1] else p_away,
            "p_home": p_home, "p_draw": p_draw, "p_away": p_away,
            "best": list(best), "best_ev": ev[best],
            "alternatives": [[t[0], t[1], ev[t]] for t in others]}


def _rows_before(rows, season):
    return [r for r in rows if r[0] < season]


def predictor_for(rows: list[tuple]) -> Predictor:
    """rows: (season, dr, goals_home, goals_away, e_home) of rated games, in time order."""
    return Predictor([(r[1], r[2], r[3]) for r in rows], [(r[2], r[3]) for r in rows[-RECENT_GAMES:]])


def backtest(rows: list[tuple]) -> dict | None:
    """Walk-forward: every season from BACKTEST_FROM is tipped with a model of the
    seasons before it only. Points per game of four strategies, per season and
    overall, with the 95 % interval of the difference to the favourite's 2:1."""
    seasons = sorted({r[0] for r in rows if r[0] >= BACKTEST_FROM})
    if not seasons:
        return None
    names = ("favourite", "expected", "likely", "home")
    total, per = defaultdict(float), defaultdict(lambda: defaultdict(float))
    games, diffs = defaultdict(int), defaultdict(list)
    for season in seasons:
        past = _rows_before(rows, season)
        if len(past) < 300:
            continue
        pred = predictor_for(past)
        for s, dr, gh, ga, e_home in (r for r in rows if r[0] == season):
            P = pred.distribution(dr)
            ev = expected_points(P)
            tips = {"favourite": favourite_tip(e_home), "expected": max(ev, key=ev.get),
                    "likely": model.CELLS[max(range(len(P)), key=P.__getitem__)], "home": (2, 1)}
            fav = points(tips["favourite"], (gh, ga))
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
            "vs_favourite": {n: ci(diffs[n]) for n in names if n != "favourite"},
            "seasons": [{"season": s, "games": games[s], **{n: per[n][s] / games[s] for n in names}}
                        for s in sorted(games)]}


def compute(conn) -> dict:
    """Advice for every open game and the backtest, stored by engine.compute."""
    rows = [tuple(r) for r in conn.execute(
        "SELECT m.season, c.dr, m.goals_home, m.goals_away, c.e_home FROM matches m "
        "JOIN match_calc c ON c.match_id = m.id WHERE m.is_result = 1 AND m.goals_home IS NOT NULL "
        "AND m.goals_away IS NOT NULL AND c.dr IS NOT NULL ORDER BY m.kickoff, m.id")]
    if len(rows) < 50:
        return {}
    pred = predictor_for(rows)
    advice = {}
    for mid, dr, e_home in conn.execute(
            "SELECT m.id, c.dr, c.e_home FROM matches m JOIN match_calc c ON c.match_id = m.id "
            "WHERE m.is_result = 0 AND m.goals_home IS NULL AND c.dr IS NOT NULL"):
        advice[mid] = advise(pred, dr, e_home)
    return {"advice": advice, "level": pred.level, "games": len(rows), "backtest": backtest(rows),
            "rule": list(rule())}
