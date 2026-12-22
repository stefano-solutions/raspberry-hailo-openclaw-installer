"""Can the parameters of xG-Elo be tuned for better tips? Walk-forward study.

    cd xg-elo && nice python3 research/tuning.py --db ../data/xgelo.sqlite

Reads the database only, needs numpy. A fast copy of the site's engine (checked against
the original at every start) with every constant open. Protocol as in backtest.py: ratings
know only earlier games, both histograms are rebuilt before every season from the seasons
before it. Parameters are chosen on DEV (2016/17-2020/21) by the log loss of the real 1X2
results, never by points and never on TEST (2021/22-2025/26).

Measures: `ll` log loss of the real results, `mk` cross-entropy to the closing odds (the
same thing with far less noise: the odds stand in for the unknown true chances), points a
season for the site's tip (win tip with the most expected points in the xG histogram),
`ev` the points this tip would bring on average if the closing odds were the true chances.
"""

import argparse
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backtest import DEV, RUNNING, TEST, Data, site_elo  # noqa: E402
from xgelo import config, engine, kicktipp, model, promotions, startvalues  # noqa: E402

CELLS = np.array(model.CELLS)
CH, CA = CELLS[:, 0], CELLS[:, 1]
CD, CT, N = CH - CA, CH + CA, model.N
MIRROR = CA * N + CH
SIGN = np.sign(CD)
GRID = np.array(model.Histogram._grid())
WIN_TIPS = kicktipp.WIN_TIPS
PTS = np.array([[kicktipp.points(t, (h, a), (4, 3, 2)) for h, a in model.CELLS] for t in WIN_TIPS], float)

BASE = {
    "k": 20.0,          # K factor
    "margin": 0.5,      # exponent of the goal margin (0.5 = square root, 0 = margin ignored)
    "keep": 1.0,        # share of the distance to the league mean kept over the summer
    "early": 1.0,       # factor on K in a club's first 8 games of a season
    "promo": 0.0,       # Elo added to the rating a promoted club inherits
    "hfa_rate": 0.075,  # daily adjustment of the home advantage
    "tilt": 0.02,       # learning rate of the tilt
    "goals": 0.0,       # share of the rating change taken from the real score
    "soft": 0.0,        # share taken from the unrounded xG (Poisson win share)
    "bw": 50.0,         # histogram: kernel width, least games in the window, pseudo-games
    "neff": 300.0,
    "prior": 5.0,
}


# --- histogram -----------------------------------------------------------------------
class Hist:
    def __init__(self, dists, margin):
        self.P = dists
        self.total = dists @ CT
        w, l = SIGN > 0, SIGN < 0
        m = np.abs(CD).astype(float) ** margin
        pw, pl = dists[:, w].sum(1), dists[:, l].sum(1)
        self.sw = np.where(pw > 0, dists[:, w] @ m[w] / np.maximum(pw, 1e-300), 1.0)
        self.sl = np.where(pl > 0, dists[:, l] @ m[l] / np.maximum(pl, 1e-300), 1.0)

    @staticmethod
    def pos(dr):
        x = (min(max(dr, GRID[0]), GRID[-1]) - GRID[0]) / config.HIST_GRID_STEP
        i = min(int(x), len(GRID) - 2)
        return i, x - i

    def dist(self, dr):
        x = (np.clip(dr, GRID[0], GRID[-1]) - GRID[0]) / config.HIST_GRID_STEP
        i = np.minimum(x.astype(int), len(GRID) - 2)
        f = (x - i)[:, None]
        return (1 - f) * self.P[i] + f * self.P[i + 1]


def build(dr, cell, p):
    """model.Histogram.build in matrix form."""
    step = config.HIST_GRID_STEP
    lo = -200
    T = np.zeros((401, len(CELLS)))
    c = np.round(dr / step).astype(int)
    np.add.at(T, (np.clip(c, -200, 200) - lo, cell), 1.0)
    np.add.at(T, (np.clip(np.round(-dr / step).astype(int), -200, 200) - lo, MIRROR[cell]), 1.0)
    n = T.sum(1)
    use = n > 0
    centre, T, n = (np.arange(401) + lo)[use] * float(step), T[use], n[use]
    prior = T.sum(0) / T.sum()
    U = centre[None, :] - GRID[:, None]
    neff = lambda W: (W @ n) ** 2 / np.maximum((W * W) @ n, 1e-300)
    ok = neff(np.exp(-0.5 * (U / p["bw"]) ** 2)) >= config.HIST_SUPPORT_N
    a = b = len(GRID) // 2
    while a > 0 and ok[a - 1]:
        a -= 1
    while b < len(GRID) - 1 and ok[b + 1]:
        b += 1
    U = U[a:b + 1]
    bw = np.full(len(U), float(p["bw"]))
    while True:
        W = np.exp(-0.5 * (U / bw[:, None]) ** 2)
        small = (neff(W) < p["neff"]) & (bw <= 2000)
        if not small.any():
            break
        bw[small] *= 1.25
    W[W < 1e-12] = 0
    Wn = W * n
    S0, S1, S2 = p["prior"] + Wn.sum(1), (Wn * U).sum(1), (Wn * U * U).sum(1)
    T0, T1 = p["prior"] * prior + W @ T, (W * U) @ T
    est = np.maximum((S2[:, None] * T0 - S1[:, None] * T1) / (S0 * S2 - S1 * S1)[:, None], 0)
    est /= est.sum(1, keepdims=True)
    return np.vstack([np.repeat(est[:1], a, 0), est, np.repeat(est[-1:], len(GRID) - 1 - b, 0)])


DEFAULT = np.array(model.Histogram.default().dists)


def tilt_to(P, target):
    """model.tilted_distribution for many games at once (bisection on log theta)."""
    lo, hi = np.full(len(P), -3.0), np.full(len(P), 3.0)
    diffs = [np.flatnonzero(CD == d) for d in np.unique(CD)]
    mass = [P[:, i].sum(1, keepdims=True) for i in diffs]
    for _ in range(32):
        x = (lo + hi) / 2
        Q = P * np.exp(np.outer(x, CT))
        for i, m in zip(diffs, mass):
            Q[:, i] *= m / np.maximum(Q[:, i].sum(1, keepdims=True), 1e-300)
        low = Q @ CT < target
        lo, hi = np.where(low, x, lo), np.where(low, hi, x)
    return Q


# --- the engine ----------------------------------------------------------------------
class Setup:
    """Everything that does not depend on the parameters."""

    def __init__(self, path):
        self.d = d = Data(path)
        games = {g.id: g for g in engine.load_games(d.conn)}
        seasons = sorted({g.season for g in games.values()})
        members = {s: set() for s in seasons}
        for g in games.values():
            members[g.season].update((g.home, g.away))
        ix = {t: i for i, t in enumerate(d.teams)}
        for t in sorted(set().union(*members.values())):
            ix.setdefault(t, len(ix))
        trans = promotions.resolve(d.conn, seasons, members, lambda m: None)
        start, _ = startvalues.start_ratings(seasons[0], members[seasons[0]])
        self.start = np.full(len(ix), config.START_ELO)
        for t, v in start.items():
            self.start[ix[t]] = v
        self.trans = {s: [(ix[t.promoted], ix[t.relegated] if t.relegated else None) for t in trans.get(s, [])]
                      for s in seasons}
        self.members = {s: np.array([ix[t] for t in sorted(m)]) for s, m in members.items()}
        r = np.floor(d.xg + 0.5).astype(int)
        self.r = r
        self.cx = np.minimum(r[:, 0], 6) * N + np.minimum(r[:, 1], 6)
        g = d.goals.astype(int)
        self.g = g
        self.cg = np.minimum(g[:, 0], 6) * N + np.minimum(g[:, 1], 6)
        k = np.arange(12)
        fact = np.array([math.factorial(i) for i in k], float)
        ph, pa = (np.exp(-d.xg[:, [i]]) * d.xg[:, [i]] ** k / fact for i in (0, 1))
        J = ph[:, :, None] * pa[:, None, :]
        self.soft = np.tril(J, -1).sum((1, 2)) + np.trace(J, axis1=1, axis2=2) / 2
        self.seasons = [s for s in seasons if (d.season == s).any()]
        self.close = d.odds["schluss"][:, :3]
        self.week = (d.day + 3) // 7
        M = np.full((d.n, len(CELLS)), np.nan)      # score chances from the closing odds
        for i in np.flatnonzero((d.season >= DEV[0]) & ~np.isnan(self.close[:, 0])):
            po = d.odds["schluss"][i, 3]
            M[i] = kicktipp.market_distribution(*self.close[i], None if np.isnan(po) else po)
        self.ev = M @ PTS.T                         # expected points of every tip


def simulate(S, p):
    """Pre-match dr and tilts of every game; histograms as in engine.simulate(refit=True)."""
    d = S.d
    elo, tilt = S.start.copy(), np.ones(len(S.start))
    hfa, dr = config.HFA_START, np.zeros(d.n)
    th, ta = np.ones(d.n), np.ones(d.n)
    hx = hg = Hist(DEFAULT, p["margin"])
    hists = {}
    mg, k0, ws, wg = p["margin"], p["k"], p["soft"], p["goals"]
    for s in S.seasons:
        idx = np.flatnonzero(d.season == s)
        if s != S.seasons[0]:
            past = np.arange(idx[0])
            hx = Hist(build(dr[past], S.cx[past], p), mg)
            hg = Hist(build(dr[past], S.cg[past], p), mg)
            old = elo.copy()
            gone = [r for _, r in S.trans[s] if r is not None]
            for up, down in S.trans[s]:
                elo[up] = (old[down] if down is not None else old[gone].mean()) + p["promo"]
                tilt[up] = 1.0
            if p["keep"] != 1:
                m = S.members[s]
                elo[m] = elo[m].mean() + p["keep"] * (elo[m] - elo[m].mean())
        hists[s] = (hx, hg)
        n_played = np.zeros(len(elo), int)
        day, day_sum = None, 0.0
        for i in idx:
            if d.day[i] != day:
                hfa += day_sum * p["hfa_rate"]
                day, day_sum = d.day[i], 0.0
            h, a = d.h[i], d.a[i]
            x = elo[h] - elo[a] + hfa
            dr[i], th[i], ta[i] = x, tilt[h], tilt[a]
            e = 1 / (10 ** (-x / 400) + 1)
            j, f = Hist.pos(x)

            def change(r, H):
                m = r[0] - r[1]
                if m == 0:
                    return 0.5 - e
                t = H.sw if m > 0 else H.sl
                return ((m > 0) - e) * abs(m) ** mg / ((1 - f) * t[j] + f * t[j + 1])
            step = (1 - ws - wg) * change(S.r[i], hx)
            if ws:
                step += ws * (S.soft[i] - e)
            if wg:
                step += wg * change(S.g[i], hg)
            kh = k0 * (p["early"] if n_played[h] < 8 else 1)
            ka = k0 * (p["early"] if n_played[a] < 8 else 1)
            elo[h] += kh * step
            elo[a] -= ka * step
            n_played[h] += 1
            n_played[a] += 1
            day_sum += (kh + ka) / 2 * step
            total, exp = S.r[i].sum(), (1 - f) * hx.total[j] + f * hx.total[j + 1]
            tilt[h], tilt[a] = ((1 - p["tilt"]) * th[i] + p["tilt"] * total / ta[i] / exp,
                                (1 - p["tilt"]) * ta[i] + p["tilt"] * total / th[i] / exp)
        hfa += day_sum * p["hfa_rate"]
    return dr, th, ta, hists


def forecast(S, p):
    """xG-result and real-score distributions of every game from 2016/17 on."""
    d = S.d
    dr, th, ta, hists = simulate(S, p)
    X, R = np.full((d.n, len(CELLS)), np.nan), np.full((d.n, len(CELLS)), np.nan)
    for s in S.seasons:
        if s < DEV[0]:
            continue
        i = d.season == s
        for out, H in ((X, hists[s][0]), (R, hists[s][1])):
            P = H.dist(dr[i])
            out[i] = tilt_to(P, (P @ CT) * th[i] * ta[i])
    return dr, X, R


def outcome(P):
    q = np.stack([P[:, SIGN > 0].sum(1), P[:, SIGN == 0].sum(1), P[:, SIGN < 0].sum(1)], 1)
    return np.clip(q, 1e-6, 1)


def tip_points(S, P):
    return PTS[(P @ PTS.T).argmax(1), S.cg]


def measure(S, p):
    _, X, R = forecast(S, p)
    q = outcome(R)
    lq = np.log(q)
    ok = ~np.isnan(S.close[:, 0])
    cum, real = q.cumsum(1)[:, :2], np.stack([S.d.out <= 0, S.d.out <= 1], 1)
    return {"ll": -lq[np.arange(S.d.n), S.d.out], "mk": np.where(ok, -(S.close * lq).sum(1), np.nan),
            "rps": ((cum - real) ** 2).sum(1) / 2, "pts": tip_points(S, X), "pts_real": tip_points(S, R),
            "ev": S.ev[np.arange(S.d.n), (X @ PTS.T).argmax(1)]}


def brief(S, m):
    out = {}
    for name, seasons in (("dev", DEV), ("test", TEST)):
        i = np.isin(S.d.season, list(seasons))
        out[name] = {k: float(np.nanmean(v[i])) for k, v in m.items()}
    return out


_S = None


def _init(path):
    global _S
    _S = Setup(path)


def _job(p):
    m = measure(_S, p)
    out = brief(_S, m)
    out["season"] = {s: {k: float(np.nanmean(v[_S.d.season == s])) for k, v in m.items()}
                     for s in (*DEV, *TEST, RUNNING)}
    return out


def check(S):
    """The copy must reproduce the original engine."""
    ref = site_elo(S.d, False)
    dr, th, ta, _ = simulate(S, BASE)
    err = max(np.abs(dr - ref["dr"]).max(), np.abs(th - ref["th"]).max() * 100, np.abs(ta - ref["ta"]).max() * 100)
    assert err < 1e-6, f"copy differs from the engine by {err}"
    return err


SWEEP = {
    "k": [8, 12, 16, 24, 28, 34, 40], "margin": [0, .25, .75, 1.0], "keep": [.7, .8, .9, .95],
    "early": [.75, 1.25, 1.5, 2.0], "promo": [-60, -30, 30, 60], "hfa_rate": [0, .03, .15, .3],
    "tilt": [0, .01, .04, .07], "goals": [.15, .3, .5, .75, 1.0], "soft": [.25, .5, .75, 1.0],
    "bw": [30, 80, 120, 200], "neff": [150, 600, 1200, 2500], "prior": [0, 20, 80],
}


def table(rows, base):
    print(f"{'Einstellung':52}{'DEV ll':>9}{'mk':>9}{'Pkt':>7}   |{'TEST ll':>9}{'mk':>9}{'rps':>9}{'Pkt':>7}")
    for name, r in rows:
        a, b, c, e = r["dev"], r["test"], base["dev"], base["test"]
        print(f"{name:52}{(a['ll'] - c['ll']) * 1e3:+9.2f}{(a['mk'] - c['mk']) * 1e3:+9.2f}{(a['pts'] - c['pts']) * 306:+7.1f}   |"
              f"{(b['ll'] - e['ll']) * 1e3:+9.2f}{(b['mk'] - e['mk']) * 1e3:+9.2f}{(b['rps'] - e['rps']) * 1e3:+9.2f}"
              f"{(b['pts'] - e['pts']) * 306:+7.1f}", flush=True)


def label(p):
    return " ".join(f"{k}={v:g}" for k, v in p.items() if v != BASE[k]) or "heute"


def sweep(pool):
    ps = [BASE] + [{**BASE, k: v} for k, vs in SWEEP.items() for v in vs]
    res = list(pool.map(_job, ps))
    print("\nEin Parameter verändert (Differenz zu heute; ll, mk, rps in Tausendsteln, kleiner = besser; Punkte je Saison)")
    table([(label(p), r) for p, r in zip(ps, res)], res[0])
    return res[0]


RANGES = {"k": (12, 45), "margin": (0, 1.2), "keep": (.75, 1), "early": (.8, 2.2), "promo": (-40, 70),
          "hfa_rate": (0, .3), "goals": (0, .7), "soft": (0, .8), "bw": (30, 220), "neff": (150, 1500),
          "prior": (0, 12)}


def draw(rng):
    p = dict(BASE)
    for k, (lo, hi) in RANGES.items():
        if rng.random() < .6:
            p[k] = float(rng.uniform(lo, hi))
    if p["goals"] + p["soft"] > 1:
        p["soft"] = 1 - p["goals"]
    return p


def near(p, rng):
    q = dict(p)
    for k, (lo, hi) in RANGES.items():
        if rng.random() < .35:
            q[k] = float(np.clip(q[k] + rng.normal(0, (hi - lo) * .12), lo, hi))
    if q["goals"] + q["soft"] > 1:
        q["soft"] = 1 - q["goals"]
    return q


def search(pool, n, seed=7):
    """Random search over all parameters, then around the best on DEV."""
    rng = np.random.default_rng(seed)
    ps = [BASE] + [draw(rng) for _ in range(n)]
    res = list(pool.map(_job, ps, chunksize=8))
    for _ in range(3):
        best = sorted(range(len(ps)), key=lambda i: res[i]["dev"]["ll"])[:10]
        more = [near(ps[i], rng) for i in best for _ in range(n // 60)]
        ps += more
        res += list(pool.map(_job, more, chunksize=8))
    return ps, res


def ci(S, x, seasons, seed=1):
    """Mean difference with a 95 % range, whole match weeks resampled."""
    i = np.isin(S.d.season, list(seasons)) & ~np.isnan(x)
    _, inv = np.unique(S.week[i], return_inverse=True)
    n, t = np.bincount(inv), np.bincount(inv, x[i])
    b = np.random.default_rng(seed).integers(0, len(n), (4000, len(n)))
    lo, hi = np.percentile(t[b].sum(1) / n[b].sum(1), (2.5, 97.5))
    return x[i].mean(), lo, hi


def compare(S, name, m, base, seasons=TEST):
    a = [ci(S, m[k] - base[k], seasons) for k in ("ll", "mk", "pts", "ev")]
    f = lambda c, u, d: f"{c[0] * u:+.{d}f} ({c[1] * u:+.{d}f} bis {c[2] * u:+.{d}f})"
    print(f"{name:46} ll {f(a[0], 1e3, 2):28} mk {f(a[1], 1e3, 2):28} Pkt/Saison {f(a[2], 306, 1):24} erwartet {f(a[3], 306, 1)}", flush=True)


def tip_rules(S, p, title):
    """What to tip, given the probabilities. `erwartet`: mean points if the closing odds
    were the true chances - free of the luck in 1530 results."""
    _, X, R = forecast(S, p)
    d = S.d
    EV = S.ev
    T = {t: k for k, t in enumerate(WIN_TIPS)}
    q = outcome(R)
    home, top = q[:, 0] >= q[:, 2], np.maximum(q[:, 0], q[:, 2])
    pick = lambda a, b: np.where(home, T[a], T[b])
    fav21 = pick((2, 1), (1, 2))
    rules = {"Webseite (xG-Histogramm)": (X @ PTS.T).argmax(1), "echte Ergebnisse": (R @ PTS.T).argmax(1),
             "Mittel aus beiden": ((X + R) @ PTS.T).argmax(1), "Favorit immer 2:1": fav21,
             "Favorit immer 1:0": pick((1, 0), (0, 1)), "Favorit immer 2:0": pick((2, 0), (0, 2))}
    for t in (.55, .6, .65, .7, .75):
        rules[f"2:1, ab {t:.0%} Siegchance 3:1"] = np.where(top >= t, pick((3, 1), (1, 3)), fav21)
        rules[f"2:1, ab {t:.0%} Siegchance 2:0"] = np.where(top >= t, pick((2, 0), (0, 2)), fav21)
    rules["Schlussquoten (Obergrenze)"] = np.nan_to_num(EV).argmax(1)
    n = np.arange(d.n)
    print(f"\nTippregeln mit Parametern {title}: Punkte je Saison\n{'Regel':36}{'DEV':>8}{'TEST':>8}{'erw. DEV':>10}{'erw. TEST':>10}")
    for name, t in rules.items():
        pts, ev = PTS[t, S.cg], EV[n, t]
        v = [np.nanmean(x[np.isin(d.season, list(s))]) * 306 for x in (pts, ev) for s in (DEV, TEST)]
        print(f"{name:36}{v[0]:8.1f}{v[1]:8.1f}{v[2]:10.1f}{v[3]:10.1f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(config.DB_PATH))
    ap.add_argument("--n", type=int, default=900, help="random settings to try")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--json")
    a = ap.parse_args()
    S = Setup(a.db)
    print(f"Kopie gegen Original: größte Abweichung {check(S):.1e}")
    base = measure(S, BASE)
    with ProcessPoolExecutor(a.jobs, initializer=_init, initargs=(a.db,)) as pool:
        sweep(pool)
        ps, res = search(pool, a.n)
    if a.json:
        Path(a.json).write_text(json.dumps([ps, res]))
    print(f"\nGemeinsame Suche: {len(ps)} Einstellungen")
    by = lambda f: min(range(len(ps)), key=f)
    chosen = {"beste nach ll auf DEV": by(lambda i: res[i]["dev"]["ll"]),
              "beste nach mk auf DEV": by(lambda i: res[i]["dev"]["mk"]),
              "beste nach Punkten auf DEV": by(lambda i: -res[i]["dev"]["pts"]),
              "beste nach erwarteten Punkten auf DEV": by(lambda i: -res[i]["dev"]["ev"]),
              "Rückschau: beste nach ll auf TEST": by(lambda i: res[i]["test"]["ll"]),
              "Rückschau: beste nach Punkten auf TEST": by(lambda i: -res[i]["test"]["pts"])}
    table([(k, res[i]) for k, i in chosen.items()], res[0])
    for k, i in chosen.items():
        print(f"  {k}: {label(ps[i])}")
    col = lambda part, k: np.array([r[part][k] for r in res])
    for k in ("ll", "mk", "pts", "ev"):
        print(f"Zusammenhang DEV/TEST über alle Einstellungen, {k}: r = {np.corrcoef(col('dev', k), col('test', k))[0, 1]:+.2f}")

    print("\nGegen heute auf TEST, 95-%-Bereich (ll, mk in Tausendsteln)")
    for k in list(chosen)[:4]:
        compare(S, k, measure(S, ps[chosen[k]]), base)
    for key in ("ll", "mk"):                     # chosen anew before every season
        roll = {k: np.full(S.d.n, np.nan) for k in base}
        for s in (*TEST, RUNNING):
            i = by(lambda j: np.mean([res[j]["season"][t][key] for t in range(DEV[0], s)]))
            m, sel = measure(S, ps[i]), S.d.season == s
            for k in roll:
                roll[k][sel] = m[k][sel]
        compare(S, f"je Saison neu gewählt nach {key}", roll, base)
        compare(S, "  laufende Saison", roll, base, [RUNNING])
    for k in (24, 28):
        compare(S, f"nur k={k}", measure(S, {**BASE, "k": float(k)}), base)
    market = {"ll": -np.log(np.clip(S.close, 1e-6, 1))[np.arange(S.d.n), S.d.out], "ev": np.where(np.isnan(S.ev[:, 0]), np.nan, S.ev.max(1)),
              "mk": -(S.close * np.log(np.clip(S.close, 1e-6, 1))).sum(1),
              "pts": PTS[np.nan_to_num(S.ev).argmax(1), S.cg]}
    compare(S, "zum Vergleich: Schlussquoten", market, base)
    tip_rules(S, BASE, "von heute")
    tip_rules(S, ps[chosen["beste nach ll auf DEV"]], "der besten Einstellung auf DEV")


if __name__ == "__main__":
    main()
