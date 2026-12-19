"""Promotion and relegation in a closed Bundesliga-only system.

There are no 2. Bundesliga xG data, so a promoted club has no rating of its
own. Rule of this project: a promoted club takes over the Elo of a relegated
club, matched by place - the best-placed promoted club gets the rating of the
best-placed relegated club, and so on (2. BL 1st <-> best relegated club).
XGELO_INHERIT_ORDER=best_to_worst pairs the 2. BL champion with the last-placed
club instead.
"""

import json
from dataclasses import dataclass

from . import config, teams


@dataclass
class Transition:
    season: int                   # season the promoted club joins
    promoted: str
    promoted_pos: int | None      # final 2. Bundesliga position
    relegated: str | None
    relegated_pos: int | None     # final Bundesliga position
    source: str                   # curated | openligadb | unverified
    note: str = ""
    elo: float | None = None      # filled in by the engine


def load_curated() -> dict[int, dict]:
    data: dict[int, dict] = {}
    for path in (config.PROMOTIONS_FILE, config.PROMOTIONS_LOCAL_FILE):
        if path.exists():
            for key, value in json.loads(path.read_text(encoding="utf-8")).items():
                if not key.startswith("_"):
                    data[int(key)] = value
    return data


def real_table(conn, season: int) -> list[str]:
    """Final real Bundesliga table (points, goal difference, goals). Real goals
    are used for nothing else than this ordering."""
    stats: dict[str, list[int]] = {}
    for r in conn.execute(
            "SELECT home, away, goals_home, goals_away FROM matches "
            "WHERE season = ? AND goals_home IS NOT NULL AND goals_away IS NOT NULL", (season,)):
        for team, gf, ga in ((r["home"], r["goals_home"], r["goals_away"]),
                             (r["away"], r["goals_away"], r["goals_home"])):
            s = stats.setdefault(team, [0, 0, 0])
            s[0] += 3 if gf > ga else 1 if gf == ga else 0
            s[1] += gf - ga
            s[2] += gf
    return sorted(stats, key=lambda t: (-stats[t][0], -stats[t][1], -stats[t][2], t))


def second_division_order(conn, season: int) -> list[str]:
    rows = conn.execute("SELECT team FROM second_division WHERE season = ? ORDER BY position",
                        (season,)).fetchall()
    return [teams.resolve(r["team"])[0] for r in rows]


def _change(season: int) -> str:
    return f"Wechsel in die Saison {season}/{(season + 1) % 100:02d}"


def _names(keys) -> str:
    return ", ".join(sorted(teams.resolve(k)[1] for k in keys)) or "keine"


def resolve(conn, seasons: list[int], members: dict[int, set], warn=print) -> dict[int, list[Transition]]:
    curated = load_curated()
    result: dict[int, list[Transition]] = {}
    for prev, season in zip(seasons, seasons[1:]):
        promoted = members[season] - members[prev]
        relegated = members[prev] - members[season]
        if not promoted and not relegated:
            continue
        note = ""
        cur = curated.get(season)
        if cur and {k for k, _ in cur["promoted"]} == promoted and {k for k, _ in cur["relegated"]} == relegated:
            prom = [(k, pos) for k, pos in sorted(cur["promoted"], key=lambda x: x[1])]
            rel = [(k, pos) for k, pos in sorted(cur["relegated"], key=lambda x: x[1])]
            source, note = "curated", cur.get("note", "")
        else:
            if cur:
                warn(f"{_change(season)}: Die hinterlegten Auf- und Absteiger passen nicht zu den Spielen "
                     f"(dort aufgestiegen: {_names(promoted)}; abgestiegen: {_names(relegated)}). "
                     f"Die Zuordnung wird automatisch bestimmt.")
            table = real_table(conn, prev)
            pos_of = {t: i + 1 for i, t in enumerate(table)}
            rel = sorted(((t, pos_of.get(t)) for t in relegated), key=lambda x: (x[1] or 99, x[0]))
            order = second_division_order(conn, prev)
            if order and promoted <= set(order):
                prom = sorted(((t, order.index(t) + 1) for t in promoted), key=lambda x: x[1])
                source = "openligadb"
            else:
                prom = [(t, None) for t in sorted(promoted)]
                source = "unverified"
                warn(f"{_change(season)}: Platzierung von {_names(promoted)} in der 2. Liga unbekannt, "
                     f"Reihenfolge unbestätigt. Das Update holt sie von OpenLigaDB, sonst von Hand "
                     f"in promotions.local.json eintragen.")
        if config.INHERIT_ORDER == "best_to_worst":
            # alternative reading: the 2. BL champion takes the rating of the last-placed club
            rel = list(reversed(rel))
        elif config.INHERIT_ORDER != "best_to_best":
            raise ValueError(f"unknown XGELO_INHERIT_ORDER={config.INHERIT_ORDER!r}")
        pairs = []
        for i, (team, ppos) in enumerate(prom):
            rteam, rpos = rel[i] if i < len(rel) else (None, None)
            pairs.append(Transition(season, team, ppos, rteam, rpos, source, note))
        if len(rel) > len(prom):
            warn(f"{_change(season)}: mehr Absteiger als Aufsteiger in den Daten – Datenlücke?")
        result[season] = pairs
    return result
