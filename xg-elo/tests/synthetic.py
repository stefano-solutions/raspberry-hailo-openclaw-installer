"""Synthetic Bundesliga seasons for tests. NOT real data: club memberships
follow the real league (2014/15-2025/26), all xG numbers are random."""

import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

from xgelo.sources import MatchRow

ROOT = Path(__file__).resolve().parent.parent
SEASON_2014 = ["bayern-muenchen", "vfl-wolfsburg", "borussia-moenchengladbach", "bayer-leverkusen",
               "fc-augsburg", "schalke-04", "borussia-dortmund", "tsg-hoffenheim", "eintracht-frankfurt",
               "werder-bremen", "mainz-05", "fc-koeln", "hannover-96", "vfb-stuttgart", "hamburger-sv",
               "hertha-bsc", "sc-freiburg", "sc-paderborn"]
STRENGTH = {"bayern-muenchen": 0.75, "borussia-dortmund": 0.45, "rb-leipzig": 0.45,
            "bayer-leverkusen": 0.40, "vfl-wolfsburg": 0.15, "borussia-moenchengladbach": 0.15,
            "eintracht-frankfurt": 0.15, "tsg-hoffenheim": 0.10, "sc-freiburg": 0.05, "vfb-stuttgart": 0.10,
            "union-berlin": 0.0, "mainz-05": -0.05, "werder-bremen": -0.05, "fc-augsburg": -0.10,
            "schalke-04": 0.0}


def memberships(last_season: int = 2025) -> dict[int, list[str]]:
    curated = json.loads((ROOT / "data/promotions.json").read_text(encoding="utf-8"))
    out = {2014: list(SEASON_2014)}
    for s in range(2015, last_season + 1):
        cur = curated[str(s)]
        down = {k for k, _ in cur["relegated"]}
        out[s] = [t for t in out[s - 1] if t not in down] + [k for k, _ in cur["promoted"]]
    return out


def _poisson(rng, lam):
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1


def round_robin(clubs: list[str], rng: random.Random) -> list[tuple[int, str, str]]:
    """Double round robin (circle method): 34 rounds of 9 games for 18 clubs."""
    order = list(clubs)
    rng.shuffle(order)
    n = len(order)
    games = []
    for rnd in range(n - 1):
        for i in range(n // 2):
            a, b = order[i], order[n - 1 - i]
            games.append((rnd, a, b) if (rnd + i) % 2 == 0 else (rnd, b, a))
        order = [order[0], order[-1], *order[1:-1]]
    second = [(rnd + n - 1, a, h) for rnd, h, a in games]
    return games + second


def season_rows(season: int, clubs: list[str], rng: random.Random, unplayed_from: int | None = None):
    names = {t: t for t in clubs}
    rows = []
    start = date(season, 8, 20)
    for i, (md, h, a) in enumerate(round_robin(clubs, rng)):
        day = start + timedelta(days=7 * md + (i % 3))
        kickoff = f"{day.isoformat()} 15:30:00"
        diff = STRENGTH.get(h, -0.15) - STRENGTH.get(a, -0.15)
        lam_h = math.exp(0.30 + 0.12 + diff / 2)
        lam_a = math.exp(0.30 - 0.12 - diff / 2)
        xg_h = round(lam_h * rng.gammavariate(5, 0.2), 2)
        xg_a = round(lam_a * rng.gammavariate(5, 0.2), 2)
        played = unplayed_from is None or md < unplayed_from
        rows.append(MatchRow(
            id=f"syn:{season}:{i}", season=season, kickoff=kickoff,
            home_name=names[h], away_name=names[a], is_result=played,
            xg_home=xg_h if played else None, xg_away=xg_a if played else None,
            goals_home=_poisson(rng, xg_h) if played else None,
            goals_away=_poisson(rng, xg_a) if played else None, source="synthetic"))
    return rows


def all_rows(last_season: int = 2025, seed: int = 7, unplayed_last: int | None = None):
    rng = random.Random(seed)
    rows = []
    for s, clubs in memberships(last_season).items():
        rows += season_rows(s, clubs, rng, unplayed_last if s == last_season else None)
    return rows


def build_db(path: str, last_season: int = 2016, unplayed_last: int | None = 30, seed: int = 7):
    """Create a computed database from synthetic seasons 2014/15..last_season."""
    from xgelo import db, engine
    from xgelo.sources import store_matches
    conn = db.connect(path)
    db.init(conn)
    with db.transaction(conn):
        store_matches(conn, all_rows(last_season, seed, unplayed_last))
    engine.compute(conn, log=lambda *_: None)
    return conn
