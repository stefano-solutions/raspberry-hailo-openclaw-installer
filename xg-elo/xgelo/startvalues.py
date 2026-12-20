"""Start ratings of the first season, from the real table of the season before.

With every club at START_ELO the ratings need years to settle (Bayern and the
relegation candidates start level). The final table of the season before the first
xG season says a lot already: the goal difference per game, scaled by
config.START_PER_GOAL Elo, around START_ELO. Promoted clubs take the value of a
relegated club, best with best, like in every later season.

The scale (150 Elo per goal of difference per game) is the slope of this database's
season-end ratings over the real goal difference per game, 2019/20 to 2024/25
(r = 0.93). With these start values the forecasts of 2014/15 are about as good as
in later seasons; from 2016/17 on the start values no longer change any forecast.
"""

import json

from . import config, teams


def load(path=None) -> dict:
    try:
        return json.loads((path or config.START_TABLES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def start_ratings(first_season: int, clubs: set[str], tables: dict | None = None) -> tuple[dict, dict]:
    """({club: Elo}, {club: note}) for the clubs of the first season, or ({}, {})
    without a table for the season before (or with XGELO_START_TABLE=0)."""
    if not config.START_FROM_TABLE:
        return {}, {}
    tables = load() if tables is None else tables
    entry = tables.get(str(first_season - 1))
    if not entry or not entry.get("bl1"):
        return {}, {}
    label = f"{first_season - 1}/{first_season % 100:02d}"
    value, note = {}, {}
    for pos, name, gf, ga, n in entry["bl1"]:
        key = teams.resolve(name)[0]
        value[key] = config.START_PER_GOAL * (gf - ga) / n
        note[key] = f"Startwert aus der Tabelle {label}: Platz {pos}, Tordifferenz {gf - ga:+d}"
    # relegated clubs, best first, hand their value to the promoted ones, champion first
    relegated = [teams.resolve(r[1])[0] for r in sorted(entry["bl1"], key=lambda r: r[0])
                 if teams.resolve(r[1])[0] not in clubs]
    promoted = [teams.resolve(r[1])[0] for r in sorted(entry.get("bl2", []), key=lambda r: r[0])
                if teams.resolve(r[1])[0] in clubs]
    for p, r in zip(promoted, relegated):
        value[p] = value[r]
        note[p] = f"Startwert: Aufsteiger, übernimmt den Wert von {teams.display_name(r)} ({label})"
    value = {k: v for k, v in value.items() if k in clubs}
    if len(value) < len(clubs) // 2:
        return {}, {}
    missing = [c for c in clubs if c not in value]
    shift = config.START_ELO - sum(value.values()) / len(value)
    out = {k: v + shift for k, v in value.items()}
    for c in missing:                                   # not in the table: the plain start value
        out[c] = config.START_ELO
    return out, {k: note[k] for k in out if k in note}
