"""The tips of bundesliga-prognose.de on the same games, in Kicktipp points.

    cd xg-elo && python3 research/bundesliga_prognose.py PAGES --db ../data/xgelo.sqlite

PAGES: folder with saved matchday pages (https://www.bundesliga-prognose.de/1/2025/20/ as
2025_20.html). The site shows its tip next to the result of every past game. Reads only.
"""

import argparse
import re
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backtest as bt  # noqa: E402
from xgelo import config, kicktipp, teams  # noqa: E402

GAME = re.compile(r'class="dtstart" >([^<]+)<.*?class="summary" >([^<]+)<.*?<td align="center"[^>]*>\s*([^<]*)</td>'
                  r'<td align="center"[^>]*>\s*([^<]*)</td>', re.S)


def parse(html: str) -> list:
    """[(kickoff, home key, away key, result, tip)] of one matchday page."""
    out = []
    for when, names, result, tip in GAME.findall(html):
        h, a = (teams.resolve(x)[0] for x in names.split(" - ", 1))
        pair = lambda s: tuple(int(x) for x in s.split(":")) if re.fullmatch(r"\d+:\d+", s.strip()) else None
        out.append((when, h, a, pair(result), pair(tip)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pages", type=Path)
    ap.add_argument("--db", default=str(config.DB_PATH))
    a = ap.parse_args()
    theirs = {}
    for f in sorted(a.pages.glob("20*_*.html")):
        for _when, h, g, result, tip in parse(f.read_text(encoding="utf-8", errors="replace")):
            if tip:
                theirs[int(f.name[:4]), h, g] = (tip, result)
    d = bt.Data(a.db)
    key = [(int(d.season[i]), d.teams[d.h[i]], d.teams[d.a[i]]) for i in range(d.n)]
    ex = bt.site_elo(d, False)
    M = bt.site_distribution(d, ex, ex["xr"])
    Lv, _ = bt.market_rates(d.odds["vorab"])
    O = bt.fix_outcome(bt.poisson_matrix(*np.exp(Lv).T), d.odds["vorab"][:, :3])
    ours = [bt.TIPS[t] for t in bt.tips(M, "nodraw")]
    odds = [bt.TIPS[t] for t in bt.tips(O)]
    fav = [bt.TIPS[t] for t in bt.tips(O, "fav")]
    use = [i for i in range(d.n) if key[i] in theirs]
    wrong = [key[i] for i in use if theirs[key[i]][1] != tuple(int(x) for x in d.goals[i])]
    print(f"{len(use)} Spiele, {len(theirs) - len(use)} ohne Gegenstück, abweichendes Ergebnis: {wrong}")
    sign = lambda t: (t[0] > t[1]) - (t[0] < t[1])
    site = {i: theirs[key[i]][0] for i in use}

    def vote(i):                              # the outcome two of three name, then a 2:1
        s = [sign(site[i]), sign(ours[i]), sign(odds[i])]
        return (2, 1) if s.count(1) >= 2 else (1, 2) if s.count(-1) >= 2 else ours[i]

    S = {"bundesliga-prognose.de": site,
         "  ihre Tendenz, als 2:1, Remis nach xG-Elo": {i: ours[i] if sign(t) == 0 else (2, 1) if sign(t) > 0 else (1, 2)
                                                        for i, t in site.items()},
         "xG-Elo (Webseite)": ours, "Quoten vorab": odds, "Quotenfavorit immer 2:1": fav,
         "Mehrheit aus allen dreien, 2:1": {i: vote(i) for i in use}, "Immer 2:1": {i: (2, 1) for i in use}}
    real = {i: tuple(int(x) for x in d.goals[i]) for i in use}
    P = {n: np.array([kicktipp.points(t[i], real[i], (4, 3, 2)) for i in use], float) for n, t in S.items()}
    season = d.season[use]
    test = np.isin(season, list(bt.TEST))
    week = (d.day[use][test] + 3) // 7
    _u, inv = np.unique(week, return_inverse=True)
    cnt = np.bincount(inv)
    boot = np.random.default_rng(1).integers(0, len(cnt), (4000, len(cnt)))
    print(f"{'2021/22-2025/26':44}{'je Saison':>10}{'gegen xG-Elo':>14}{'95 %':>14}{'exakt':>7}{'Tendenz':>9}{'Remis':>7}")
    for n, p in P.items():
        diff = np.bincount(inv, (p - P["xG-Elo (Webseite)"])[test])
        lo, hi = np.percentile(diff[boot].sum(1) / cnt[boot].sum(1) * 306, (2.5, 97.5))
        draws = np.mean([sign(S[n][i]) == 0 for i, t in zip(use, test) if t])
        print(f"{n:44}{p[test].mean() * 306:10.1f}{(p - P['xG-Elo (Webseite)'])[test].mean() * 306:+14.1f}"
              f"{lo:+8.0f}{hi:+6.0f}{(p[test] == 4).mean():7.1%}{(p[test] > 0).mean():9.1%}{draws:7.1%}  "
              + " ".join(f"{p[season == s].sum():.0f}" for s in sorted(set(season))))
    print("2021/22 nach der Regel 3/2/1 (Vergleich mit der ProfNet-Auswertung): " + ", ".join(
        f"{n.strip()} {sum(kicktipp.points(t[i], real[i], (3, 2, 1)) for i in use if d.season[i] == 2021)}" for n, t in S.items()))
    now = season == bt.RUNNING
    p = P["bundesliga-prognose.de"][now]
    print(f"laufende Saison: {now.sum()} Spiele, {(p == 4).sum()} exakt, {(p > 0).sum()} Tendenzen")


if __name__ == "__main__":
    main()
