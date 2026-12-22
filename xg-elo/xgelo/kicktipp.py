"""What to tip in Kicktipp, from xG-Elo's own probabilities.

Two histograms over the pre-match Elo difference dr, both tilted to the clubs' tilt:

* xG results (the site's, model.predict, the full 7x7 distribution behind the 5x5
  grids). The tip is the win tip with the most expected Kicktipp points in it. Draws
  are never tipped (the owner's choice since 2026-12-22): rounded xG end level far more
  often than real games, and leaving the draws out scored 21 +- 12 points a season more
  since 2016/17 (research/ERGEBNISSE.md; shown on /kicktipp).
* real scores of the same games. The probabilities and expected points shown next to
  the tip come from it, so they are what the tip really brings on average.

Points: Kicktipp's default rule, exact result 4, right goal difference 3 (not for
draws), right tendency 2 (configurable: XGELO_KICKTIPP="4,3,2").
"""

import math
from collections import defaultdict

from . import config, model

TIPS = [(h, a) for h in range(5) for a in range(5)]
WIN_TIPS = [t for t in TIPS if t[0] != t[1]]
BACKTEST_FROM = config.DISPLAY_FROM_SEASON
RECOMMENDED = "without_draws"           # the strategy the page follows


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


def advise(P: list[float], real: list[float] | None = None) -> dict:
    """The win tip with the most expected points in P; everything shown with it comes
    from `real`, the probabilities of real scores (P itself where it already is one)."""
    choose = expected_points(P)
    ev = expected_points(real) if real else choose
    p_home, p_draw, p_away = _outcomes(real or P)
    tip = max(WIN_TIPS, key=choose.get)
    fav = favourite_tip(p_home, p_away)
    others = sorted((t for t in ev if t != tip), key=lambda t: -ev[t])[:4]
    return {"tip": list(tip), "ev": ev[tip], "p_tendency": p_home if tip[0] > tip[1] else p_away,
            "p_home": p_home, "p_draw": p_draw, "p_away": p_away,
            "favourite": list(fav), "favourite_ev": ev[fav],
            "alternatives": [[t[0], t[1], ev[t]] for t in others]}


def backtest(rows: list[tuple]) -> dict | None:
    """Walk-forward: every season from BACKTEST_FROM is tipped with histograms (xG
    results, real scores) of the seasons before it only (and the clubs' tilt before the game).
    rows: (season, dr, tilt_home, tilt_away, xr_home, xr_away, goals_home, goals_away)
    of rated games in time order. Tips are scored against the real goals."""
    seasons = sorted({r[0] for r in rows if r[0] >= BACKTEST_FROM})
    names = ("without_draws", "favourite", "real", "expected", "likely", "home")
    total, per = defaultdict(float), defaultdict(lambda: defaultdict(float))
    games, diffs = defaultdict(int), defaultdict(list)
    promised = 0.0                     # expected points of the recommended tip, on real scores
    for season in seasons:
        past = [r for r in rows if r[0] < season]
        if len(past) < 300:
            continue
        hist = model.Histogram.build([(r[1], r[4], r[5]) for r in past])
        hist_real = model.Histogram.build([(r[1], r[6], r[7]) for r in past])
        for s, dr, th, ta, _xh, _xa, gh, ga in (r for r in rows if r[0] == season):
            P = distribution(hist, dr, th, ta)
            ev = expected_points(P)
            ev_real = expected_points(distribution(hist_real, dr, th, ta))
            p_home, _p_draw, p_away = _outcomes(P)
            tips = {"favourite": favourite_tip(p_home, p_away), "expected": max(ev, key=ev.get),
                    "without_draws": max(WIN_TIPS, key=ev.get), "real": max(ev_real, key=ev_real.get),
                    "likely": model.CELLS[max(range(len(P)), key=P.__getitem__)], "home": (2, 1)}
            base = points(tips[RECOMMENDED], (gh, ga))
            promised += ev_real[tips[RECOMMENDED]]
            for n in names:
                p = points(tips[n], (gh, ga))
                total[n] += p
                per[n][season] += p
                diffs[n].append(p - base)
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
            "promised": promised / n_all, "recommended": RECOMMENDED,
            "vs_recommended": {n: ci(diffs[n]) for n in names if n != RECOMMENDED},
            "seasons": [{"season": s, "games": games[s], **{n: per[n][s] / games[s] for n in names}}
                        for s in sorted(games)]}


# --- bookmaker odds ---------------------------------------------------------------
def _poisson(lam: float, k: int) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def _bisect(f, target: float, lo: float, hi: float) -> float:
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f(mid) < target else (lo, mid)
    return (lo + hi) / 2


def market_distribution(p_home: float, p_draw: float, p_away: float, p_over: float | None) -> list[float]:
    """Score probabilities (0..6) from the market: Poisson goals whose total matches
    P(over 2.5) (2.75 goals without it) and whose home share matches P(home) - P(away);
    then every outcome class is scaled to the market's 1X2 exactly."""
    if p_over is not None and 0.02 < p_over < 0.98:
        total = _bisect(lambda t: 1 - sum(_poisson(t, k) for k in range(3)), p_over, 0.2, 8.0)
    else:
        total = 2.75

    def cells(share):
        lh, la = total * share, total * (1 - share)
        return [_poisson(lh, h) * _poisson(la, a) for h, a in model.CELLS]

    def lead(share):
        P = cells(share)
        return sum(p for (h, a), p in zip(model.CELLS, P) if h > a) - sum(p for (h, a), p in zip(model.CELLS, P) if h < a)
    P = cells(_bisect(lead, p_home - p_away, 0.02, 0.98))
    sign = lambda h, a: (h > a) - (h < a)
    mass = {1: 0.0, 0: 0.0, -1: 0.0}
    for (h, a), p in zip(model.CELLS, P):
        mass[sign(h, a)] += p
    want = {1: p_home, 0: p_draw, -1: p_away}
    return [p * want[sign(h, a)] / mass[sign(h, a)] if mass[sign(h, a)] else 0.0 for (h, a), p in zip(model.CELLS, P)]


def market_advice(conn, match_id: str) -> dict | None:
    """Tip from the stored odds reading closest to ODDS_HOURS_BEFORE kickoff."""
    from .sources import odds
    r = odds.reading(conn, match_id, config.ODDS_HOURS_BEFORE)
    if r is None:
        return None
    a = advise(market_distribution(r["p_home"], r["p_draw"], r["p_away"], r["p_over"]))
    return {"tip": a["tip"], "ev": a["ev"], "p_home": r["p_home"], "p_draw": r["p_draw"], "p_away": r["p_away"],
            "p_over": r["p_over"], "taken_at": r["taken_at"], "source": r["source"]}


FRESH_HOURS = 3                # a reading this close to kickoff counts as "at kickoff"


def final_tip(advice: dict, kickoff: str) -> tuple[list[int], str]:
    """The tip to enter, and where it comes from: the market's once its odds are from the
    last hours before kickoff (the best forecast there is), before that xG-Elo's own.
    Earlier odds were no better than xG-Elo (research/ERGEBNISSE.md)."""
    from datetime import datetime, timedelta
    market = advice.get("market")
    if market:
        parse = lambda t: datetime.strptime(t[:19], "%Y-%m-%d %H:%M:%S")
        if parse(kickoff) - parse(market["taken_at"]) <= timedelta(hours=FRESH_HOURS):
            return market["tip"], "market"
    return advice["tip"], "xg"


def record_tips(conn, now=None) -> int:
    """Write down the tips of the games not yet kicked off; the entry of a game that has
    started stays as it was. The honest record behind /kicktipp: no tip made afterwards."""
    from datetime import datetime, timezone
    from . import db
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")
    advice = (db.get_meta(conn, "kicktipp") or {}).get("advice") or {}
    text = lambda t: f"{t[0]}:{t[1]}"
    rows = []
    for mid, season, kickoff, home, away in conn.execute(
            "SELECT id, season, kickoff, home, away FROM matches WHERE goals_home IS NULL AND is_result = 0 "
            "AND kickoff > ?", (stamp,)):
        if mid in advice:
            a = advice[mid]
            tip, source = final_tip(a, kickoff)
            market = text(a["market"]["tip"]) if a.get("market") else None
            rows.append((season, home, away, stamp, text(a["tip"]), market, text(tip), source))
    with db.transaction(conn):
        conn.executemany("INSERT OR REPLACE INTO tip_log VALUES(?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def record(conn, season: int) -> dict | None:
    """Points of the recorded tips in the games played since. `market` counts on the games
    with odds only, `xg_same` is xG-Elo on exactly those."""
    import sqlite3
    try:
        rows = conn.execute(
            "SELECT m.kickoff, m.home, m.away, m.goals_home, m.goals_away, t.xg, t.market, t.final, t.source FROM tip_log t "
            "JOIN matches m ON m.season = t.season AND m.home = t.home AND m.away = t.away WHERE t.season = ? "
            "AND m.goals_home IS NOT NULL AND m.goals_away IS NOT NULL ORDER BY m.kickoff, m.home", (season,)).fetchall()
    except sqlite3.OperationalError:          # database from before the log
        return None
    if not rows:
        return None
    out = {"games": len(rows), "final": 0, "xg": 0, "market": 0, "xg_same": 0, "market_games": 0, "fresh": 0, "list": []}
    for r in rows:
        res = (r["goals_home"], r["goals_away"])
        pts = {k: points(tuple(map(int, r[k].split(":"))), res) for k in ("final", "xg", "market") if r[k]}
        out["final"] += pts["final"]
        out["xg"] += pts["xg"]
        if "market" in pts:
            out["market"] += pts["market"]
            out["xg_same"] += pts["xg"]
            out["market_games"] += 1
        out["fresh"] += r["source"] == "market"
        out["list"].append({**dict(r), "points": pts})
    return out


# --- models side by side ------------------------------------------------------------
STRATEGIES = ("expected", "without_draws", "favourite")
BLEND = 0.2                    # share of xG-Elo in the blend with the early market


def _tips(P: list[float]) -> dict:
    ev = expected_points(P)
    p_home, p_draw, p_away = _outcomes(P)
    return {"expected": max(ev, key=ev.get), "without_draws": max(WIN_TIPS, key=ev.get),
            "favourite": favourite_tip(p_home, p_away), "p": (p_home, p_draw, p_away)}


def _result_elo_rows(conn) -> dict:
    """The ClubElo method: the same engine with the real score as result. Pre-match
    state of every played game: {id: (season, dr, tilt_home, tilt_away, goals)}."""
    from dataclasses import replace
    from . import engine, promotions, startvalues
    goals = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT id, goals_home, goals_away FROM matches WHERE goals_home IS NOT NULL")}
    games = [replace(g, xg_home=float(goals[g.id][0]), xg_away=float(goals[g.id][1]))
             if g.is_result and g.id in goals else g for g in engine.load_games(conn)]
    games = [g for g in games if not g.is_result or g.id in goals]
    seasons = sorted({g.season for g in games})
    members = {s: set() for s in seasons}
    for g in games:
        members[g.season].update((g.home, g.away))
    transitions = promotions.resolve(conn, seasons, members, lambda m: None)
    start, notes = startvalues.start_ratings(seasons[0], members[seasons[0]])
    hist = model.Histogram.default()
    sim = None
    for _ in range(4):
        sim = engine.simulate(games, seasons, members, transitions, hist, predict=False,
                              start=start or None, start_notes=notes)
        hist = model.Histogram.build(sim.samples)
    season_of = {g.id: g.season for g in games}
    return {c["match_id"]: (season_of[c["match_id"]], c["dr"], c["tilt_home"], c["tilt_away"],
                            (c["xr_home"], c["xr_away"])) for c in sim.calcs if "xr_home" in c}


def compare_models(conn, rows_xg: list[tuple]) -> dict | None:
    """xG-Elo, the ClubElo method, the market days before and at kickoff, and a blend,
    on the same games: every game with both kinds of odds from BACKTEST_FROM on. Each
    model tips a season knowing only the seasons before it; scored with real goals."""
    from . import evaluate
    odds = defaultdict(dict)
    for mid, kind, ph, pd, pa, po in conn.execute(
            "SELECT match_id, kind, p_home, p_draw, p_away, p_over FROM odds WHERE kind IN ('vorab', 'schluss')"):
        odds[mid][kind] = (ph, pd, pa, po)
    if not odds:
        return None
    ids = {r[0]: r for r in rows_xg}            # (id, season, dr, th, ta, xr_h, xr_a, gh, ga)
    games = [r for r in rows_xg if r[1] >= BACKTEST_FROM and len(odds.get(r[0], {})) == 2]
    if not games:
        return None
    result_elo = _result_elo_rows(conn)
    names = ("xg", "clubelo", "market_early", "market_close", "blend")
    pts = {n: defaultdict(float) for n in names}
    per_season = {n: defaultdict(lambda: defaultdict(float)) for n in names}
    quality = {n: [0.0, 0] for n in names}
    seasons_n = defaultdict(int)
    hist_xg, hist_ce = {}, {}
    for season in sorted({r[1] for r in games}):
        hist_xg[season] = model.Histogram.build([(r[2], r[5], r[6]) for r in rows_xg if r[1] < season])
        hist_ce[season] = model.Histogram.build([(v[1], *v[4]) for v in result_elo.values() if v[0] < season])
    for mid, season, dr, th, ta, _xh, _xa, gh, ga in games:
        res = (gh, ga)
        outcome = evaluate.tendency(gh, ga)
        p_xg = distribution(hist_xg[season], dr, th, ta)
        ce = result_elo.get(mid)
        p_ce = distribution(hist_ce[season], ce[1], ce[2], ce[3]) if ce else p_xg
        p_early = market_distribution(*odds[mid]["vorab"])
        p_close = market_distribution(*odds[mid]["schluss"])
        p_blend = [(1 - BLEND) * a + BLEND * b for a, b in zip(p_early, p_xg)]
        seasons_n[season] += 1
        for n, P in (("xg", p_xg), ("clubelo", p_ce), ("market_early", p_early), ("market_close", p_close),
                     ("blend", p_blend)):
            t = _tips(P)
            for s in STRATEGIES:
                v = points(t[s], res)
                pts[n][s] += v
                per_season[n][s][season] += v
            quality[n][0] += evaluate.rps(t["p"], outcome)
            quality[n][1] += max(range(3), key=t["p"].__getitem__) == outcome
    total = sum(seasons_n.values())
    return {"games": total, "seasons": sorted(seasons_n), "blend": BLEND,
            "models": {n: {"rps": quality[n][0] / total, "hit": quality[n][1] / total,
                           "points": {s: pts[n][s] / total for s in STRATEGIES},
                           "per_season": {s: {str(k): v / seasons_n[k] for k, v in per_season[n][s].items()}
                                          for s in STRATEGIES}} for n in names}}


def refresh_market(conn) -> int:
    """Market tips from the odds readings stored since the last computation; nothing
    else on /kicktipp depends on them. Returns the number of games with a market tip."""
    from . import db
    data = db.get_meta(conn, "kicktipp")
    if not data:
        return 0
    n = 0
    for mid, a in data["advice"].items():
        market = market_advice(conn, mid)
        a.pop("market", None)
        if market:
            a["market"] = market
            n += 1
    with db.transaction(conn):
        db.set_meta(conn, "kicktipp", data)
    return n


def compute(conn, hist: model.Histogram) -> dict:
    """Advice for every open game (with the histogram of the ratings just computed),
    the backtest and the comparison of the models; stored by engine.compute."""
    full = [tuple(r) for r in conn.execute(
        "SELECT m.id, m.season, c.dr, c.tilt_home, c.tilt_away, c.xr_home, c.xr_away, m.goals_home, m.goals_away "
        "FROM matches m JOIN match_calc c ON c.match_id = m.id WHERE m.is_result = 1 AND m.goals_home IS NOT NULL "
        "AND m.goals_away IS NOT NULL AND c.dr IS NOT NULL ORDER BY m.kickoff, m.id")]
    hist_real = model.Histogram.build([(r[2], r[7], r[8]) for r in full])
    advice = {}
    for mid, dr, th, ta in conn.execute(
            "SELECT m.id, c.dr, c.tilt_home, c.tilt_away FROM matches m JOIN match_calc c ON c.match_id = m.id "
            "WHERE m.is_result = 0 AND m.goals_home IS NULL AND c.dr IS NOT NULL"):
        advice[mid] = advise(distribution(hist, dr, th, ta), distribution(hist_real, dr, th, ta))
        market = market_advice(conn, mid)
        if market:
            advice[mid]["market"] = market
    rows = [r[1:] for r in full]
    try:
        models = compare_models(conn, full)
    except Exception as exc:   # the comparison is an extra: the advice still counts, the error shows
        models = {"error": f"{type(exc).__name__}: {exc}"}
    return {"advice": advice, "backtest": backtest(rows), "models": models, "rule": list(rule()), "basis": "goals"}
