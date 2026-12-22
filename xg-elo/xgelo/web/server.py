"""HTTP service (stdlib ThreadingHTTPServer). Every request opens its own
read-only SQLite connection, so `xgelo update` can write at the same time."""

import csv
import gzip
import io
import json
import re
import sqlite3
import urllib.parse
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .. import config, db, kicktipp, teams
from . import queries, render

STATIC = Path(__file__).resolve().parent / "static"
CONTENT_TYPES = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8"}
# the tips may be read by the visitor's browser on Kicktipp's pages, nothing else
KICKTIPP_CORS = {"Access-Control-Allow-Origin": "https://www.kicktipp.de", "Access-Control-Allow-Methods": "GET",
                 "Access-Control-Allow-Private-Network": "true"}
BUCKET_KEYS = [f"R:{a}-{b}" for a in config.BUCKET_LABELS for b in config.BUCKET_LABELS]


def _csv(rows: list[list], header: list[str]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _r(x, digits=2):
    return "" if x is None else round(x, digits)


class Handler(BaseHTTPRequestHandler):
    server_version = "xgelo"
    db_path: str = str(config.DB_PATH)
    quiet = False

    def log_message(self, fmt, *args):  # quieter journal
        if not self.quiet and not self.path.startswith("/static/"):
            super().log_message(fmt, *args)

    def send(self, status: int, body: bytes, ctype: str, cache: str = "no-cache", extra: dict | None = None) -> None:
        compressible = ctype.startswith("text/") or "json" in ctype or "javascript" in ctype
        gz = compressible and len(body) > 1400 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gz:
            body = gzip.compress(body, compresslevel=6)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if compressible:
            self.send_header("Vary", "Accept-Encoding")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def html(self, text: str, status: int = 200) -> None:
        self.send(status, text.encode("utf-8"), "text/html; charset=utf-8")

    def do_HEAD(self):
        self.do_GET()

    def do_OPTIONS(self):
        """Browsers ask before a public page may read from a private address."""
        known = self.path.split("?")[0] == "/api/kicktipp.json"
        self.send(204 if known else 404, b"", "text/plain", extra=KICKTIPP_CORS if known else None)

    def base_url(self) -> str:
        """The address the visitor used; https behind `tailscale serve`."""
        host = self.headers.get("Host") or ""
        if not re.fullmatch(r"[A-Za-z0-9.-]+(:\d+)?|\[[0-9a-fA-F:]+\](:\d+)?", host):
            host = "localhost"
        return ("https" if self.headers.get("X-Forwarded-Proto") == "https" else "http") + "://" + host

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if path.startswith("/static/"):
            return self.static(path[len("/static/"):])
        if path == "/healthz":
            return self.send(200, b"ok\n", "text/plain; charset=utf-8")
        try:
            conn = db.connect(self.db_path, readonly=True)
        except sqlite3.OperationalError:
            return self.html(render.empty_page({}), 200)
        try:
            try:
                meta = queries.meta(conn)
            except sqlite3.OperationalError:
                return self.html(render.empty_page({}), 200)
            return self.route(conn, path, q, meta)
        except BrokenPipeError:
            pass
        except Exception as exc:  # show a readable error instead of a dropped connection
            self.log_error("error on %s: %r", path, exc)
            self.html(render.page("Fehler", f"<h1>Fehler</h1><pre>{render.h(repr(exc))}</pre>", "", {}), 500)
        finally:
            conn.close()

    def route(self, conn, path: str, q: dict, meta: dict):
        if path == "/":
            return self.html(render.ranking_page(conn, meta, q.get("datum")))
        if path == "/spiele":
            return self.html(render.matches_page(conn, meta, q.get("saison"), q.get("verein")))
        if path == "/vorschau":
            return self.html(render.fixtures_page(conn, meta))
        if path == "/duell":
            return self.html(render.duel_page(conn, meta, q.get("heim"), q.get("gast")))
        if path == "/tabelle":
            return self.html(render.table_page(conn, meta, q.get("saison")))
        if path == "/aufstieg":
            return self.html(render.transitions_page(conn, meta))
        if path == "/fakten":
            return self.html(render.facts_page(conn, meta, q.get("saison")))
        if path == "/kicktipp":
            return self.html(render.kicktipp_page(conn, meta))
        if path == "/kicktipp/eintragen":
            return self.html(render.kicktipp_fill_page(meta, self.base_url()))
        if path == "/kicktipp/widget":
            return self.html(render.widget_page(meta, self.base_url()))
        if path == "/kicktipp.ics":
            return self.send(200, render.calendar(conn, self.base_url()).encode("utf-8"), "text/calendar; charset=utf-8")
        if path == "/kicktipp.user.js":
            return self.send(200, render.fill_userscript(self.base_url()).encode("utf-8"), CONTENT_TYPES[".js"])
        if path == "/system":
            return self.html(render.system_page(conn, meta))
        if path == "/api":
            return self.html(render.api_page(meta))
        m = re.fullmatch(r"/spiel/([\w:.-]+)", path)
        if m:
            page = render.match_page(conn, meta, m.group(1))
            return self.html(page) if page else self.not_found(meta)
        m = re.fullmatch(r"/verein/([a-z0-9-]+)", path)
        if m:
            page = render.team_page(conn, meta, m.group(1), q.get("ab"), q.get("saison"))
            return self.html(page) if page else self.not_found(meta)
        if path.startswith("/api/"):
            return self.api(conn, path[len("/api/"):], q, meta)
        return self.not_found(meta)

    def not_found(self, meta):
        self.html(render.page("Nicht gefunden", "<h1>Nicht gefunden</h1><p><a href='/'>Zur Rangliste</a></p>",
                              "", meta), 404)

    def static(self, name: str):
        f = (STATIC / name).resolve()
        if STATIC not in f.parents or not f.is_file():
            return self.send(404, b"not found", "text/plain")
        self.send(200, f.read_bytes(), CONTENT_TYPES.get(f.suffix, "application/octet-stream"),
                  cache="public, max-age=86400")

    # --- CSV API (ClubElo style) -------------------------------------------------
    def api(self, conn, rest: str, q: dict, meta: dict):
        csv_type = "text/csv; charset=utf-8"
        if rest == "status.json":
            fresh = meta.get("freshness") or {}
            body = json.dumps({**{k: meta.get(k) for k in ("computed_at", "imported_at", "hfa", "warnings",
                                                            "iterations", "seasons")},
                               "overdue_matches": fresh.get("overdue"), "stale": fresh.get("stale"),
                               "missing_seasons": fresh.get("missing", []),
                               "played_without_xg": fresh.get("unrated", 0)},
                              ensure_ascii=False)
            return self.send(200, body.encode("utf-8"), "application/json; charset=utf-8")
        if rest == "widget.json":             # read by static/widget.js on the iPhone
            body = json.dumps(render.widget_data(conn, meta), ensure_ascii=False)
            return self.send(200, body.encode("utf-8"), "application/json; charset=utf-8", cache="no-store")
        if rest == "kicktipp.json":           # read by static/kicktipp-fill.js on kicktipp.de
            advice = (db.get_meta(conn, "kicktipp") or {}).get("advice") or {}
            tips, clubs = [], set()
            for r in queries.fixtures(conn):
                if r["id"] in advice:
                    tip, source = kicktipp.final_tip(advice[r["id"]], r["kickoff"])
                    tips.append({"kickoff": r["kickoff"], "home": r["home"], "away": r["away"], "tip": tip, "source": source})
                    clubs.update((r["home"], r["away"]))
            body = json.dumps({"tips": tips, "clubs": teams.spellings(clubs)}, ensure_ascii=False)
            return self.send(200, body.encode("utf-8"), "application/json; charset=utf-8", cache="no-store",
                             extra=KICKTIPP_CORS)
        if rest in ("rangliste.csv",) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", rest):
            raw = rest if rest[0].isdigit() else q.get("datum")
            on = queries.parse_day(raw) if raw else date.today().isoformat()
            if on is None:
                return self.send(400, "Ungültiges Datum, erwartet wird JJJJ-MM-TT.\n".encode("utf-8"),
                                 "text/plain; charset=utf-8")
            rows = queries.ranking(conn, on)
            return self.send(200, _csv([[r["rank"], r["name"], "GER", 1, _r(r["elo"]), r["since"], r["until"]]
                                        for r in rows], ["Rank", "Club", "Country", "Level", "Elo", "From", "To"]),
                             csv_type)
        m = re.fullmatch(r"verein/([a-z0-9-]+)\.csv", rest)
        if m or (rest and "/" not in rest and rest not in ("spiele.csv", "vorschau.csv", "Fixtures", "duelle.csv", "kicktipp.csv")):
            key = m.group(1) if m else teams.resolve(rest)[0]
            t = queries.team(conn, key)
            if t is None:
                return self.send(404, b"unknown club\n", "text/plain; charset=utf-8")
            rows = [["None", t["name"], "GER", 1, _r(r["elo"]), r["from"], r["to"]]
                    for r in queries.history_intervals(conn, key)]
            return self.send(200, _csv(rows, ["Rank", "Club", "Country", "Level", "Elo", "From", "To"]), csv_type)
        if rest == "spiele.csv":
            season = int(q["saison"]) if q.get("saison", "").isdigit() else None
            rows = []
            for r in queries.matches(conn, season=season):
                n = len(config.BUCKET_LABELS)
                grid = r["buckets"] if r["buckets"] and len(r["buckets"]) == n else [[None] * n] * n
                b = [v for row in grid for v in row]
                rows.append([r["kickoff"][:10], r["home_name"], r["away_name"], _r(r["xg_home"]), _r(r["xg_away"]),
                             r["xr_home"], r["xr_away"], _r(r["elo_home"], 1), _r(r["elo_away"], 1), _r(r["hfa"], 1),
                             _r(r["e_home"], 4), _r(r["p_home"], 4), _r(r["p_draw"], 4), _r(r["p_away"], 4),
                             *[_r(v, 4) for v in b], _r(r["delta"], 2)])
            header = ["Date", "Home", "Away", "xG_Home", "xG_Away", "xR_Home", "xR_Away", "Elo_Home", "Elo_Away",
                      "HFA", "EloPct", "P_Home", "P_Draw", "P_Away", *BUCKET_KEYS, "dElo"]
            return self.send(200, _csv(rows, header), csv_type)
        if rest == "duelle.csv":
            rows = []
            for r in sorted(queries.pairings(conn), key=lambda r: (r["home_name"], r["away_name"])):
                b = [v for row in r["buckets"] for v in row]
                rows.append([r["home_name"], r["away_name"], _r(r["elo_home"], 1), _r(r["elo_away"], 1),
                             _r(r["hfa"], 1), _r(r["e_home"], 4), _r(r["p_home"], 4), _r(r["p_draw"], 4),
                             _r(r["p_away"], 4), *[_r(v, 4) for v in b]])
            header = ["Home", "Away", "Elo_Home", "Elo_Away", "HFA", "EloPct", "P_Home", "P_Draw", "P_Away",
                      *BUCKET_KEYS]
            return self.send(200, _csv(rows, header), csv_type)
        if rest in ("vorschau.csv", "Fixtures"):
            rows = []
            for r in queries.fixtures(conn):
                if r["buckets"] is None:
                    continue
                b = [v for row in r["buckets"] for v in row]
                rows.append([r["kickoff"][:10], "GER", r["home_name"], r["away_name"], _r(r["p_home"], 4),
                             _r(r["p_draw"], 4), _r(r["p_away"], 4), *[_r(v, 4) for v in b]])
            header = ["Date", "Country", "Home", "Away", "P_Home", "P_Draw", "P_Away", *BUCKET_KEYS]
            return self.send(200, _csv(rows, header), csv_type)
        if rest == "kicktipp.csv":
            advice = (db.get_meta(conn, "kicktipp") or {}).get("advice") or {}
            rows = [[r["kickoff"][:10], r["home_name"], r["away_name"], f'{a["tip"][0]}:{a["tip"][1]}', _r(a["ev"], 3),
                     _r(a["p_tendency"], 4), _r(a["p_home"], 4), _r(a["p_draw"], 4), _r(a["p_away"], 4),
                     f'{a["favourite"][0]}:{a["favourite"][1]}', _r(a["favourite_ev"], 3),
                     render.local_time(r["kickoff"])[11:] if r["timed"] else "",
                     f'{mk["tip"][0]}:{mk["tip"][1]}' if mk else "", _r(mk["ev"], 3) if mk else ""]
                    for r in queries.fixtures(conn) for a in [advice.get(r["id"])] if a for mk in [a.get("market")]]
            header = ["Date", "Home", "Away", "Tip", "ExpectedPoints", "P_Tendency", "P_Home", "P_Draw", "P_Away",
                      "FavouriteTip", "FavouriteExpectedPoints", "KickoffGermanTime", "MarketTip", "MarketExpectedPoints"]
            return self.send(200, _csv(rows, header), csv_type)
        return self.send(404, b"unknown endpoint\n", "text/plain; charset=utf-8")


def make_server(host: str, port: int, db_path: str, quiet: bool = False) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"db_path": db_path, "quiet": quiet})
    return ThreadingHTTPServer((host, port), handler)


def serve(host: str, port: int, db_path: str) -> None:
    srv = make_server(host, port, db_path)
    print(f"xG-Elo läuft auf http://{host}:{port}/ (Datenbank {db_path})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
