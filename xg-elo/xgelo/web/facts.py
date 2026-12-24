"""Records and facts of the rated seasons (the /fakten page), in the spirit of
ClubElo's country summary: peak moments, the top clubs' course, Elo won and lost,
plus what xG adds: upsets, lopsided xG results, luck, streaks, xG champions."""

from collections import defaultdict

from .. import config
from . import queries


def _periods(conn) -> list[int]:
    return [s for s in queries.seasons(conn) if s >= config.DISPLAY_FROM_SEASON]


def played(conn, seasons: list[int]) -> list[dict]:
    rows = []
    for s in seasons:
        rows += [m for m in queries.matches(conn, season=s, played=True) if m["xr_home"] is not None]
    return rows


def peaks(conn, seasons: list[int], limit: int = 12, lowest: bool = False) -> list[dict]:
    """Every club's highest (or lowest) Elo after a game in the period, the most extreme
    first, with the game that led there."""
    lo, hi = f"{seasons[0]}-07-01", f"{seasons[-1] + 1}-07-01"
    names = queries.team_names(conn)
    sign = -1 if lowest else 1
    best: dict = {}
    for team, day, elo, mid in conn.execute(
            "SELECT team, date, elo, match_id FROM team_history WHERE kind = 'match' AND date >= ? AND date < ? ORDER BY seq",
            (lo, hi)):
        if team not in best or sign * elo > sign * best[team][1]:
            best[team] = (day, elo, mid)
    top = sorted(best.items(), key=lambda x: -sign * x[1][1])[:limit]
    return [{"key": t, "name": names[t]["name"], "date": d, "elo": e, "match": queries.match(conn, mid)}
            for t, (d, e, mid) in top]


def elo_change(conn, seasons: list[int]) -> list[dict]:
    """Elo won or lost in the period: first rating in it to the last (per club)."""
    lo, hi = f"{seasons[0]}-07-01", f"{seasons[-1] + 1}-07-01"
    names = queries.team_names(conn)
    first, last, games = {}, {}, defaultdict(int)
    for team, kind, elo in conn.execute(
            "SELECT team, kind, elo FROM team_history WHERE date >= ? AND date < ? ORDER BY seq", (lo, hi)):
        first.setdefault(team, elo)
        last[team] = elo
        games[team] += kind == "match"
    return sorted(({"key": t, "name": names[t]["name"], "from": first[t], "to": last[t], "change": last[t] - first[t],
                    "games": games[t]} for t in first if games[t]), key=lambda r: -r["change"])


def upsets(rows: list[dict], limit: int = 10) -> list[dict]:
    """xG-result wins of the side with the smallest chance to win before the game."""
    out = []
    for m in rows:
        if m["p_home"] is None or m["xr_home"] == m["xr_away"]:
            continue
        p = m["p_home"] if m["xr_home"] > m["xr_away"] else m["p_away"]
        out.append({**m, "p_win": p})
    return sorted(out, key=lambda m: m["p_win"])[:limit]


def biggest_swings(rows: list[dict], limit: int = 10) -> list[dict]:
    return sorted(rows, key=lambda m: -abs(m["delta"] or 0))[:limit]


def lopsided(rows: list[dict], limit: int = 10) -> list[dict]:
    return sorted(rows, key=lambda m: (-abs(m["xr_home"] - m["xr_away"]), -abs(m["xg_home"] - m["xg_away"])))[:limit]


def top_xg(rows: list[dict], limit: int = 10) -> list[dict]:
    """Highest xG of one team in a game."""
    out = [(m["xg_home"], m["home"], m) for m in rows] + [(m["xg_away"], m["away"], m) for m in rows]
    return [{"xg": v, "team": t, **m} for v, t, m in sorted(out, key=lambda x: -x[0])[:limit]]


def luck(rows: list[dict], limit: int = 10) -> list[dict]:
    """Real result against the xG tendency, the clearest cases first (xG difference)."""
    sign = lambda x: (x > 0) - (x < 0)
    out = [m for m in rows if m["goals_home"] is not None and m["goals_away"] is not None
           and sign(m["goals_home"] - m["goals_away"]) != sign(m["xr_home"] - m["xr_away"])
           and m["xr_home"] != m["xr_away"]]
    return sorted(out, key=lambda m: -abs(m["xg_home"] - m["xg_away"]))[:limit]


def streaks(rows: list[dict], limit: int = 8) -> dict:
    """Longest runs per club in the period: without an xG-result defeat, and of xG-result wins."""
    games = defaultdict(list)
    for m in rows:
        for team, own, other in ((m["home"], m["xr_home"], m["xr_away"]), (m["away"], m["xr_away"], m["xr_home"])):
            games[team].append((m["kickoff"], own - other, m))
    names = {m["home"]: m["home_name"] for m in rows} | {m["away"]: m["away_name"] for m in rows}
    result = {"unbeaten": [], "wins": []}
    for kind, ok in (("unbeaten", lambda d: d >= 0), ("wins", lambda d: d > 0)):
        runs = []
        for team, gs in games.items():
            gs.sort(key=lambda g: g[0])
            cur, start = 0, None
            best = (0, None, None)
            for kickoff, d, m in gs:
                if ok(d):
                    if cur == 0:
                        start = kickoff
                    cur += 1
                    if cur > best[0]:
                        best = (cur, start, kickoff)
                else:
                    cur = 0
            if best[0]:
                runs.append({"key": team, "name": names[team], "length": best[0], "from": best[1], "to": best[2]})
        result[kind] = sorted(runs, key=lambda r: -r["length"])[:limit]
    return result


def champions(conn, seasons: list[int]) -> list[dict]:
    """Per season: top of the xG table against the real champion (most real points)."""
    out = []
    for s in seasons:
        table = queries.xg_table(conn, s)
        if not table or not table[0]["games"]:
            continue
        real = max(table, key=lambda r: (r["real_pts"], r["gf"] - r["ga"]))
        out.append({"season": s, "xg": table[0], "real": real, "complete": all(r["real_games"] == r["games"] for r in table),
                    "games": max(r["games"] for r in table)})
    return out


def season_records(conn, seasons: list[int], limit: int = 5) -> list[dict]:
    """Most xG points in one season (full seasons only)."""
    rows = []
    for s in seasons:
        for r in queries.xg_table(conn, s):
            if r["games"] >= 34:
                rows.append({**r, "season": s})
    return sorted(rows, key=lambda r: (-r["pts"], -(r["gf"] - r["ga"])))[:limit]


def period(conn, season: str | None) -> tuple[list[int], int | None]:
    """(seasons, selected season or None for all rated seasons)."""
    valid = _periods(conn)
    try:
        sel = int(season) if season and season != "alle" else None
    except ValueError:
        sel = None
    if sel not in valid:
        sel = None
    return ([sel] if sel else valid), sel
