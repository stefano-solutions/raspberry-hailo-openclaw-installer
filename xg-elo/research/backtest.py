"""Walk-forward comparison of prediction strategies in Kicktipp points.

    cd xg-elo && python3 research/backtest.py --db ../data/xgelo.sqlite [--json out.json]

Reads the database only. Needs numpy (python3-numpy); the application itself does not.

Protocol: ratings see only games of earlier days. The layer that turns ratings or odds
into score probabilities is fitted before every season on the seasons before it. All
settings (half-lives, K factors, weights) are chosen on DEV by the likelihood of the real
scores, never by points and never on TEST. Points are counted with the real results.
"""

import argparse
import json
import math
import sqlite3
import sys
from dataclasses import replace
from itertools import product
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from xgelo import config, engine, evaluate, kicktipp, model, promotions, startvalues  # noqa: E402

DEV = range(2016, 2021)
TEST = range(2021, 2026)
RUNNING = 2026
FIT_FROM = 2015                       # 2014/15 is the burn-in of the ratings
G = 9                                 # goals 0..8 per team
HH, AA = np.meshgrid(np.arange(G), np.arange(G), indexing="ij")
FACT = np.array([math.factorial(k) for k in range(G)], float)
TIPS = [(h, a) for h in range(6) for a in range(6)]
PTS = np.array([[[kicktipp.points(t, (h, a), (4, 3, 2)) for a in range(G)] for h in range(G)] for t in TIPS], float)
NODRAW = np.array([t[0] != t[1] for t in TIPS])


# --- data ---------------------------------------------------------------------------
class Data:
    def __init__(self, path):
        self.conn = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        rows = self.conn.execute(
            "SELECT * FROM matches WHERE is_result=1 AND xg_home IS NOT NULL AND goals_home IS NOT NULL "
            "ORDER BY kickoff, id").fetchall()
        self.ids = [r["id"] for r in rows]
        self.n = len(rows)
        self.season = np.array([r["season"] for r in rows])
        self.date = [r["kickoff"][:10] for r in rows]
        self.day = np.array([np.datetime64(d).astype(int) for d in self.date])
        self.teams = sorted({r["home"] for r in rows} | {r["away"] for r in rows})
        ix = {t: i for i, t in enumerate(self.teams)}
        self.h = np.array([ix[r["home"]] for r in rows])
        self.a = np.array([ix[r["away"]] for r in rows])
        self.goals = np.array([[r["goals_home"], r["goals_away"]] for r in rows], float)
        self.xg = np.array([[r["xg_home"], r["xg_away"]] for r in rows], float)
        self.res = np.minimum(self.goals, G - 1).astype(int)
        self.out = np.where(self.goals[:, 0] > self.goals[:, 1], 0, np.where(self.goals[:, 0] == self.goals[:, 1], 1, 2))
        self.members = {s: set(self.h[self.season == s]) | set(self.a[self.season == s]) for s in set(self.season)}
        pos = {m: i for i, m in enumerate(self.ids)}
        self.odds = {k: np.full((self.n, 4), np.nan) for k in ("vorab", "schluss")}
        self.raw = {k: np.full((self.n, 3), np.nan) for k in ("vorab", "schluss")}
        for r in self.conn.execute("SELECT * FROM odds WHERE kind IN ('vorab','schluss')"):
            i = pos.get(r["match_id"])
            if i is not None:
                self.odds[r["kind"]][i] = [r["p_home"], r["p_draw"], r["p_away"],
                                           np.nan if r["p_over"] is None else r["p_over"]]
                self.raw[r["kind"]][i] = json.loads(r["raw"])["1x2"]

    def days(self):
        i = 0
        while i < self.n:
            j = i
            while j < self.n and self.day[j] == self.day[i]:
                j += 1
            yield i, j
            i = j


# --- ratings (all prequential) -------------------------------------------------------
def attack_defence(d: Data, w: float, half_life: float, tau: float, newcomer: float) -> np.ndarray:
    """Dixon-Coles type model: log goals = base + home + attack - defence, refitted for
    every match day with exponentially fading weights. Target: w x goals + (1-w) x xG.
    Clubs new to the league are shrunk to `newcomer` instead of 0. Returns log rates."""
    T = len(d.teams)
    y = w * d.goals + (1 - w) * d.xg
    n_s, y_s = np.zeros((2, T, T)), np.zeros((2, T, T))      # [attacker at home?][attacker][defender]
    P = 2 * T + 2
    beta = np.zeros(P)
    beta[-2] = 0.2
    out = np.zeros((d.n, 2))
    last, season, prior = d.day[0], None, np.zeros(P)
    prec = np.r_[np.full(2 * T, tau), 1e-3, 1.0]
    for i, j in d.days():
        fade = 0.5 ** ((d.day[i] - last) / half_life)
        n_s *= fade
        y_s *= fade
        last = d.day[i]
        if d.season[i] != season:
            season = d.season[i]
            prior = np.zeros(P)
            prior[-1] = 0.25
            if season - 1 in d.members:
                for t in d.members[season] - d.members[season - 1]:
                    prior[t] = prior[T + t] = newcomer
        for _ in range(4):
            eta = beta[-2] + beta[:T][:, None] - beta[T:2 * T][None, :]
            mu = np.stack([n_s[0] * np.exp(eta), n_s[1] * np.exp(eta + beta[-1])])
            r, m = y_s - mu, mu.sum(0)
            g = np.r_[r.sum((0, 2)), -r.sum((0, 1)), r.sum(), r[1].sum()] - prec * (beta - prior)
            H = np.zeros((P, P))
            H[:T, :T] = np.diag(m.sum(1))
            H[T:2 * T, T:2 * T] = np.diag(m.sum(0))
            H[:T, T:2 * T] = -m
            H[:T, -2], H[T:2 * T, -2], H[-2, -2] = m.sum(1), -m.sum(0), m.sum()
            H[:T, -1], H[T:2 * T, -1] = mu[1].sum(1), -mu[1].sum(0)
            H[-2, -1] = H[-1, -1] = mu[1].sum()
            H = np.triu(H) + np.triu(H, 1).T + np.diag(prec)
            step = np.linalg.solve(H, g)
            beta = beta + np.clip(step, -0.5, 0.5)
            if np.abs(step).max() < 1e-4:
                break
        h, a = d.h[i:j], d.a[i:j]
        out[i:j, 0] = beta[-2] + beta[-1] + beta[h] - beta[T + a]
        out[i:j, 1] = beta[-2] + beta[a] - beta[T + h]
        np.add.at(n_s, (1, h, a), 1)
        np.add.at(n_s, (0, a, h), 1)
        np.add.at(y_s, (1, h, a), y[i:j, 0])
        np.add.at(y_s, (0, a, h), y[i:j, 1])
    return out


def newcomers(d, season, rating):
    """Promoted clubs start with the mean rating of the relegated ones."""
    prev = d.members.get(season - 1)
    if prev:
        down = list(prev - d.members[season])
        for t in d.members[season] - prev:
            rating[t] = rating[down].mean(0)


def soft_elo(d: Data, w: float, k: float, keep: float) -> np.ndarray:
    """Elo whose result is w x real result + (1-w) x the win share the unrounded xG
    'deserved' (Poisson). keep: share of the distance to the mean kept over the summer."""
    xs = np.array([[p[0], p[1]] for p in outcome(poisson_matrix(d.xg[:, 0], d.xg[:, 1]))])
    s = w * np.array([1, .5, 0])[d.out] + (1 - w) * (xs[:, 0] + xs[:, 1] / 2)
    elo, hfa, season, dr = np.zeros(len(d.teams)), 60.0, None, np.zeros(d.n)
    for i, j in d.days():
        if d.season[i] != season:
            season = d.season[i]
            newcomers(d, season, elo)
            m = list(d.members[season])
            elo[m] = elo[m].mean() + keep * (elo[m] - elo[m].mean())
        h, a = d.h[i:j], d.a[i:j]
        dr[i:j] = elo[h] - elo[a] + hfa
        delta = k * (s[i:j] - 1 / (1 + 10 ** (-dr[i:j] / 400)))
        elo[h] += delta
        elo[a] -= delta
        hfa += 0.075 * delta.sum()
    return dr


def pi_ratings(d: Data, w: float, lam: float, gam: float) -> np.ndarray:
    """Constantinou & Fenton (2013): separate home and away ratings from goal differences."""
    gd = (w * d.goals + (1 - w) * d.xg) @ np.array([1, -1])
    R, out, season = np.zeros((len(d.teams), 2)), np.zeros(d.n), None
    ex = lambda r: math.copysign(10 ** (abs(r) / 3) - 1, r)
    for i in range(d.n):
        if d.season[i] != season:
            season = d.season[i]
            newcomers(d, season, R)
        h, a = d.h[i], d.a[i]
        out[i] = ex(R[h, 0]) - ex(R[a, 1])
        e = gd[i] - out[i]
        step = lam * math.copysign(3 * math.log10(1 + abs(e)), e)
        R[h, 0] += step
        R[h, 1] += gam * step
        R[a, 1] -= step
        R[a, 0] -= gam * step
    return out


def form(d: Data, games: int, y: np.ndarray) -> np.ndarray:
    """Mean difference of the last `games` matches, home club minus away club."""
    last, out = {}, np.zeros(d.n)
    mean = lambda t: float(np.mean(last[t][-games:])) if last.get(t) else 0.0
    for i in range(d.n):
        h, a = d.h[i], d.a[i]
        out[i] = mean(h) - mean(a)
        last.setdefault(h, []).append(y[i, 0] - y[i, 1])
        last.setdefault(a, []).append(y[i, 1] - y[i, 0])
    return out


def site_elo(d: Data, use_goals: bool) -> dict:
    """The site's own engine, histogram refitted before every season (no hindsight)."""
    goals = dict(zip(d.ids, d.goals))
    games = [g for g in engine.load_games(d.conn) if g.id in goals]
    if use_goals:
        games = [replace(g, xg_home=goals[g.id][0], xg_away=goals[g.id][1]) for g in games]
    seasons = sorted({g.season for g in games})
    members = {s: set() for s in seasons}
    for g in games:
        members[g.season].update((g.home, g.away))
    trans = promotions.resolve(d.conn, seasons, members, lambda m: None)
    start, notes = startvalues.start_ratings(seasons[0], members[seasons[0]])
    sim = engine.simulate(games, seasons, members, trans, model.Histogram.default(), predict=False,
                          refit=True, start=start or None, start_notes=notes)
    by = {c["match_id"]: c for c in sim.calcs}
    col = lambda k: np.array([by[i][k] for i in d.ids], float)
    return {"dr": col("dr"), "th": col("tilt_home"), "ta": col("tilt_away"),
            "xr": np.stack([col("xr_home"), col("xr_away")], 1).astype(int)}


# --- score probabilities ---------------------------------------------------------------
def poisson_matrix(lh, la, rho=0.0):
    k = np.arange(G)
    ph = np.exp(-lh)[:, None] * lh[:, None] ** k / FACT
    pa = np.exp(-la)[:, None] * la[:, None] ** k / FACT
    M = ph[:, :, None] * pa[:, None, :]
    if rho:
        M[:, 0, 0] *= 1 - lh * la * rho
        M[:, 0, 1] *= 1 + lh * rho
        M[:, 1, 0] *= 1 + la * rho
        M[:, 1, 1] *= 1 - rho
        M = np.maximum(M, 0)
    return M / M.sum((1, 2), keepdims=True)


def outcome(M):
    ph, pd = (M * (HH > AA)).sum((1, 2)), (M * (HH == AA)).sum((1, 2))
    return np.stack([ph, pd, 1 - ph - pd], 1)


def fix_outcome(M, want):
    """Scale the classes home/draw/away to given probabilities."""
    have = outcome(M)
    f = want / have
    return M * (f[:, 0, None, None] * (HH > AA) + f[:, 1, None, None] * (HH == AA) + f[:, 2, None, None] * (HH < AA))


def loglik(M, d, mask):
    return np.log(np.maximum(M[mask, d.res[mask, 0], d.res[mask, 1]], 1e-9))


def walk_glm(d: Data, feats: list, valid=None, ridge=3.0, first=2016) -> np.ndarray:
    """Poisson regression of the real goals on features, fitted before every season on the
    seasons before. feats: (value in the home club's row, value in the away club's row)."""
    X = np.stack([np.stack([f[0], f[1]]) for f in feats], -1)                     # 2 x n x p
    valid = np.ones(d.n, bool) if valid is None else valid
    M = np.full((d.n, G, G), np.nan)
    for s in sorted(set(d.season)):
        if s < first:
            continue
        tr = (d.season < s) & (d.season >= FIT_FROM) & valid
        te = (d.season == s) & valid
        if tr.sum() < 250 or not te.any():
            continue
        mean, sd = X[:, tr].mean((0, 1)), X[:, tr].std((0, 1)) + 1e-9
        Z = (X - mean) / sd
        design = lambda m: np.concatenate([np.c_[np.ones(m.sum()), np.full(m.sum(), v), Z[k][m]]
                                           for k, v in ((0, .5), (1, -.5))])
        A, y = design(tr), np.r_[d.goals[tr, 0], d.goals[tr, 1]]
        b = np.r_[math.log(y.mean()), np.zeros(A.shape[1] - 1)]
        pen = np.r_[0, np.full(A.shape[1] - 1, ridge)]
        for _ in range(12):
            mu = np.exp(A @ b)
            b = b + np.linalg.solve((A * mu[:, None]).T @ A + np.diag(pen + 1e-9), A.T @ (y - mu) - pen * b)
        rate = lambda m: np.exp(design(m) @ b).reshape(2, -1)
        rt = rate(tr)
        rho = max(np.arange(-0.2, 0.101, 0.02), key=lambda r: loglik_sub(poisson_matrix(rt[0], rt[1], r), d.res[tr]))
        re = rate(te)
        M[te] = poisson_matrix(re[0], re[1], rho)
    return M


def loglik_sub(M, res):
    return np.log(np.maximum(M[np.arange(len(M)), res[:, 0], res[:, 1]], 1e-9)).sum()


def sym(x):
    return (x, -x)


def both(x):
    return (x, x)


def own_opp(L):
    return [(L[:, 0], L[:, 1]), (L[:, 1], L[:, 0])]


def elo_feats(dr):
    return [sym(dr / 400), both((dr / 400) ** 2)]


def market_rates(p):
    """Poisson rates behind the odds: total from over 2.5 (from the draw where missing)."""
    n = len(p)
    ok = ~np.isnan(p[:, 0])
    q = np.where(ok[:, None], p, [0.45, 0.25, 0.30, 0.55])

    def share_for(total):
        lo, hi = np.full(n, .02), np.full(n, .98)
        for _ in range(30):
            m = (lo + hi) / 2
            o = outcome(poisson_matrix(total * m, total * (1 - m)))
            up = o[:, 0] - o[:, 2] < q[:, 0] - q[:, 2]
            lo, hi = np.where(up, m, lo), np.where(up, hi, m)
        return (lo + hi) / 2, o[:, 1]
    lo, hi = np.full(n, .5), np.full(n, 7.0)
    has = ~np.isnan(q[:, 3])
    for _ in range(25):
        t = (lo + hi) / 2
        over = 1 - np.exp(-t) * (1 + t + t * t / 2)
        draw = share_for(t)[1] if (~has).any() else over
        up = np.where(has, over < np.nan_to_num(q[:, 3]), draw > q[:, 1])
        lo, hi = np.where(up, t, lo), np.where(up, hi, t)
    t = (lo + hi) / 2
    sh = share_for(t)[0]
    L = np.log(np.stack([t * sh, t * (1 - sh)], 1))
    return L, ok


def power_margin(raw):
    """Remove the margin by p = (1/odds)^k, which takes more off the outsiders."""
    inv = 1 / raw
    lo, hi = np.full(len(raw), .8), np.full(len(raw), 1.6)
    for _ in range(40):
        k = (lo + hi) / 2
        up = (inv ** k[:, None]).sum(1) > 1
        lo, hi = np.where(up, k, lo), np.where(up, hi, k)
    return inv ** ((lo + hi) / 2)[:, None]


def similar_games(d, L, ok, width=0.18):
    """Empirical scores of earlier games with similar odds (kernel over the two rates)."""
    M = np.full((d.n, G, G), np.nan)
    for s in range(2018, RUNNING + 1):
        tr, te = (d.season < s) & ok, (d.season == s) & ok
        x, y = L[tr], d.res[tr]
        x2, y2 = np.r_[x, x[:, ::-1]], np.r_[y, y[:, ::-1]]          # mirrored, half weight
        w0 = np.r_[np.ones(len(x)), np.full(len(x), .5)]
        for i in np.where(te)[0]:
            w = w0 * np.exp(-0.5 * (((x2 - L[i]) / width) ** 2).sum(1))
            m = 5 * poisson_matrix(np.exp(L[i:i + 1, 0]), np.exp(L[i:i + 1, 1]))[0]
            np.add.at(m, (y2[:, 0], y2[:, 1]), w)
            M[i] = m / m.sum()
    return M


def site_distribution(d, e, results):
    """The site's histogram + tilt; results: the scores it is built from."""
    M = np.full((d.n, G, G), 0.0)
    for s in range(2016, RUNNING + 1):
        tr = np.where(d.season < s)[0]
        hist = model.Histogram.build([(e["dr"][i], int(results[i, 0]), int(results[i, 1])) for i in tr])
        for i in np.where(d.season == s)[0]:
            M[i, :7, :7] = np.array(kicktipp.distribution(hist, e["dr"][i], e["th"][i], e["ta"][i])).reshape(7, 7)
    return M


# --- tips and scores -------------------------------------------------------------------
def tips(M, rule="ev"):
    ev = np.einsum("thk,nhk->nt", PTS, np.nan_to_num(M))
    if rule == "nodraw":
        ev = np.where(NODRAW, ev, -1)
    if rule == "fav":
        o = outcome(M)
        return np.where(o[:, 0] >= o[:, 2], TIPS.index((2, 1)), TIPS.index((1, 2)))
    if rule == "likely":
        best = np.nan_to_num(M).reshape(len(M), -1).argmax(1)
        return np.array([TIPS.index(tuple(min(5, v) for v in divmod(int(k), G))) for k in best])
    return ev.argmax(1)


def score(tip, d):
    return PTS[tip, d.res[:, 0], d.res[:, 1]]


def tune(name, d, grid, build, log):
    """Best setting on DEV by the mean log likelihood of the real scores."""
    dev = np.isin(d.season, list(DEV))
    results = []
    for g in grid:
        f = build(*g)
        results.append((loglik(walk_glm(d, f), d, dev).mean(), g))
    best = max(results)
    log(f"  {name}: {best[1]}  logL {best[0]:.4f}  (schlechteste {min(results)[0]:.4f}, {len(grid)} Varianten)")
    return best[1]


def run(path, log=print):
    d = Data(path)
    log(f"{d.n} Spiele; Einstellungen auf {DEV[0]}-{DEV[-1]} gewählt, Test {TEST[0]}-{TEST[-1]}")
    ad = lambda *g: own_opp(attack_defence(d, *g))
    ad_best = tune("Angriff/Abwehr (Tore, xG)", d, list(product((0, .15, .3, .5, 1), (150, 300, 500, 900), (2, 6), (-.1, -.2))), ad, log)
    ad_goal = tune("  nur Tore", d, list(product((1,), (300, 500, 900), (2, 6), (-.1, -.2))), ad, log)
    ad_xg = tune("  nur xG", d, list(product((0,), (150, 300, 500, 900), (2, 6), (-.1, -.2))), ad, log)
    se_best = tune("Elo mit ungerundeten xG", d, list(product((0, .15, .3, .5), (20, 30, 40, 60, 80), (.8, .9, 1))),
                   lambda *g: elo_feats(soft_elo(d, *g)), log)
    pi_best = tune("Pi-Rating", d, list(product((0, .3, 1), (.02, .035, .06, .1), (.4, .7, .9))),
                   lambda *g: [sym(pi_ratings(d, *g)), both(pi_ratings(d, *g) ** 2)], log)
    fo_best = tune("Form", d, [(k, w) for k in (5, 10, 20, 34) for w in (0, 1)],
                   lambda k, w: [sym(form(d, k, w * d.goals + (1 - w) * d.xg))], log)

    ex, eg = site_elo(d, False), site_elo(d, True)
    Lad, dse, dpi = attack_defence(d, *ad_best), soft_elo(d, *se_best), pi_ratings(d, *pi_best)
    Lv, okv = market_rates(d.odds["vorab"])
    Ls, oks = market_rates(d.odds["schluss"])
    pw = np.c_[power_margin(d.raw["vorab"]), d.odds["vorab"][:, 3]]
    Lp, _ = market_rates(pw)
    own = own_opp(Lad) + elo_feats(dse) + [sym(dpi), sym(eg["dr"] / 400), sym(ex["dr"] / 400)]

    P = {}                                       # name -> score matrices
    P["xG-Elo (Webseite heute)"] = site_distribution(d, ex, ex["xr"])
    P["xG-Elo, auf echte Tore geeicht"] = site_distribution(d, ex, d.res)
    P["Elo mit echten Toren (ClubElo)"] = site_distribution(d, eg, eg["xr"])
    P["Elo mit ungerundeten xG"] = walk_glm(d, elo_feats(dse))
    P["Pi-Rating"] = walk_glm(d, [sym(dpi), both(dpi ** 2)])
    P["Angriff/Abwehr, nur Tore"] = walk_glm(d, own_opp(attack_defence(d, *ad_goal)))
    P["Angriff/Abwehr, nur xG"] = walk_glm(d, own_opp(attack_defence(d, *ad_xg)))
    P["Angriff/Abwehr, Tore + xG"] = walk_glm(d, own_opp(Lad))
    P["Form der letzten Spiele"] = walk_glm(d, [sym(form(d, fo_best[0], fo_best[1] * d.goals + (1 - fo_best[1]) * d.xg))])
    P["Alle eigenen Modelle kombiniert"] = walk_glm(d, own, ridge=20)
    P["Quoten vorab"] = fix_outcome(poisson_matrix(*np.exp(Lv).T), d.odds["vorab"][:, :3])
    P["Quoten vorab, Power-Marge"] = fix_outcome(poisson_matrix(*np.exp(Lp).T), pw[:, :3])
    P["Quoten vorab, auf Tore geeicht"] = walk_glm(d, own_opp(Lv), okv, first=2017)
    P["Ähnliche Quoten-Spiele"] = similar_games(d, Lv, okv)
    P["Quoten vorab + eigene Modelle"] = walk_glm(d, own_opp(Lv) + own, okv, ridge=20, first=2017)
    P["Quoten zum Anpfiff"] = fix_outcome(poisson_matrix(*np.exp(Ls).T), d.odds["schluss"][:, :3])

    # pool of odds and own models: weight chosen on DEV
    a, b = P["Quoten vorab"], P["Alle eigenen Modelle kombiniert"]
    dev = np.isin(d.season, list(DEV))
    wb = max(np.arange(0, 1.01, .1), key=lambda w: loglik((1 - w) * a + w * b, d, dev).mean())
    log(f"  Mischung Quoten/eigene Modelle: {wb:.1f} Anteil eigene")
    P["Mischung Quoten + eigene Modelle"] = (1 - wb) * a + wb * b

    S = {}                                       # strategy -> (tips, matrix or None)
    for n, M in P.items():
        S[n] = (tips(M), M)
    S["xG-Elo (Webseite), ohne Remis-Tipps"] = (tips(P["xG-Elo (Webseite heute)"], "nodraw"), None)
    S["Quotenfavorit immer 2:1"] = (tips(P["Quoten vorab"], "fav"), None)
    S["Quoten: wahrscheinlichstes Ergebnis"] = (tips(P["Quoten vorab"], "likely"), None)
    for t in ((2, 1), (1, 1), (1, 0)):
        S[f"Immer {t[0]}:{t[1]}"] = (np.full(d.n, TIPS.index(t)), None)
    return d, S


def summary(d, S, base, seed=1):
    rng = np.random.default_rng(seed)
    test, dev = np.isin(d.season, list(TEST)), np.isin(d.season, list(DEV))
    # resample whole match weeks
    week = (d.day[test] + 3) // 7
    uw, inv = np.unique(week, return_inverse=True)
    boot = rng.integers(0, len(uw), (4000, len(uw)))
    cnt = np.bincount(inv)
    out, b = [], score(S[base][0], d)
    for n, (t, M) in S.items():
        p = score(t, d)
        diff = np.bincount(inv, (p - b)[test])
        bs = diff[boot].sum(1) / cnt[boot].sum(1) * 306
        r = {"name": n, "season_points": p[test].mean() * 306, "ppg": p[test].mean(),
             "dev": p[dev].mean() * 306 if not (M is not None and np.isnan(M[dev]).any()) else None,
             "running": p[d.season == RUNNING].mean(), "seasons": {int(s): float(p[d.season == s].sum()) for s in TEST},
             "vs": (p - b)[test].mean() * 306, "ci": [float(x) for x in np.percentile(bs, (2.5, 97.5))],
             "exact": (p[test] == 4).mean(), "diff": (p[test] == 3).mean(), "tend": (p[test] == 2).mean(),
             "draw_tips": (~NODRAW[t[test]]).mean()}
        if M is not None:
            o = outcome(M)[test]
            r["rps"] = float(np.mean([evaluate.rps(q, k) for q, k in zip(o, d.out[test])]))
            r["logl"] = float(loglik(M, d, test).mean())
        out.append(r)
    return sorted(out, key=lambda r: -r["ppg"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(config.DB_PATH))
    ap.add_argument("--json")
    a = ap.parse_args()
    d, S = run(a.db)
    rows = summary(d, S, "xG-Elo (Webseite heute)")
    print(f"\n{'Strategie':40}{'Pkt/Sais':>9}{'vs heute':>9}{'95%-Bereich':>15}{'Dev':>6}{'RPS':>8}{'logL':>8}"
          f"{'exakt':>7}{'Diff':>6}{'Tend':>6}{'Remis':>7}{'26/27':>7}  je Saison")
    for r in rows:
        print(f"{r['name']:40}{r['season_points']:9.1f}{r['vs']:+9.1f}{r['ci'][0]:+8.0f}{r['ci'][1]:+7.0f}"
              f"{r['dev'] or float('nan'):6.0f}{r.get('rps', float('nan')):8.4f}{r.get('logl', float('nan')):8.4f}"
              f"{r['exact']:7.1%}{r['diff']:6.1%}{r['tend']:6.1%}{r['draw_tips']:7.1%}{r['running']:7.3f}  "
              + " ".join(f"{v:.0f}" for v in r["seasons"].values()))
    if a.json:
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=float), encoding="utf-8")


if __name__ == "__main__":
    main()
