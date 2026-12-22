"""Runs the whole history in chronological order and stores every derived
number (ratings, probabilities, history) in the database."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path

from . import config, db, evaluate, model, promotions


@dataclass
class Game:
    id: str
    season: int
    kickoff: str
    home: str
    away: str
    is_result: bool
    xg_home: float | None
    xg_away: float | None

    @property
    def date(self) -> str:
        return self.kickoff[:10]


@dataclass
class Simulation:
    elo: dict = field(default_factory=dict)
    tilt: dict = field(default_factory=dict)
    hfa: float = config.HFA_START
    calcs: list = field(default_factory=list)
    history: list = field(default_factory=list)
    samples: list = field(default_factory=list)
    hfa_history: list = field(default_factory=list)
    fixtures: list = field(default_factory=list)


def load_games(conn) -> list[Game]:
    rows = conn.execute(
        "SELECT id, season, kickoff, home, away, is_result, xg_home, xg_away FROM matches "
        "WHERE season >= ? ORDER BY kickoff, id", (config.FIRST_SEASON,)).fetchall()
    return [Game(r["id"], r["season"], r["kickoff"], r["home"], r["away"], bool(r["is_result"]),
                 r["xg_home"], r["xg_away"]) for r in rows]


def simulate(games: list[Game], seasons: list[int], members: dict, transitions: dict,
             hist: model.Histogram, predict: bool, names: dict | None = None,
             refit: bool = False, predict_from: int | None = None, start: dict | None = None,
             start_notes: dict | None = None) -> Simulation:
    """One chronological pass. refit=True is the walk-forward mode of the forecast
    evaluation: at the start of every season the histogram is re-estimated from the
    games of this pass so far, so no forecast depends on a later result.
    predict_from limits the forecasts of played games to that season on.
    start: Elo of clubs in the first season (others start at config.START_ELO)."""
    sim = Simulation()
    names = names or {}
    by_season = defaultdict(list)
    for g in games:
        by_season[g.season].append(g)

    start_elo = start
    for idx, season in enumerate(seasons):
        start = f"{season}-07-01"
        if refit and idx > 0 and sim.samples:
            hist = model.Histogram.build(sim.samples)
        if idx == 0:
            for t in sorted(members[season]):
                sim.elo[t], sim.tilt[t] = (start_elo or {}).get(t, config.START_ELO), config.TILT_START
                sim.history.append((t, start, sim.elo[t], sim.tilt[t], "start", None,
                                    (start_notes or {}).get(t, "Startwert")))
        else:
            prev = seasons[idx - 1]
            for t in sorted(members[prev] - members[season]):
                sim.history.append((t, start, sim.elo[t], sim.tilt[t], "relegated", None,
                                    f"Abstieg nach {prev}/{(prev + 1) % 100:02d}"))
            trans = transitions.get(season, [])
            fallback = [sim.elo[t] for t in members[prev] - members[season]] or [config.START_ELO]
            for tr in trans:
                inherited = sim.elo[tr.relegated] if tr.relegated else sum(fallback) / len(fallback)
                tr.elo = inherited
                sim.elo[tr.promoted], sim.tilt[tr.promoted] = inherited, config.TILT_START
                source = (f"{names.get(tr.relegated, tr.relegated)} (Platz {tr.relegated_pos})" if tr.relegated
                          else "Mittel der Absteiger")
                sim.history.append((tr.promoted, start, inherited, config.TILT_START, "promoted", None,
                                    f"Aufstieg: übernimmt Elo von {source}"))
            for t in sorted(members[season]):
                if t not in sim.elo:
                    sim.elo[t], sim.tilt[t] = config.START_ELO, config.TILT_START
                    sim.history.append((t, start, sim.elo[t], sim.tilt[t], "start", None,
                                        "Startwert (ohne Auf-/Abstiegszuordnung)"))

        for date, day in groupby(by_season[season], key=lambda g: g.date):
            day_sum = 0.0
            played = False
            for g in day:
                if not g.is_result:
                    sim.fixtures.append(g)
                    continue
                played = True
                eh, ea = sim.elo[g.home], sim.elo[g.away]
                th, ta = sim.tilt[g.home], sim.tilt[g.away]
                dr = eh - ea + sim.hfa
                gh, ga = model.round_half_up(g.xg_home), model.round_half_up(g.xg_away)
                d_1x2, norm, delta = model.rating_change(dr, gh, ga, hist)
                base_total = hist.exp_total(dr)
                calc = {
                    "match_id": g.id, "elo_home": eh, "elo_away": ea, "hfa": sim.hfa, "dr": dr,
                    "e_home": model.expected(dr), "tilt_home": th, "tilt_away": ta,
                    "xr_home": gh, "xr_away": ga, "result": model.result_value(gh, ga),
                    "d_1x2": d_1x2, "norm": norm, "delta": delta,
                    "elo_home_post": eh + delta, "elo_away_post": ea - delta,
                }
                if predict and (predict_from is None or season >= predict_from):
                    calc.update(model.predict(dr, th, ta, hist))
                sim.calcs.append(calc)
                sim.samples.append((dr, gh, ga))
                sim.elo[g.home], sim.elo[g.away] = eh + delta, ea - delta
                sim.tilt[g.home] = model.update_tilt(th, ta, gh + ga, base_total)
                sim.tilt[g.away] = model.update_tilt(ta, th, gh + ga, base_total)
                day_sum += delta
                for t in (g.home, g.away):
                    sim.history.append((t, date, sim.elo[t], sim.tilt[t], "match", g.id, None))
            if played:
                # ClubElo: HFA is adjusted daily, HFA += sum(dElo) * 0.075
                sim.hfa += day_sum * config.HFA_UPDATE_RATE
                sim.hfa_history.append((date, sim.hfa))

    if predict:
        # Upcoming games are predicted with today's ratings, like ClubElo's fixtures.
        for g in sim.fixtures:
            eh, ea = sim.elo[g.home], sim.elo[g.away]
            th, ta = sim.tilt[g.home], sim.tilt[g.away]
            dr = eh - ea + sim.hfa
            calc = {"match_id": g.id, "elo_home": eh, "elo_away": ea, "hfa": sim.hfa, "dr": dr,
                    "e_home": model.expected(dr), "tilt_home": th, "tilt_away": ta}
            calc.update(model.predict(dr, th, ta, hist))
            sim.calcs.append(calc)
    return sim


def pairings(sim: Simulation, clubs, hist: model.Histogram) -> list[dict]:
    """Forecast for every ordered pairing of clubs with the final ratings, tilts and
    HFA of the simulation - exactly what a scheduled game between them would get."""
    out = []
    for home in clubs:
        for away in clubs:
            if home == away:
                continue
            eh, ea = sim.elo[home], sim.elo[away]
            th, ta = sim.tilt[home], sim.tilt[away]
            dr = eh - ea + sim.hfa
            row = {"home": home, "away": away, "elo_home": eh, "elo_away": ea, "hfa": sim.hfa, "dr": dr,
                   "e_home": model.expected(dr), "tilt_home": th, "tilt_away": ta}
            row.update(model.predict(dr, th, ta, hist))
            out.append(row)
    return out


# settings that change no computed number
_NO_INPUT = {"ODDS_API_KEY", "ODDS_HOURS_BEFORE", "ODDS_LEAD_MINUTES", "ODDS_MIN_CREDITS", "HOST", "PORT", "USER_AGENT", "HTTP_TIMEOUT", "BACKUP_KEEP",
             "OVERDUE_HOURS", "STALE_IMPORT_HOURS"}


def fingerprint(conn) -> str:
    """Hash of everything compute() depends on: the stored games, 2. Bundesliga tables
    and season odds, the model settings, the curated files and the program itself. Not
    in it: 'stand' odds readings (see kicktipp.refresh_market)."""
    acc = hashlib.sha256()
    for sql in ("SELECT id, season, kickoff, home, away, is_result, xg_home, xg_away, goals_home, goals_away "
                "FROM matches ORDER BY id",
                "SELECT key, name FROM teams ORDER BY key",
                "SELECT season, position, team FROM second_division ORDER BY season, position",
                "SELECT match_id, kind, source, p_home, p_draw, p_away, p_over FROM odds "
                "WHERE kind <> 'stand' ORDER BY match_id, kind, source, taken_at"):
        for row in conn.execute(sql):
            acc.update(repr(tuple(row)).encode())
        acc.update(b"|")
    for name, value in sorted(vars(config).items()):
        if name.isupper() and name not in _NO_INPUT and not name.startswith("USE_") and not isinstance(value, Path):
            acc.update(f"{name}={value!r};".encode())
    for path in [config.PROMOTIONS_FILE, config.PROMOTIONS_LOCAL_FILE, config.START_TABLES_FILE,
                 *sorted(Path(__file__).parent.glob("*.py"))]:
        acc.update(path.read_bytes() if path.exists() else b"-")
        acc.update(b"|")
    return acc.hexdigest()


def compute_if_changed(conn, log=print) -> bool:
    """compute(), unless nothing it depends on changed since the last one; then only the
    market tips follow the new odds readings. Returns whether it computed."""
    from . import kicktipp
    models = (db.get_meta(conn, "kicktipp") or {}).get("models") or {}
    if "error" in models or db.get_meta(conn, "inputs") != fingerprint(conn):
        compute(conn, log)
        return True
    n = kicktipp.refresh_market(conn)
    log(f"Keine neuen Spieldaten – Ratings bleiben (Markt-Tipps: {n} Spiele)")
    for msg in db.get_meta(conn, "warnings", []) or []:
        log("WARNUNG: " + msg)
    return False


def compute(conn, log=print) -> dict:
    games = load_games(conn)
    if not games:
        raise RuntimeError("Keine Spiele in der Datenbank - zuerst `xgelo update` ausführen.")
    seasons = sorted({g.season for g in games})
    members = {s: set() for s in seasons}
    for g in games:
        members[g.season].update((g.home, g.away))
    warnings: list[str] = []

    def warn(msg: str) -> None:
        warnings.append(msg)
        log("WARNUNG: " + msg)

    stored: dict[tuple, int] = {}
    for g in games:
        stored[(g.season, g.home, g.away)] = stored.get((g.season, g.home, g.away), 0) + 1
    names = {r["key"]: r["name"] for r in conn.execute("SELECT key, name FROM teams")}
    for s in seasons:
        if len(members[s]) != 18:
            warn(f"Saison {s}/{(s + 1) % 100:02d}: {len(members[s])} Vereine statt 18")
        twice = [(h, a) for (season, h, a), n in stored.items() if season == s and n > 1]
        if twice:
            h, a = twice[0]
            warn(f"Saison {s}/{(s + 1) % 100:02d}: {len(twice)} Paarung(en) mehrfach in der Datenbank "
                 f"(z. B. {names.get(h, h)} – {names.get(a, a)}), sie zählen mehrfach in die Wertung")
    transitions = promotions.resolve(conn, seasons, members, warn)
    from . import startvalues
    start, start_notes = startvalues.start_ratings(seasons[0], members[seasons[0]])
    seed = {"start": start or None, "start_notes": start_notes}

    hist = model.Histogram.default()
    previous = None
    iterations = 0
    for iterations in range(1, config.FIT_MAX_ITER + 1):
        sim = simulate(games, seasons, members, transitions, hist, predict=False, names=names, **seed)
        hist = model.Histogram.build(sim.samples)
        if previous is not None:
            change = max(abs(sim.elo[t] - previous.get(t, sim.elo[t])) for t in sim.elo)
            log(f"Iteration {iterations}: max. Änderung {change:.3f} Elo")
            if change < config.FIT_TOLERANCE:
                break
        previous = dict(sim.elo)

    # Forecast evaluation without hindsight (walk-forward). It runs before the final
    # pass, because simulate() records the inherited Elo on the transition objects.
    season_of = {g.id: g.season for g in games}
    eval_from = evaluate.start_season(g.season for g in games if g.is_result)
    walk = simulate(games, seasons, members, transitions, model.Histogram.default(), predict=True,
                    names=names, refit=True, predict_from=eval_from, **seed)

    sim = simulate(games, seasons, members, transitions, hist, predict=True, names=names, **seed)
    pairs = pairings(sim, sorted(members[seasons[-1]]), hist)
    forecast = {name: evaluate.to_json(evaluate.report(_scored_rows(s.calcs, season_of), eval_from))
                if eval_from is not None else None for name, s in (("walk_forward", walk), ("in_sample", sim))}
    _store(conn, sim, seasons, members, transitions, hist, warnings, iterations, pairs, forecast)
    played = sum(1 for c in sim.calcs if "xr_home" in c)
    log(f"Berechnet: {played} Spiele, {len(sim.fixtures)} offene Partien, HFA {sim.hfa:.1f}")
    return {"games": played, "fixtures": len(sim.fixtures), "hfa": sim.hfa,
            "iterations": iterations, "warnings": warnings}


def _scored_rows(calcs: list[dict], season_of: dict) -> list[dict]:
    return [{**c, "season": season_of[c["match_id"]]} for c in calcs if "xr_home" in c]


def _store(conn, sim: Simulation, seasons, members, transitions, hist, warnings, iterations, pairs,
           forecast=None) -> None:
    db.init(conn)  # databases from older versions get new tables (pairings)
    with db.transaction(conn):
        for table in ("match_calc", "team_history", "team_seasons", "transitions", "hfa_history", "pairings"):
            conn.execute(f"DELETE FROM {table}")
        conn.executemany(
            "INSERT INTO pairings(home, away, elo_home, elo_away, hfa, dr, e_home, tilt_home, tilt_away, "
            "exp_total, p_home, p_draw, p_away, buckets, top_scores) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(p["home"], p["away"], p["elo_home"], p["elo_away"], p["hfa"], p["dr"], p["e_home"], p["tilt_home"],
              p["tilt_away"], p["exp_total"], p["p_home"], p["p_draw"], p["p_away"], json.dumps(p["buckets"]),
              json.dumps(p["top_scores"])) for p in pairs])
        for c in sim.calcs:
            conn.execute(
                "INSERT INTO match_calc(match_id, elo_home, elo_away, hfa, dr, e_home, tilt_home, "
                "tilt_away, exp_total, p_home, p_draw, p_away, buckets, top_scores, xr_home, xr_away, "
                "result, d_1x2, norm, delta, elo_home_post, elo_away_post) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (c["match_id"], c["elo_home"], c["elo_away"], c["hfa"], c["dr"], c["e_home"],
                 c["tilt_home"], c["tilt_away"], c["exp_total"], c["p_home"], c["p_draw"],
                 c["p_away"], json.dumps(c["buckets"]), json.dumps(c["top_scores"]),
                 c.get("xr_home"), c.get("xr_away"), c.get("result"), c.get("d_1x2"),
                 c.get("norm"), c.get("delta"), c.get("elo_home_post"), c.get("elo_away_post")))
        conn.executemany(
            "INSERT INTO team_history(team, date, seq, elo, tilt, kind, match_id, note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            [(t, d, i, e, tl, k, m, n) for i, (t, d, e, tl, k, m, n) in enumerate(sim.history)])
        conn.executemany("INSERT INTO team_seasons(season, team) VALUES(?, ?)",
                         [(s, t) for s in seasons for t in sorted(members[s])])
        for trs in transitions.values():
            for tr in trs:
                conn.execute(
                    "INSERT INTO transitions(season, promoted, promoted_pos, relegated, relegated_pos, "
                    "elo, source, note) VALUES(?,?,?,?,?,?,?,?)",
                    (tr.season, tr.promoted, tr.promoted_pos, tr.relegated, tr.relegated_pos,
                     tr.elo if tr.elo is not None else config.START_ELO, tr.source, tr.note))
        conn.executemany("INSERT INTO hfa_history(date, hfa) VALUES(?, ?)", sim.hfa_history)
        db.set_meta(conn, "hfa", sim.hfa)
        db.set_meta(conn, "computed_at", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        db.set_meta(conn, "warnings", warnings)
        db.set_meta(conn, "iterations", iterations)
        db.set_meta(conn, "histogram", {"games": hist.n_games, "source": hist.source,
                                        "support": list(hist.support), "curve": hist.outcome_curve()})
        db.set_meta(conn, "seasons", seasons)
        db.set_meta(conn, "forecast", forecast)
        from . import kicktipp      # tips for /kicktipp from the xG-result probabilities just written
        db.set_meta(conn, "kicktipp", kicktipp.compute(conn, hist))
        db.set_meta(conn, "inputs", fingerprint(conn))
