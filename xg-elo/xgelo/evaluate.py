"""Forecast quality: how well did the pre-match probabilities predict the rounded
xG results? Used by the System page and `python3 -m xgelo status`.

Every played match is scored with the forecast it had before kick-off. The Elo
ratings of a forecast only know earlier matches. compute() scores two sets of
forecasts: walk-forward (the result histogram is re-estimated at the start of every
season from the earlier games only: what a live system would have said) and in-sample
(the histogram of all games, as shown on the match pages). The yardstick is a
forecast without Elo: every match gets the same average distribution of the scored
matches; it knows the whole period, which makes the comparison conservative.
"""

import math
from dataclasses import asdict, dataclass

from . import config

N = len(config.BUCKET_LABELS)  # display buckets per team: 0, 1, 2, 3, X (4 or more)


def tendency(xr_home: int, xr_away: int) -> int:
    """0 = home win, 1 = draw, 2 = away win."""
    return 0 if xr_home > xr_away else 1 if xr_home == xr_away else 2


def field(xr_home: int, xr_away: int) -> int:
    """Index of the grid field (home bucket * N + away bucket)."""
    return min(xr_home, N - 1) * N + min(xr_away, N - 1)


def rps(p, outcome: int) -> float:
    """Ranked probability score of an ordered home/draw/away forecast: 0 is perfect,
    1 the worst possible (all on a home win, the away team won)."""
    c1 = p[0] - (1.0 if outcome == 0 else 0.0)
    c2 = p[0] + p[1] - (1.0 if outcome <= 1 else 0.0)
    return 0.5 * (c1 * c1 + c2 * c2)


@dataclass
class Scored:
    season: int
    p: tuple            # home, draw, away
    fields: list        # N*N probabilities, home bucket major
    tendency: int
    field: int


@dataclass
class Scores:
    n: int
    hit: float          # share of matches whose most likely tendency happened
    rps: float          # mean ranked probability score (lower is better)
    field_p: float      # geometric mean probability given to the field that happened
    hit_base: float
    rps_base: float
    field_p_base: float

    @property
    def rps_gain(self) -> float:
        """Relative RPS improvement over the forecast without Elo."""
        return 1.0 - self.rps / self.rps_base if self.rps_base else 0.0


def scored(rows) -> list[Scored]:
    """Played matches with a forecast. rows: dicts with season, p_home, p_draw, p_away,
    buckets (N x N) and the rounded xG result xr_home / xr_away. Grids of another
    size (a database computed by an older version) are skipped."""
    out = []
    for r in rows:
        if r.get("xr_home") is None or r.get("xr_away") is None or r.get("p_home") is None or not r.get("buckets"):
            continue
        if len(r["buckets"]) != N:
            continue
        out.append(Scored(r["season"], (r["p_home"], r["p_draw"], r["p_away"]),
                          [v for row in r["buckets"] for v in row],
                          tendency(r["xr_home"], r["xr_away"]), field(r["xr_home"], r["xr_away"])))
    return out


def base_rates(items: list[Scored]) -> tuple[tuple, list]:
    """The forecast without Elo: average tendency and field frequencies."""
    n = len(items)
    t = [sum(s.tendency == k for s in items) / n for k in range(3)]
    f = [sum(s.field == k for s in items) / n for k in range(N * N)]
    return tuple(t), f


def score(items: list[Scored], base: tuple[tuple, list] | None = None) -> Scores | None:
    if not items:
        return None
    base_t, base_f = base or base_rates(items)
    n = len(items)
    hit = sum(max(range(3), key=lambda k: s.p[k]) == s.tendency for s in items) / n
    log_f = sum(math.log(max(s.fields[s.field], 1e-9)) for s in items) / n
    favourite = max(range(3), key=lambda k: base_t[k])
    return Scores(
        n=n, hit=hit,
        rps=sum(rps(s.p, s.tendency) for s in items) / n,
        field_p=math.exp(log_f),
        hit_base=sum(s.tendency == favourite for s in items) / n,
        rps_base=sum(rps(base_t, s.tendency) for s in items) / n,
        field_p_base=math.exp(sum(math.log(max(base_f[s.field], 1e-9)) for s in items) / n))


def calibration(items: list[Scored], bins: int = 10) -> list[dict]:
    """Pool the three 1X2 probabilities of every match. Per probability bin: the mean
    forecast and how often that outcome really happened."""
    acc = [[0, 0.0, 0] for _ in range(bins)]
    for s in items:
        for k in range(3):
            b = acc[min(int(s.p[k] * bins), bins - 1)]
            b[0] += 1
            b[1] += s.p[k]
            b[2] += s.tendency == k
    return [{"lo": i / bins, "hi": (i + 1) / bins, "n": n, "mean": total / n, "freq": hits / n}
            for i, (n, total, hits) in enumerate(acc) if n]


def start_season(played_seasons) -> int | None:
    """First scored season: the first displayed one; databases that only hold earlier
    seasons (CSV imports, tests) are scored after their first season."""
    seasons = sorted(set(played_seasons))
    if not seasons:
        return None
    return config.DISPLAY_FROM_SEASON if seasons[-1] >= config.DISPLAY_FROM_SEASON else seasons[0] + 1


def to_json(rep: dict | None) -> dict | None:
    if rep is None:
        return None
    return {"from_season": rep["from_season"], "total": asdict(rep["total"]),
            "seasons": [[s, asdict(sc)] for s, sc in rep["seasons"]], "calibration": rep["calibration"]}


def from_json(data) -> dict | None:
    """Inverse of to_json; None for missing or malformed data."""
    try:
        return {"from_season": data["from_season"], "total": Scores(**data["total"]),
                "seasons": [(s, Scores(**sc)) for s, sc in data["seasons"]], "calibration": data["calibration"]}
    except (KeyError, TypeError, ValueError):
        return None


def report(rows, from_season: int) -> dict | None:
    """Totals, per-season scores (all against the same yardstick) and calibration."""
    items = [s for s in scored(rows) if s.season >= from_season]
    if not items:
        return None
    base = base_rates(items)
    seasons = sorted({s.season for s in items})
    return {
        "from_season": from_season,
        "total": score(items, base),
        "seasons": [(season, score([s for s in items if s.season == season], base)) for season in seasons],
        "calibration": calibration(items),
    }
