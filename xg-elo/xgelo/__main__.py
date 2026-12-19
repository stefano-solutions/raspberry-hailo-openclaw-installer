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


def _update(conn, args) -> int:
    from .sources import understat
    db.init(conn)
    now = current_season()
    if args.seasons:
        seasons = _seasons_arg(args.seasons)
    elif args.all or not conn.execute("SELECT 1 FROM matches LIMIT 1").fetchone():
        seasons = list(range(config.FIRST_SEASON, now + 1))
    else:
        seasons = update_seasons(conn, now, date.today().month)
    rows, failed = understat.import_seasons(seasons)
    if not rows:
        print("Keine Daten von Understat erhalten – Datenbank unverändert. Netzwerk/Erreichbarkeit von "
              "understat.com prüfen oder Daten per 'import-csv' laden.", file=sys.stderr)
        return 2
    with db.transaction(conn):
        stats = store_matches(conn, rows)
        db.set_meta(conn, "imported_at", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    print(f"Import: {stats['inserted']} neu, {stats['updated']} geändert, {stats['unchanged']} unverändert")
    if stats["unknown_names"]:
        print("Unbekannte Vereinsnamen (Anzeige 1:1): " + ", ".join(stats["unknown_names"]))
    _fetch_second_division(conn, print)
    engine.compute(conn)
    if failed:
        print("Nicht geladen: " + ", ".join(f"{s}/{(s + 1) % 100:02d}" for s in failed)
              + " – fehlende Saisons holt der nächste Lauf nach.", file=sys.stderr)
        return 1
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
    skipped: list[int] = []
    rows = csvsource.parse_csv(csvsource.read_text(args.file), source=args.source, skipped=skipped)
    if skipped:
        lines = ", ".join(map(str, skipped[:10])) + (" …" if len(skipped) > 10 else "")
        print(f"{len(skipped)} Zeile(n) ohne lesbares Datum oder Verein übersprungen (Zeile {lines})",
              file=sys.stderr)
    if not rows:
        raise RuntimeError(f"Keine Spiele in {args.file} gefunden")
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
    pr = sub.add_parser("probe", help="Understat testen, ohne etwas zu speichern")
    pr.add_argument("--season", type=int, help="Startjahr, Standard: aktuelle Saison")
    pr.set_defaults(fn=cmd_probe)
    c = sub.add_parser("import-csv", help="xG-Daten aus CSV importieren")
    c.add_argument("file")
    c.add_argument("--source", default="csv")
    c.add_argument("--no-compute", action="store_true")
    c.set_defaults(fn=cmd_import_csv)
    sub.add_parser("compute", help="Ratings neu berechnen").set_defaults(fn=cmd_compute)
    b = sub.add_parser("backup", help="Sicherung der Datenbank (eine pro Tag)")
    b.add_argument("--dir", help=f"Zielverzeichnis, Standard: {config.BACKUP_DIR}")
    b.add_argument("--keep", type=int, default=config.BACKUP_KEEP, help="so viele Tage aufheben")
    b.set_defaults(fn=cmd_backup)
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
