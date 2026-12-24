"""Command line: python3 -m xgelo <command>"""

import argparse
import os
import sys
from contextlib import closing
from datetime import date, datetime, timezone

from . import config, db, engine
from .sources import missing_seasons, season_of, store_matches


def _seasons_arg(text: str) -> list[int]:
    if "-" in text:
        a, b = text.split("-", 1)
        return list(range(int(a), int(b) + 1))
    return [int(x) for x in text.split(",")]


def current_season() -> int:
    return season_of(date.today().isoformat())


def cmd_init(args) -> int:
    with closing(db.connect(args.db)) as conn:
        db.init(conn)
    print(f"Datenbank bereit: {args.db}")
    return 0


def _fetch_second_division(conn, log) -> None:
    """Fetch final 2. Bundesliga tables for transitions not covered by the curated file."""
    from . import promotions
    from .sources import openligadb
    curated = promotions.load_curated()
    seasons = [r[0] for r in conn.execute("SELECT DISTINCT season FROM matches ORDER BY season")]
    for season in seasons:
        prev = season - 1
        if prev not in seasons or season in curated:
            continue
        if conn.execute("SELECT 1 FROM second_division WHERE season = ?", (prev,)).fetchone():
            continue
        try:
            names = openligadb.fetch_second_division_table(prev)
        except Exception as exc:  # network or format problem: keep going, engine warns
            log(f"OpenLigaDB 2. Liga {prev}/{(prev + 1) % 100:02d} nicht verfügbar: {exc}")
            continue
        with db.transaction(conn):
            conn.executemany(
                "INSERT OR REPLACE INTO second_division(season, position, team, source) VALUES(?,?,?,?)",
                [(prev, i + 1, n, "openligadb") for i, n in enumerate(names)])
        log(f"OpenLigaDB 2. Liga {prev}/{(prev + 1) % 100:02d}: {len(names)} Vereine")


def update_seasons(conn, now: int, month: int) -> list[int]:
    """Seasons for a normal update run: the current one first (in July/August also
    the previous one, for late corrections), then every season without a single
    match yet. A first import that broke off therefore completes itself on the
    next runs, and an old gap can never block the current season."""
    recent = [now, now - 1] if month in (7, 8) else [now]
    return recent + [s for s in missing_seasons(conn, now) if s not in recent]


def cmd_update(args) -> int:
    with closing(db.connect(args.db)) as conn:
        return _update(conn, args)


def _label(season: int) -> str:
    return f"{season}/{(season + 1) % 100:02d}"


def gather(seasons: list[int], now: int, log=print) -> tuple[list, list[int], bool]:
    """Rows for `seasons` from every free source, best first: Understat, for what it
    did not deliver Understat's copies in the web archive, and for the running season
    without live data the OpenLigaDB fixture list (real results, no xG). Returns
    (rows, seasons without Understat data, whether the fixture list was loaded)."""
    from .sources import openligadb, understat, wayback
    rows, failed = understat.import_seasons(seasons, log=log)
    if failed and config.USE_WAYBACK:
        log("Understat lieferte " + ", ".join(map(_label, failed)) + " nicht – versuche Kopien im Webarchiv.")
        archived, failed = wayback.import_seasons(failed, log=log)
        rows += archived
    live_now = any(r.season == now and r.source == "understat" for r in rows)
    schedule = False
    if now in seasons and not live_now and config.USE_OPENLIGADB_FIXTURES:
        try:
            fixtures = openligadb.parse_matches(openligadb.fetch_matches(now), now)
        except Exception as exc:   # network or format: the other rows still count
            log(f"OpenLigaDB-Spielplan {_label(now)} nicht verfügbar: {exc}")
        else:
            # The archive copy is weeks old: its open games give way to the current
            # fixture list, its played games (with xG) stay.
            rows = [r for r in rows if r.season != now or r.is_result] + fixtures
            played = sum(f.goals_home is not None for f in fixtures)
            log(f"OpenLigaDB {_label(now)}: Spielplan mit {len(fixtures)} Spielen, {played} davon gespielt "
                "(echte Tore, ohne xG)")
            schedule = True
    return rows, failed, schedule


def last_season_schedule(conn, now: int, log=print) -> int:
    """Real dates and scores of last season's games known only from an old archive copy
    (no score, a placeholder kickoff), from OpenLigaDB. They are needed to find the games
    on xgscore.io. Nothing is fetched once every game of that season has its score."""
    from . import manual
    from .sources import openligadb
    prev = now - 1
    gaps = [r for r in manual.played_without_xg(conn, season=prev) if r["goals_home"] is None]
    if not gaps or not config.USE_OPENLIGADB_FIXTURES:
        return 0
    try:
        fixtures = openligadb.parse_matches(openligadb.fetch_matches(prev), prev)
    except Exception as exc:   # network or format: xgscore.io still tries the known dates
        log(f"OpenLigaDB-Spielplan {_label(prev)} nicht verfügbar: {exc}")
        return 0
    with db.transaction(conn):
        store_matches(conn, [f for f in fixtures if f.goals_home is not None])
    fixed = len(gaps) - sum(r["goals_home"] is None for r in manual.played_without_xg(conn, season=prev))
    log(f"OpenLigaDB {_label(prev)}: Termin und Ergebnis für {fixed} von {len(gaps)} Spielen ohne xG")
    return fixed


def _update(conn, args) -> int:
    db.init(conn)
    now = current_season()
    if args.seasons:
        seasons = _seasons_arg(args.seasons)
    elif args.all or not conn.execute("SELECT 1 FROM matches LIMIT 1").fetchone():
        seasons = list(range(config.FIRST_SEASON, now + 1))
    else:
        seasons = update_seasons(conn, now, date.today().month)
    rows, failed, schedule = gather(seasons, now)
    if not rows:
        print("Keine Daten erhalten – Datenbank unverändert. Erreichbarkeit von understat.com, "
              "web.archive.org und api.openligadb.de prüfen oder Daten per 'import-csv' laden.", file=sys.stderr)
        return 2
    with db.transaction(conn):
        stats = store_matches(conn, rows)
        db.set_meta(conn, "imported_at", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    print(f"Import: {stats['inserted']} neu, {stats['updated']} geändert, {stats['unchanged']} unverändert")
    if stats["unknown_names"]:
        print("Unbekannte Vereinsnamen (Anzeige 1:1): " + ", ".join(stats["unknown_names"]))
    if config.USE_XGTABLES:
        # finished seasons: Understat's own xG from xgtables.io for gaps and xgscore.io values
        from .sources import xgtables
        for past in range(config.FIRST_SEASON, now):
            try:
                xgtables.fill(conn, past)
            except Exception as exc:     # a changed file: the rest of the update still counts
                print(f"xgtables.io: {exc}", file=sys.stderr)
    if config.USE_XGSCORE and now in seasons:
        from .sources import xgscore
        last_season_schedule(conn, now)
        try:
            xgscore.fill(conn, now, earlier=[now - 1])   # last season: games after the last archive copy
        except Exception as exc:     # a site that changed: the rest of the update still counts
            print(f"xgscore.io: {exc}", file=sys.stderr)
    _fetch_second_division(conn, print)
    if config.USE_OPENLIGADB_FIXTURES:
        from .sources import openligadb
        openligadb.fill_matchdays(conn)
    from .sources import odds
    try:
        odds.update(conn, now)
    except Exception as exc:         # odds are an extra: the update still counts
        print(f"Quoten: {exc}", file=sys.stderr)
    engine.compute_if_changed(conn)
    from . import kicktipp
    kicktipp.record_tips(conn)
    if failed:
        from . import manual
        rest = [s for s in failed if not (s == now and schedule)]
        open_games = len(manual.played_without_xg(conn, season=now)) if now in failed and schedule else 0
        if open_games:
            print(f"{_label(now)}: {open_games} gespielte Spiele noch ohne xG (Spielplan und echte Ergebnisse "
                  "von OpenLigaDB). Sie kommen mit dem nächsten Lauf oder per 'python3 -m xgelo xg'.",
                  file=sys.stderr)
        if not rest and not open_games:
            return 0
        if rest:
            print("Nicht geladen: " + ", ".join(map(_label, rest))
                  + " – fehlende Saisons holt der nächste Lauf nach.", file=sys.stderr)
        return 1
    return 0


def cmd_odds(args) -> int:
    """Odds shortly before kickoff; run by xgelo-odds.timer every 5 minutes."""
    from . import kicktipp
    from .sources import odds
    with closing(db.connect(args.db)) as conn:
        db.init(conn)
        if odds.before_kickoff(conn, current_season()):
            print(f"Markt-Tipps erneuert: {kicktipp.refresh_market(conn)} Spiele")
            kicktipp.record_tips(conn)
    return 0


def cmd_probe(args) -> int:
    """Fetch one season from Understat without touching the database: checks the
    connection, the data format and the club-name mapping before the first import."""
    from . import teams
    from .sources import understat
    season = args.season or current_season()
    rows = understat.parse_matches(understat.fetch_season(season), season)
    if not rows:
        raise RuntimeError(f"Understat lieferte für {season}/{(season + 1) % 100:02d} keine Spiele")
    played = [r for r in rows if r.is_result]
    names = sorted({r.home_name for r in rows} | {r.away_name for r in rows})
    unknown = [n for n in names if not teams.resolve(n)[3]]
    print(f"Understat {season}/{(season + 1) % 100:02d}: {len(rows)} Spiele, {len(played)} mit xG, "
          f"{len(rows) - len(played)} offen, {len(names)} Vereine")
    print(f"Zeitraum: {min(r.kickoff for r in rows)[:10]} bis {max(r.kickoff for r in rows)[:10]}")
    if played:
        last = max(played, key=lambda r: r.kickoff)
        print(f"Letztes Spiel mit xG: {last.kickoff[:10]} {teams.resolve(last.home_name)[1]} – "
              f"{teams.resolve(last.away_name)[1]} xG {last.xg_home:.2f}:{last.xg_away:.2f}")
    for n in names:
        print(f"  {n:<28} -> {teams.resolve(n)[0]}{'   (UNBEKANNT)' if n in unknown else ''}")
    if unknown:
        print("Unbekannte Namen bitte in xgelo/teams.py ergänzen: " + ", ".join(unknown), file=sys.stderr)
        return 1
    print("OK – Format und Vereinsnamen passen.")
    return 0


def cmd_import_csv(args) -> int:
    from .sources import csvsource
    from .sources.http import Client
    mapping = csvsource.parse_mapping(args.map)
    client = Client()
    rows = []
    for name in args.files:
        skipped: list[int] = []
        report: dict = {}
        found = csvsource.parse_csv(csvsource.read_text(name, client), source=args.source,
                                    skipped=skipped, mapping=mapping, report=report)
        if skipped:
            lines = ", ".join(map(str, skipped[:10])) + (" …" if len(skipped) > 10 else "")
            what = "Datum, Verein oder Heim/Auswärts" if report.get("layout") == "team" else "Datum oder Verein"
            print(f"{name}: {len(skipped)} Zeile(n) ohne lesbares {what} übersprungen (Zeile {lines})",
                  file=sys.stderr)
        if report.get("other_leagues"):
            other = report["other_leagues"]
            labels = ", ".join(sorted(other, key=other.get, reverse=True)[:6])
            print(f"{name}: {sum(other.values())} Zeile(n) anderer Wettbewerbe übersprungen ({labels})",
                  file=sys.stderr)
        if report.get("no_xg"):
            print(f"{name}: {report['no_xg']} Zeile(n) ohne xG übersprungen (noch nicht gespielt "
                  "oder ohne Daten)", file=sys.stderr)
        if report.get("unpaired"):
            print(f"{name}: {report['unpaired']} Zeile(n) ohne eindeutige Gegenseite übersprungen "
                  "(gleicher Anstoß, xG = xGA des Gegners)", file=sys.stderr)
        if report.get("layout") == "team" and found:
            print(f"{name}: eine Zeile je Verein und Spiel – {len(found)} Spiel"
                  f"{'' if len(found) == 1 else 'e'} daraus gebildet")
        if not found:
            raise RuntimeError(f"Keine Spiele in {name} gefunden")
        if len(args.files) > 1:
            played = sum(r.is_result for r in found)
            print(f"{name}: {len(found)} Spiel{'' if len(found) == 1 else 'e'}, {played} mit xG")
        rows.extend(found)
    with closing(db.connect(args.db)) as conn:
        db.init(conn)
        with db.transaction(conn):
            stats = store_matches(conn, rows)
        print(f"CSV-Import: {stats['inserted']} neu, {stats['updated']} geändert, "
              f"{stats['unchanged']} unverändert"
              + (f" – {stats['same_match']} davon über Saison und Paarung einem vorhandenen Spiel "
                 "zugeordnet" if stats["same_match"] else ""))
        if stats["unknown_names"]:
            print("Unbekannte Vereinsnamen (Anzeige 1:1): " + ", ".join(stats["unknown_names"]))
        if not args.no_compute:
            engine.compute(conn)
    return 0


def cmd_backup(args) -> int:
    from . import backup
    path = backup.snapshot(args.db, args.dir or config.BACKUP_DIR, args.keep)
    if path is None:
        print(f"Keine Datenbank unter {args.db} – nichts zu sichern.")
        return 0
    count = len(list(path.parent.glob(backup.PATTERN)))
    print(f"Sicherung: {path} ({path.stat().st_size // 1024} kB), {count} tägliche Sicherung(en) vorhanden")
    return 0


def cmd_check(args) -> int:
    """Integrity check, e.g. after a power cut; runs before every service start."""
    from . import backup
    state = backup.check(args.db or config.DB_PATH, config.BACKUP_DIR, repair=args.repair)
    print({"ok": "Datenbank in Ordnung", "missing": "Noch keine Datenbank (erster Start)",
           "repaired": "Datenbank aus der Sicherung wiederhergestellt – der nächste update holt den Rest",
           "damaged": "Datenbank beschädigt" + ("" if args.repair else " – reparieren mit: check --repair")}[state])
    return 1 if state == "damaged" else 0


def cmd_restore(args) -> int:
    from . import backup
    count, safety = backup.restore(args.db, args.file, config.BACKUP_DIR)
    if safety:
        print(f"Bisheriger Stand gesichert: {safety}")
    print(f"Wiederhergestellt: {count} Spiele mit xG aus {args.file}")
    return 0


def cmd_export(args) -> int:
    from . import backup
    conn = db.connect(args.db, readonly=True)
    try:
        if args.file in (None, "-"):
            n = backup.export_csv(conn, sys.stdout)
        else:
            with open(args.file, "w", encoding="utf-8", newline="") as fh:
                n = backup.export_csv(conn, fh)
    finally:
        conn.close()
    print(f"Export: {n} Spiele" + (f" nach {args.file}" if args.file not in (None, "-") else ""), file=sys.stderr)
    return 0


def cmd_compute(args) -> int:
    with closing(db.connect(args.db)) as conn:
        db.init(conn)
        engine.compute(conn)
    return 0


def cmd_status(args) -> int:
    conn = db.connect(args.db, readonly=True)
    try:
        return _status(conn, args.db)
    finally:
        conn.close()


def _status(conn, path) -> int:
    n = conn.execute("SELECT COUNT(*), SUM(is_result) FROM matches").fetchone()
    print(f"Datenbank: {path}")
    print(f"Spiele: {n[0]} gesamt, {n[1] or 0} mit xG")
    for key in ("imported_at", "computed_at", "hfa", "iterations"):
        print(f"{key}: {db.get_meta(conn, key)}")
    from .web import queries
    fresh = queries.freshness(conn)
    if fresh["missing"]:   # first: the cause of most other warnings in that case
        print(f"WARNUNG: Es fehlen Saisons: {queries.season_list(fresh['missing'])} – das nächste "
              "Update lädt sie nach.")
    if fresh["stale"]:
        print(f"WARNUNG: Daten nicht aktuell – {fresh['overdue']} Spiele seit {fresh['overdue_since'][:10]} "
              f"ohne xG, letzter erfolgreicher Abruf: {fresh['imported_at'] or 'nie'}")
    elif fresh["unrated"]:
        print(f"WARNUNG: {fresh['unrated']} gespielte Spiele seit {fresh['unrated_since'][:10]} ohne xG "
              "(keine xG-Quelle erreichbar) – nachtragen mit 'python3 -m xgelo xg' oder 'import-csv'.")
    for w in db.get_meta(conn, "warnings", []) or []:
        print("WARNUNG:", w)
    rep = queries.forecast_report(conn)
    if rep:
        t = rep["total"]
        mode = "ohne Blick in die Zukunft" if rep["walk_forward"] else "Histogramm aus allen Spielen"
        print(f"Prognosegüte ab {rep['from_season']}/{(rep['from_season'] + 1) % 100:02d} ({t.n} Spiele, {mode}): "
              f"Tendenz {t.hit:.0%} getroffen (ohne Elo {t.hit_base:.0%}), RPS {t.rps:.3f} "
              f"(ohne Elo {t.rps_base:.3f}, {t.rps_gain:+.0%})")
    for row in queries.ranking(conn)[:10]:
        print(f"{row['rank']:>2}. {row['name']:<28} {row['elo']:7.1f}")
    return 0


def cmd_xg(args) -> int:
    """xG by hand: one game straight from the command line, or every played game
    without xG one after another."""
    from . import manual
    season = args.season or current_season()
    with closing(db.connect(args.db)) as conn:
        db.init(conn)
        if args.text:
            if args.values:
                raise RuntimeError("Entweder --text oder HEIM GAST XG_HEIM XG_GAST, nicht beides")
            entered = _xg_from_text(conn, args, season)
        elif args.values:
            if len(args.values) != 4:
                raise RuntimeError("Erwartet: HEIM GAST XG_HEIM XG_GAST, z. B. xg Bayern Dortmund 1,8 0,6")
            home, away, xg_home, xg_away = args.values
            pair = manual.parse_pair(f"{xg_home} {xg_away}")
            if pair is None:
                raise RuntimeError(f"xG „{xg_home}“ und „{xg_away}“ nicht lesbar – zwei Zahlen von 0 bis "
                                   f"{manual.MAX_XG:g}, z. B. 1,8 0,6")
            row = manual.find_match(conn, season, home, away)
            before = (f" (vorher {row['xg_home']:.2f}:{row['xg_away']:.2f}, Quelle {row['source']})"
                      if row["is_result"] else "")
            with db.transaction(conn):
                manual.set_xg(conn, row["id"], *pair)
            print(f"{manual.describe(row)}  xG {pair[0]:.2f}:{pair[1]:.2f} eingetragen{before}")
            entered = 1
        else:
            rows = manual.played_without_xg(conn, season=None if args.all_seasons else season)
            if not rows:
                print("Alle gespielten Spiele haben xG-Werte.")
                return 0
            if args.list:
                for row in rows:
                    print(manual.describe(row))
                return 0
            if not sys.stdin.isatty():
                raise RuntimeError("Die Abfrage Spiel für Spiel braucht ein Terminal. Ohne Terminal: "
                                   "xg HEIM GAST XG_HEIM XG_GAST oder import-csv")
            entered = manual.ask(conn, rows)
            print(f"{entered} Spiel{'' if entered == 1 else 'e'} eingetragen.")
        if entered and not args.no_compute:
            engine.compute(conn)
    return 0


def _xg_from_text(conn, args, season: int) -> int:
    """xG for every game in copied text (a results list from any site), after a preview."""
    from . import manual
    if args.text == "-":
        text = sys.stdin.read()
    else:
        try:
            with open(args.text, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError as exc:
            raise RuntimeError(f"Textdatei nicht lesbar: {args.text} ({exc.strerror or exc})") from exc
    todo, notes = manual.plan_from_text(conn, text, season)
    for note in notes:
        print(note, file=sys.stderr)
    if not todo:
        print("Keine neuen xG-Werte für gespielte Spiele im Text gefunden.")
        return 0
    for row, xh, xa in todo:
        print(f"{manual.describe(row)}  xG {xh:.2f}:{xa:.2f}")
    count = f"{len(todo)} Spiel{'' if len(todo) == 1 else 'e'}"
    if not args.yes:
        if args.text == "-" or not sys.stdin.isatty():
            print(f"Nichts gespeichert – {count} gefunden. Prüfen und mit --yes übernehmen.")
            return 0
        if input(f"{count} übernehmen? [j/N] ").strip().lower() not in ("j", "ja", "y", "yes"):
            print("Nichts gespeichert.")
            return 0
    with db.transaction(conn):
        for row, xh, xa in todo:
            manual.set_xg(conn, row["id"], xh, xa)
    print(f"{count} eingetragen.")
    return len(todo)


def cmd_teams(args) -> int:
    """Canonical club keys (needed for promotions.local.json)."""
    with closing(db.connect(args.db, readonly=True)) as conn:
        rows = conn.execute("SELECT t.key, t.name, MIN(s.season), MAX(s.season) FROM teams t "
                            "LEFT JOIN team_seasons s ON s.team = t.key GROUP BY t.key ORDER BY t.name").fetchall()
    for r in rows:
        span = f"{r[2]}/{(r[2] + 1) % 100:02d} – {r[3]}/{(r[3] + 1) % 100:02d}" if r[2] is not None else "–"
        print(f"{r[0]:<28} {r[1]:<28} {span}")
    return 0


def cmd_serve(args) -> int:
    from .web.server import serve
    serve(args.host, args.port, args.db)
    return 0


def cmd_run(args) -> int:
    """Web page plus the regular updates in one process: for machines without systemd."""
    from . import scheduler
    from .web.server import serve
    scheduler.Updater(args.db).start()
    serve(args.host, args.port, args.db)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="xgelo", description="xG-Elo Bundesliga")
    p.add_argument("--db", default=str(config.DB_PATH), help="SQLite-Datei")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="Datenbank anlegen").set_defaults(fn=cmd_init)
    u = sub.add_parser("update", help="xG von Understat holen und neu berechnen")
    u.add_argument("--seasons", help="z. B. 2020-2026 oder 2023,2024 (Startjahre)")
    u.add_argument("--all", action="store_true", help="alle Saisons ab XGELO_FIRST_SEASON neu holen")
    u.set_defaults(fn=cmd_update)
    sub.add_parser("quoten", help="Quoten lesen, wenn in der nächsten Stunde ein Spiel beginnt").set_defaults(fn=cmd_odds)
    pr = sub.add_parser("probe", help="Understat testen, ohne etwas zu speichern")
    pr.add_argument("--season", type=int, help="Startjahr, Standard: aktuelle Saison")
    pr.set_defaults(fn=cmd_probe)
    c = sub.add_parser("import-csv", help="xG-Daten aus CSV-Dateien oder -Links importieren")
    c.add_argument("files", nargs="+", metavar="DATEI_ODER_LINK")
    c.add_argument("--source", default="csv")
    c.add_argument("--map", help="Spalten von Hand zuordnen, z. B. \"xg_home=Heim xG,xg_away=Gast xG\"")
    c.add_argument("--no-compute", action="store_true")
    c.set_defaults(fn=cmd_import_csv)
    x = sub.add_parser("xg", help="xG von Hand eintragen (gespielte Spiele ohne xG)")
    x.add_argument("values", nargs="*", metavar="HEIM GAST XG_HEIM XG_GAST",
                   help="ein Spiel direkt, z. B. Bayern Dortmund 1,8 0,6; ohne Angabe: Abfrage Spiel für Spiel")
    x.add_argument("--season", type=int, help="Startjahr, Standard: aktuelle Saison")
    x.add_argument("--all-seasons", action="store_true", help="auch ältere Saisons abfragen")
    x.add_argument("--list", action="store_true", help="nur auflisten, nichts abfragen")
    x.add_argument("--text", metavar="DATEI", help="xG aus kopiertem Text einer Ergebnisliste lesen ('-' = Eingabe)")
    x.add_argument("--yes", action="store_true", help="bei --text ohne Rückfrage übernehmen")
    x.add_argument("--no-compute", action="store_true")
    x.set_defaults(fn=cmd_xg)
    sub.add_parser("compute", help="Ratings neu berechnen").set_defaults(fn=cmd_compute)
    b = sub.add_parser("backup", help="Sicherung der Datenbank (eine pro Tag)")
    b.add_argument("--dir", help=f"Zielverzeichnis, Standard: {config.BACKUP_DIR}")
    b.add_argument("--keep", type=int, default=config.BACKUP_KEEP, help="so viele Tage aufheben")
    b.set_defaults(fn=cmd_backup)
    ck = sub.add_parser("check", help="Datenbank prüfen (z. B. nach einem Stromausfall)")
    ck.add_argument("--repair", action="store_true",
                    help="beschädigte Datenbank durch die neueste intakte Sicherung ersetzen")
    ck.set_defaults(fn=cmd_check)
    r = sub.add_parser("restore", help="Datenbank aus einer Sicherung wiederherstellen")
    r.add_argument("file")
    r.set_defaults(fn=cmd_restore)
    e = sub.add_parser("export", help="alle Spiele als CSV (Format von import-csv)")
    e.add_argument("file", nargs="?", help="Zieldatei, ohne Angabe: Standardausgabe")
    e.set_defaults(fn=cmd_export)
    sub.add_parser("status", help="Kurzer Überblick").set_defaults(fn=cmd_status)
    sub.add_parser("teams", help="Vereins-Schlüssel auflisten").set_defaults(fn=cmd_teams)
    s = sub.add_parser("serve", help="Webseite starten")
    s.add_argument("--host", default=config.HOST)
    s.add_argument("--port", type=int, default=config.PORT)
    s.set_defaults(fn=cmd_serve)
    rn = sub.add_parser("run", help="Webseite und Aktualisierung (07:20, 23:40) in einem Prozess, ohne systemd")
    rn.add_argument("--host", default=config.HOST)
    rn.add_argument("--port", type=int, default=config.PORT)
    rn.set_defaults(fn=cmd_run)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except RuntimeError as exc:  # expected failures (no data, unreachable source): no traceback
        print(f"Fehler: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:  # output piped into head & co.: stop quietly
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1


if __name__ == "__main__":
    sys.exit(main())
