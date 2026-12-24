"""HTML pages. Plain string building, no template engine (stdlib only)."""

import hashlib
import json
import re
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from html import escape as h
from pathlib import Path

from .. import __version__, config, db, kicktipp, manual, promotions, teams
from ..model import round_half_up
from ..sources import odds
from . import charts, facts, queries

WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
NAV = [("/", "Rangliste"), ("/kicktipp", "Kicktipp"), ("/spiele", "Spiele"), ("/vorschau", "Vorschau"), ("/duell", "Duelle"),
       ("/tabelle", "xG-Tabelle"), ("/fakten", "Fakten"),
       ("/aufstieg", "Auf- & Abstieg"), ("/system", "System"), ("/api", "API")]
BUCKETS = config.BUCKET_LABELS
# where the xG of a game come from
XG_SOURCES = {"understat": "Understat", "understat-archiv": "Understat (Kopie im Webarchiv)",
              "understat-xgtables": "Understat (Archiv von xgtables.io)",
              "xgscore.io": "xgscore.io", "manuell": "von Hand eingetragen", "csv": "CSV-Import"}
# pages that show the "data incomplete" notes to visitors; the details are on /system
NOTICE_PAGES = ("/", "/spiele")


def source_label(source: str | None) -> str:
    return XG_SOURCES.get(source or "", source or "unbekannt")


def real_score(m: dict) -> str | None:
    """The real result of a game, "2:1", or None if not known."""
    if m.get("goals_home") is None or m.get("goals_away") is None:
        return None
    return f'{m["goals_home"]}:{m["goals_away"]}'


def _asset_token() -> str:
    """Cache buster for /static: changes whenever a static file changes."""
    digest = hashlib.sha256()
    for f in sorted((Path(__file__).resolve().parent / "static").iterdir()):
        if f.is_file():
            digest.update(f.name.encode() + b"\0" + f.read_bytes())
    return digest.hexdigest()[:12]


ASSET_TOKEN = _asset_token()
# Stylesheet and script go into every page: no second request that a browser could
# block or upgrade (seen with iPhone Safari over Tailscale: the page came, its stylesheet
# not). /static/ still serves the files.
_STATIC = Path(__file__).resolve().parent / "static"
INLINE_CSS = (_STATIC / "style.css").read_text(encoding="utf-8")
REMIND_MINUTES = 50                          # calendar entry before kickoff; the odds are read at 60
WIDGET_JS = (_STATIC / "widget.js").read_text(encoding="utf-8")
SCRIPTABLE_FILL_JS = (_STATIC / "scriptable-fill.js").read_text(encoding="utf-8")
FILL_JS = (_STATIC / "kicktipp-fill.js").read_text(encoding="utf-8")
INLINE_JS = (_STATIC / "app.js").read_text(encoding="utf-8")


# --- formatting --------------------------------------------------------------
def num(x: float | None) -> str:
    if x is None:
        return "–"
    v = round_half_up(x)
    return f"−{abs(v)}" if v < 0 else str(v)


def delta(x: float | None, digits: int = 0) -> str:
    if x is None:
        return '<span class="d0">–</span>'
    v = round(x, digits) if digits else round_half_up(x)
    if v == 0:
        return '<span class="d0">±0</span>'
    text = f"{abs(v):.{digits}f}" if digits else str(abs(v))
    return f'<span class="{"dp" if v > 0 else "dn"}">{"+" if v > 0 else "−"}{text}</span>'


def pct(p: float | None) -> str:
    return "–" if p is None else f"{round_half_up(p * 100)}%"


def tilt_pct(t: float | None) -> str:
    if t is None:
        return "–"
    return dec((t - 1) * 100, 1, sign=True) + " %"


def date_de(iso: str, weekday: bool = True) -> str:
    d = date.fromisoformat(iso[:10])
    s = d.strftime("%d.%m.%Y")
    return f"{WEEKDAYS[d.weekday()]} {s}" if weekday else s


def local_time(utc: str) -> str:
    """'2026-12-22 08:29:49' (UTC) -> '22.12.2026 09:29' in German time."""
    dt = datetime.strptime(utc[:16], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return dt.astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")
    except Exception:                       # no time zone data installed
        return dt.strftime("%d.%m.%Y %H:%M") + " UTC"


def when_de(m: dict) -> str:
    """Date of a game, with the kickoff in German time where it is fixed (queries.fixtures)."""
    day = date_de(m["kickoff"])
    return f'{day} · {local_time(m["kickoff"])[11:]}' if m.get("timed") else day


def season_label(s: int) -> str:
    return queries.season_label(s)


def dec(x: float, digits: int, sign: bool = False) -> str:
    """German decimal: comma, typographic minus, optional plus sign (±0 for zero)."""
    v = round(x, digits)
    text = f"{abs(v):.{digits}f}".replace(".", ",")
    if v == 0:
        return ("±" if sign else "") + text
    return ("−" if v < 0 else "+" if sign else "") + text


def _signed(x: float) -> str:
    return dec(x, 1, sign=True)


def de(v: float) -> str:
    """A parameter as written in German (0,075)."""
    return str(v).replace(".", ",")


def team_link(key: str, name: str) -> str:
    return f'<a class="club" href="/verein/{h(key)}">{h(name)}</a>'


def xg(v: float | None) -> str:
    return "–" if v is None else f"{v:.2f}".replace(".", ",")


# --- components --------------------------------------------------------------
def _heat(p: float) -> str:
    """Fill strength of a probability cell (0..1). Saturates at 40 %, which is above
    anything but the most lopsided single xG result."""
    return f"{min(p / 0.4, 1.0):.3f}"


def grid_labels(n: int) -> tuple:
    """Row/column labels of a stored grid: 0 … n-2 and X (a grid computed by an
    older version may be smaller than today's)."""
    return tuple(str(i) for i in range(n - 1)) + ("X",)


def prob_grid(buckets, actual: tuple | None = None, big: bool = False) -> str:
    if not buckets:
        return ""
    n = len(buckets)
    labels = grid_labels(n)
    hit = (min(actual[0], n - 1), min(actual[1], n - 1)) if actual else None
    cls = "pg big" if big else "pg"
    rows = [f'<table class="{cls}"><thead><tr><th class="corner">{"Heim↓ Gast→" if big else ""}</th>'
            + "".join(f"<th>{b}</th>" for b in labels) + "</tr></thead><tbody>"]
    for i in range(n):
        cells = []
        for j in range(n):
            p = buckets[i][j]
            mark = " hit" if hit == (i, j) else ""
            cells.append(f'<td class="c{mark}" style="--p:{_heat(p)}" '
                         f'title="xG-Ergebnis {labels[i]}:{labels[j]}: {pct(p)}">{round_half_up(p * 100)}</td>')
        rows.append(f"<tr><th>{labels[i]}</th>{''.join(cells)}</tr>")
    rows.append("</tbody></table>")
    return "".join(rows)


def outcome_bar(ph: float, pd: float, pa: float, caption: bool = False) -> str:
    """1X2 as a segmented bar; flex-grow keeps the parts proportional around the 2px gaps.
    Narrow parts have no room for their number, so `caption` adds all three below."""
    parts = []
    for cls, p, label in (("bh", ph, "Heimsieg"), ("bd", pd, "Remis"), ("ba", pa, "Auswärtssieg")):
        if p <= 0:
            continue
        parts.append(f'<i class="{cls}" style="flex-grow:{p * 100:.2f}" title="{label} {pct(p)}">'
                     f'{pct(p) if p >= .18 else ""}</i>')
    bar = (f'<div class="bar" role="img" aria-label="Heimsieg {pct(ph)}, Remis {pct(pd)}, '
           f'Auswärtssieg {pct(pa)}">{"".join(parts)}</div>')
    if caption:
        bar += (f'<div class="bar-cap"><span class="bh"><em>1 · </em>{pct(ph)}</span>'
                f'<span class="bd"><em>X · </em>{pct(pd)}</span><span class="ba"><em>2 · </em>{pct(pa)}</span></div>')
    return bar


def select(name: str, options: list[tuple], selected) -> str:
    opts = "".join(f'<option value="{h(str(v))}"{" selected" if str(v) == str(selected) else ""}>{h(label)}</option>'
                   for v, label in options)
    return f'<select name="{name}">{opts}</select>'


def page(title: str, body: str, active: str, meta: dict) -> str:
    nav = "".join(f'<a href="{href}"{" class=on" if href == active else ""}>{label}</a>' for href, label in NAV)
    computed = meta.get("computed_at")
    warn = notices(meta) if active in NOTICE_PAGES else ""
    sources = meta.get("xg_sources") or []
    src = ("xG-Daten " + (season_label(meta["xg_season"]) + ": " if meta.get("xg_season") is not None else "")
           + ", ".join(f"{h(source_label(k))} ({n})" for k, n in sources)) if sources else "xG-Daten: noch keine"
    return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{h(title)} · xG-Elo Bundesliga</title>
<style>{INLINE_CSS}</style>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='7' fill='%231f6f50'/%3E%3C/svg%3E">
</head><body>
<header class="top"><a class="brand" href="/">xG<b>·</b>Elo <small>Bundesliga</small></a><nav>{nav}</nav></header>
<main>{warn}{body}</main>
<footer>Berechnet {h(local_time(computed) if computed else "noch nie")} · {src} · Methodik nach
<a href="http://clubelo.com/System">ClubElo</a>, angewendet auf gerundete xG-Werte · v{__version__}</footer>
<script>{INLINE_JS}</script>
</body></html>"""


def notices(meta: dict) -> str:
    """Short notes for visitors when data are missing; the operator's details
    (causes, commands) are on the system page."""
    warn = ""
    fresh = meta.get("freshness") or {}
    if fresh.get("stale"):
        last = fresh.get("imported_at")
        n = fresh["overdue"]
        warn += (f'<div class="warn"><b>Daten nicht aktuell:</b> {n} {"Spiel" if n == 1 else "Spiele"} seit '
                 f'{date_de(fresh["overdue_since"][:10], False)} noch ohne xG-Werte, letzter erfolgreicher Abruf '
                 f'{date_de(last[:10], False) if last else "nie"}. <a href="/system#betrieb">Details</a></div>')
    elif fresh.get("unrated"):
        n = fresh["unrated"]
        seasons = fresh.get("unrated_seasons") or []
        where = f' {"der Saison" if len(seasons) == 1 else "der Saisons"} {queries.season_list(seasons)}' if seasons else ""
        warn += (f'<div class="warn"><b>xG fehlen:</b> {n} gespielte{"s" if n == 1 else ""} '
                 f'{"Spiel" if n == 1 else "Spiele"}{where} {"hat" if n == 1 else "haben"} noch keine xG-Werte. '
                 f'{"Es zählt" if n == 1 else "Sie zählen"} in der Wertung erst, wenn die Werte da sind. '
                 '<a href="/system#betrieb">Details</a></div>')
    if fresh.get("missing"):
        one = len(fresh["missing"]) == 1
        warn += (f'<div class="warn"><b>Daten unvollständig:</b> {"Die Saison" if one else "Die Saisons"} '
                 f'{queries.season_list(fresh["missing"])} {"fehlt" if one else "fehlen"} noch; '
                 'das nächste Update lädt sie nach.</div>')
    return warn


def operator_notes(meta: dict, unrated: list | None = None) -> str:
    """The details behind the visitors' notes, with the commands to fix them, and
    the list of played games still without xG (`unrated`)."""
    fresh = meta.get("freshness") or {}
    items = []
    if fresh.get("stale"):
        items.append(f'{fresh["overdue"]} Spiele seit {date_de(fresh["overdue_since"][:10], False)} ohne xG, letzter '
                     f'erfolgreicher Abruf {date_de(fresh["imported_at"][:10], False) if fresh.get("imported_at") else "nie"}. '
                     'Die Ursache steht im Protokoll: <code>journalctl -u xgelo-update -n 30</code> oder in der '
                     'Ausgabe von <code>xgelo run</code>.')
    if fresh.get("unrated"):
        items.append(f'{fresh["unrated"]} gespielte Spiele seit {date_de(fresh["unrated_since"][:10], False)} haben '
                     'ein Ergebnis, aber keine xG-Werte (keine xG-Quelle lieferte sie). Das Update versucht es bei '
                     'jedem Lauf; von Hand: <code>python3 -m xgelo xg</code>, <code>xg --text</code> oder CSV-Import.')
    if fresh.get("missing"):
        items.append(f'Saisons ohne Spiele: {queries.season_list(fresh["missing"])}. Sofort nachladen: '
                     '<code>sudo systemctl start xgelo-update</code>.')
    items += [h(w) for w in meta.get("warnings") or []]
    if not items:
        return '<p>Alle gespielten Spiele haben xG-Werte, alle Saisons sind geladen.</p>'
    games = ""
    if unrated:
        trs = "".join(
            f'<tr><td class="when">{date_de(r["kickoff"])}</td><td><a href="/spiel/{h(r["id"])}">{h(r["home_name"])} – '
            f'{h(r["away_name"])}</a></td><td class="n">{real_score(r) or "–"}</td>'
            f'<td class="muted">{season_label(r["season"])}</td></tr>' for r in unrated)
        games = (f'<details class="table-view"><summary>Die {len(unrated)} Spiele ohne xG</summary><div class="scroll">'
                 '<table class="plain"><thead><tr><th>Datum</th><th>Spiel</th><th class="n">echt</th><th>Saison</th></tr>'
                 f'</thead><tbody>{trs}</tbody></table></div>'
                 '<p class="legend">Nachtragen: eine Ergebnisliste mit xG (z. B. von xgscore.io) im Browser markieren, '
                 'kopieren, in eine Datei legen und <code>python3 -m xgelo xg --season 2025 --text datei.txt</code>; '
                 'einzeln: <code>python3 -m xgelo xg --season 2025 HEIM GAST XG_HEIM XG_GAST</code>.</p></details>')
    return '<ul class="plain">' + "".join(f"<li>{i}</li>" for i in items) + "</ul>" + games


def empty_page(meta: dict) -> str:
    body = """<h1>Noch keine Daten</h1>
<p>Die Datenbank ist leer. Der Update-Dienst oder <code>python3 -m xgelo run</code> holt die
Daten von selbst, sobald understat.com erreichbar ist. Von Hand geht es so:</p>
<pre>python3 -m xgelo update</pre>
<p>Das holt alle Bundesliga-Spiele mit xG von Understat und berechnet die Ratings.</p>"""
    return page("Keine Daten", body, "/", meta)


# --- pages ---------------------------------------------------------------------
def ranking_page(conn, meta: dict, raw: str | None) -> str:
    """Ranking on the day `raw` (?datum=). Invalid days and days outside the rated
    period fall back to the nearest valid one, with a short note."""
    today = date.today().isoformat()
    on, first, notice = queries.parse_day(raw), queries.first_data_date(conn), ""
    if raw and raw.strip() and on is None:
        notice = (f"„{h(raw.strip()[:40])}“ ist kein gültiges Datum (Format JJJJ-MM-TT). "
                  "Gezeigt wird der aktuelle Stand.")
    elif on and first and on < first:
        notice = f"Die Wertung beginnt am {date_de(first, False)}. Gezeigt wird der Stand von diesem Tag."
        on = first
    elif on and on > today:
        notice = "Für einen Tag in der Zukunft gibt es noch keine Rangliste. Gezeigt wird der aktuelle Stand."
        on = None
    if not on:
        on = min(today, queries.last_data_date(conn))
    rows = queries.ranking(conn, on)
    if not rows:
        return empty_page(meta)
    season = queries.season_of(on)
    trs = []
    for r in rows:
        trs.append(
            f'<tr><td class="n">{r["rank"]}</td><td>{team_link(r["key"], r["name"])}</td>'
            f'<td class="n elo">{num(r["elo"])}</td><td class="n">{delta(r["delta"])}</td>'
            f'<td class="n muted opt">{tilt_pct(r["tilt"])}</td><td class="spark-cell opt">{charts.sparkline(r["spark"])}</td></tr>')
    table = ('<table class="rank"><thead><tr><th class="n">#</th><th>Verein</th><th class="n">Elo</th>'
             '<th class="n" title="Änderung durch das letzte Spiel">±</th><th class="n opt" title="Offensivität: '
             'Abweichung der Torsumme vom Erwartungswert"><a href="/system#tilt">Tilt</a></th><th class="opt">Verlauf</th></tr></thead><tbody>'
             + "".join(trs) + "</tbody></table>")
    fixtures = queries.fixtures(conn)[:9]
    fx = []
    for m in fixtures:
        fx.append(f'<li><a href="/spiel/{h(m["id"])}"><span class="when">{when_de(m)}</span>'
                  f'<span class="pair">{h(m["home_name"])} – {h(m["away_name"])}</span></a>'
                  f'{outcome_bar(m["p_home"], m["p_draw"], m["p_away"], caption=True)}</li>')
    aside = ('<aside class="next"><h2>Nächste Spiele</h2><p class="legend">Prozente für das xG-Ergebnis. Für echte '
             'Ergebnisse, mit Tipp: <a href="/kicktipp">Kicktipp</a>.</p><ul class="fixtures">' + "".join(fx)
             + '</ul><p><a href="/vorschau">Alle offenen Partien mit xG-Ergebnis-Wahrscheinlichkeiten →</a></p></aside>'
             if fx else '<aside class="next"><h2>Nächste Spiele</h2><p class="muted">Keine offenen Partien.</p></aside>')
    hfa = queries.hfa_on(conn, on)
    body = f"""<section class="head"><h1>Bundesliga xG-Elo</h1>
<p class="sub">Stand {date_de(on)} · Saison {season_label(season)} · Heimvorteil {num(hfa)} Elo-Punkte</p>
<form class="inline" method="get" action="/"><label>Rangliste am <input type="date" name="datum" value="{h(on)}"
min="{first or today}" max="{today}"></label><button>Anzeigen</button></form></section>
{f'<p class="info">{notice}</p>' if notice else ""}
<div class="cols">{table}{aside}</div>
<p class="note"><b>Tilt</b>: wie torreich die Spiele eines Vereins sind – +12 % heißt, in seinen Spielen
fallen 12 % mehr xG-Tore als erwartet (vorn und hinten zusammen). Tilt sagt nichts über die Stärke; die misst Elo.</p>
<p class="note">Elo wie bei ClubElo – aber jedes Spiel zählt mit seinem auf ganze Zahlen gerundeten
xG-Ergebnis statt mit den echten Toren. <a href="/system">So funktioniert das System</a>.</p>"""
    return page("Rangliste", body, "/", meta)


def _match_row(m: dict, focus: str | None = None) -> str:
    played = m["xr_home"] is not None
    home_cls = " focus" if focus == m["home"] else ""
    away_cls = " focus" if focus == m["away"] else ""
    waiting = not played and m.get("goals_home") is not None and m.get("goals_away") is not None
    hint = f' title="gespielt {m["goals_home"]}:{m["goals_away"]}, xG fehlen noch"' if waiting else ""
    real = real_score(m)
    res = (f'<a class="xres" href="/spiel/{h(m["id"])}">{m["xr_home"]}:{m["xr_away"]}</a>' if played
           else f'<a class="xres open" href="/spiel/{h(m["id"])}"{hint}>–:–</a>')
    if real:
        res += f'<small class="real" title="echtes Ergebnis">echt {real}</small>'
    d = m["delta"] if played else None
    if focus and played and focus == m["away"]:
        d = -d
    grid = prob_grid(m["buckets"], (m["xr_home"], m["xr_away"]) if played else None)
    return (f'<tr><td class="when">{date_de(m["kickoff"])}</td>'
            f'<td class="home{home_cls}">{team_link(m["home"], m["home_name"])}</td>'
            f'<td class="n xg xgh">{xg(m["xg_home"])}</td><td class="res">{res}</td><td class="n xg xga">{xg(m["xg_away"])}</td>'
            f'<td class="away{away_cls}">{team_link(m["away"], m["away_name"])}</td>'
            f'<td class="n muted opt">{num(m["elo_home"])}<br>{num(m["elo_away"])}</td>'
            f'<td class="n opt">{pct(m["e_home"])}</td>'
            f'<td class="bar-cell">{outcome_bar(m["p_home"], m["p_draw"], m["p_away"], caption=True) if m["p_home"] is not None else ""}</td>'
            f'<td class="grid-cell opt">{grid}</td><td class="n change">{delta(d)}</td></tr>')


MATCH_HEAD = ('<thead><tr><th>Datum</th><th>Heim</th><th class="n">xG</th><th title="Gerundetes xG-Ergebnis, '
              'darunter das echte Ergebnis">xG-Erg.</th><th class="n">xG</th><th>Gast</th><th class="n" title="Elo vor dem Spiel (Heim/Gast)">'
              'Elo</th><th class="n" title="Elo-Erwartung inkl. Heimvorteil (Remis = halber Sieg)">Elo %</th>'
              '<th>1 · X · 2</th><th title="Wahrscheinlichkeit jedes xG-Ergebnisses vor dem Spiel: Zeilen Heim, '
              'Spalten Gast, X = 4 oder mehr">xG-Ergebnisse (%)</th><th class="n" title="Elo-Änderung">±</th></tr></thead>')


def matches_page(conn, meta: dict, season: str | None, team: str | None) -> str:
    seasons = queries.seasons(conn)
    if not seasons:
        return empty_page(meta)
    names = queries.team_names(conn)
    team = team if team in names else None
    if season == "alle" and team:
        sel_season = None
    else:
        try:
            sel_season = int(season) if season else seasons[-1]
        except ValueError:
            sel_season = seasons[-1]
        if sel_season not in seasons:
            sel_season = seasons[-1]
    opts = [(s, season_label(s) + (" (Einschwingphase)" if s < config.DISPLAY_FROM_SEASON else ""))
            for s in reversed(seasons)]
    if team:
        opts.insert(0, ("alle", "alle Saisons"))
    clubs = sorted(((k, v["name"]) for k, v in names.items()
                    if conn.execute("SELECT 1 FROM team_seasons WHERE team = ?", (k,)).fetchone()),
                   key=lambda x: x[1])
    form = (f'<form class="inline" method="get" action="/spiele"><label>Saison {select("saison", opts, sel_season or "alle")}</label>'
            f'<label>Verein {select("verein", [("", "alle Vereine")] + clubs, team or "")}</label>'
            f'<button>Anzeigen</button></form>')
    parts = []
    target = [sel_season] if sel_season is not None else sorted(
        {r[0] for r in conn.execute("SELECT season FROM team_seasons WHERE team = ?", (team,))}, reverse=True)
    total = 0
    for s in target:
        rows = queries.with_matchdays(conn, queries.matches(conn, season=s))
        if team:
            rows = [r for r in rows if team in (r["home"], r["away"])]
        total += len(rows)
        if team:
            parts.append(f'<h2>Saison {season_label(s)}</h2><div class="scroll"><table class="matches">'
                         f'{MATCH_HEAD}<tbody>{"".join(_match_row(r, team) for r in rows)}</tbody></table></div>')
            continue
        by_md: dict[int, list] = {}
        for r in rows:
            by_md.setdefault(r["matchday"], []).append(r)
        # the matchday to open on: the last one with a played game (or the first one)
        played_mds = [md for md, games in by_md.items() if any(g["xr_home"] is not None or real_score(g) for g in games)]
        current = max(played_mds) if played_mds else min(by_md, default=None)
        if by_md:
            parts.append('<nav class="md-jump" aria-label="Spieltage">Spieltag '
                         + "".join(f'<a href="#st{md}"{" class=on" if md == current else ""}>{md}</a>'
                                   for md in sorted(by_md)) + "</nav>")
        for md, games in sorted(by_md.items()):
            span = date_de(games[0]["kickoff"], False)
            if games[-1]["kickoff"][:10] != games[0]["kickoff"][:10]:
                span += " – " + date_de(games[-1]["kickoff"], False)
            jump = " data-jump" if md == current and sel_season == seasons[-1] else ""
            parts.append(f'<h2 id="st{md}"{jump}>{md}. Spieltag <small>{span}</small></h2><div class="scroll">'
                         f'<table class="matches">{MATCH_HEAD}<tbody>{"".join(_match_row(r) for r in games)}'
                         f'</tbody></table></div>')
    title = f"Spiele {names[team]['name']}" if team else f"Spiele {season_label(sel_season)}"
    body = f"""<section class="head"><h1>{h(title)}</h1>
<p class="sub">{total} Partien · xG am Spielende, auf ganze Zahlen gerundet = xG-Ergebnis</p>{form}</section>
<p class="legend wide-only">Das Raster zeigt vor jedem Spiel die Wahrscheinlichkeit jedes xG-Ergebnisses: Zeilen = Heim-Tore
0, 1, 2, 3, X · Spalten = Gast-Tore 0, 1, 2, 3, X · <b>X</b> = 4 oder mehr. Das tatsächliche xG-Ergebnis ist umrahmt;
unter dem xG-Ergebnis steht das echte.</p>
<p class="legend phone-only">Balken: 1 · X · 2 vor dem Spiel, nach xG-Ergebnis. Oben rechts die
Elo-Änderung {"des Vereins" if team else "des Heimteams"}. Alle Wahrscheinlichkeiten: auf das Ergebnis tippen.</p>
{"".join(parts) or '<p class="empty">Keine Spiele.</p>'}"""
    return page(title, body, "/spiele", meta)


def _team_hover_labels(conn, key: str) -> dict:
    labels = {}
    for m in queries.matches(conn, team=key, played=True):
        home = m["home"] == key
        opp = m["away_name"] if home else m["home_name"]
        res = f'{m["xr_home"]}:{m["xr_away"]}'
        d = m["delta"] if home else -m["delta"]
        real = real_score(m)
        labels[m["id"]] = (f'{"gegen" if home else "bei"} {opp} · xG {xg(m["xg_home"])}:{xg(m["xg_away"])} '
                           f'→ {res}{f" (echt {real})" if real else ""} · {_signed(d)} Elo')
    return labels


def team_series(conn, key: str, name: str, cls: str, from_season: int | None = None,
                to_season: int | None = None, labels: dict | None = None) -> tuple[dict, list]:
    t = queries.team(conn, key)
    labels = labels if labels is not None else _team_hover_labels(conn, key)
    unrated = [charts.day_number(d) for d in queries.unrated_played(conn, key)]
    pts, markers, gaps = [], [], []
    for e in t["history"]:
        s = queries.season_of(e["date"])
        if (from_season is not None and s < from_season) or (to_season is not None and s > to_season):
            continue
        x = charts.day_number(e["date"])
        if e["kind"] == "promoted":
            if pts:
                pts.append(None)
            markers.append({"x": x, "y": e["elo"], "cls": "up", "title": f'{date_de(e["date"], False)}: {e["note"]}'})
        extra = labels.get(e["match_id"], "") if e["kind"] == "match" else (e["note"] or "")
        last = pts[-1] if pts else None
        if last is not None and any(last[0] < u < x for u in unrated):
            gaps.append((last[:2], (x, e["elo"])))       # dashed: rated games are missing here
            pts.append(None)
        pts.append((x, e["elo"], extra))
        if e["kind"] == "relegated":
            markers.append({"x": x, "y": e["elo"], "cls": "down", "title": f'{date_de(e["date"], False)}: {e["note"]}'})
            pts.append(None)
    return {"name": name, "cls": cls, "points": pts, "gaps": gaps}, markers


def with_gaps(series: list[dict]) -> list[dict]:
    """The series plus a dashed bridge for every stretch without xG values."""
    out = list(series)
    for s in series:
        if s.get("gaps"):
            out.append({"name": "", "cls": f'{s.get("cls", "s0")} gap', "aux": True,
                        "points": [p for a, b in s["gaps"] for p in (a, b, None)]})
    return out


GAP_NOTE = "Gestrichelt: Zeitraum mit gespielten Spielen ohne xG-Werte – sie zählen erst, wenn die Werte da sind."


def team_page(conn, meta: dict, key: str, ab: str | None, season: str | None) -> str | None:
    t = queries.team(conn, key)
    if t is None:
        return None
    all_seasons = queries.seasons(conn)
    first = config.FIRST_SEASON if ab == "alle" else config.DISPLAY_FROM_SEASON
    series, markers = team_series(conn, key, t["name"], "s0", from_season=first)
    chart = charts.line_chart(with_gaps([series]), bands=charts.season_bands(first, all_seasons[-1]), markers=markers,
                              y_label=f"Elo-Verlauf {t['name']}", y_format=num, chart_id="team-chart")
    rank = next((r["rank"] for r in queries.ranking(conn, queries.last_data_date(conn)) if r["key"] == key), None)
    cur = t["current"]
    status = f"Platz {rank}" if rank else "nicht in der aktuellen Saison"
    toggle = ('<a href="?ab=alle">inkl. Einschwingphase ab ' + season_label(config.FIRST_SEASON) + "</a>"
              if ab != "alle" else f'<a href="?">ab {season_label(config.DISPLAY_FROM_SEASON)}</a>')
    summary = queries.team_season_summary(conn, key)
    srows = []
    for s in reversed(summary):
        if not s["games"]:
            srows.append(f'<tr><td>{season_label(s["season"])}</td><td colspan="8" class="muted">noch keine Spiele</td></tr>')
            continue
        srows.append(
            f'<tr><td><a href="?saison={s["season"]}#spiele">{season_label(s["season"])}</a></td><td class="n">{s["games"]}</td>'
            f'<td class="n">{s["w"]}–{s["d"]}–{s["l"]}</td><td class="n">{s["pts"]}</td>'
            f'<td class="n">{xg(s["xgf"] / s["games"])}</td><td class="n">{xg(s["xga"] / s["games"])}</td>'
            f'<td class="n">{num(s["elo_start"])}</td><td class="n">{num(s["elo_end"])}</td>'
            f'<td class="n">{delta(s["elo_end"] - s["elo_start"])}</td></tr>')
    stable = ('<div class="scroll"><table class="plain"><thead><tr><th>Saison</th><th class="n">Sp.</th>'
              '<th class="n" title="Siege–Remis–Niederlagen nach xG-Ergebnis">S–U–N (xG)</th><th class="n">Pkt (xG)</th>'
              '<th class="n">xG/Sp.</th><th class="n">xGA/Sp.</th><th class="n">Elo Start</th><th class="n">Elo Ende</th>'
              '<th class="n">±</th></tr></thead><tbody>' + "".join(srows) + "</tbody></table></div>")
    try:
        sel = int(season) if season else t["seasons"][-1]
    except ValueError:
        sel = t["seasons"][-1]
    if sel not in t["seasons"]:
        sel = t["seasons"][-1]
    rows = [r for r in queries.with_matchdays(conn, queries.matches(conn, season=sel)) if key in (r["home"], r["away"])]
    mtable = (f'<div class="scroll"><table class="matches">{MATCH_HEAD}<tbody>'
              + "".join(_match_row(r, key) for r in rows) + "</tbody></table></div>")
    def extreme(label, r):
        after = _game_cell(r["match"]) if r["match"] else f'<span class="muted">{h(r["note"] or "ohne Spiel")}</span>'
        return (f'<tr><th scope="row">{label}</th><td class="n"><b>{num(r["elo"])}</b></td><td class="when">{date_de(r["date"])}</td>'
                f'<td>{after}</td></tr>')
    since = f' <span class="muted">seit {season_label(t["extremes_since"])}</span>' if t["extremes_since"] else ""
    body = f"""<section class="head"><h1>{h(t["name"])}</h1>
<p class="sub">Elo <b>{num(cur["elo"])}</b> · {status} · Tilt {tilt_pct(cur["tilt"])}</p></section>
<section class="card"><div class="card-head"><h2>Höchst- und Tiefstwert</h2>{since}</div>
<div class="scroll"><table class="plain extremes"><thead><tr><th></th><th class="n">Elo</th><th>erreicht am</th><th title="Spiel, nach dem der Wert erreicht war, mit xG-Ergebnis">nach Spiel (xG)</th></tr></thead>
<tbody>{extreme("Höchstwert", t["best"])}{extreme("Tiefstwert", t["worst"])}</tbody></table></div>
<p class="legend">Stand nach dem genannten Spiel; beim Aufstieg übernommene Startwerte zählen nicht.</p></section>
<section class="card"><div class="card-head"><h2>Elo-Verlauf</h2><span class="muted">{toggle} ·
<a href="/api/verein/{h(key)}.csv">CSV</a></span></div>{chart}
<p class="legend">Grüner Punkt: Aufstieg (übernimmt die Elo eines Absteigers) · roter Punkt: Abstieg.
{GAP_NOTE if series["gaps"] else ""}</p></section>
<section><h2>Saisons</h2>{stable}</section>
<section id="spiele"><h2>Spiele {season_label(sel)}</h2>{mtable}</section>"""
    return page(t["name"], body, "", meta)


def _calc_table(m: dict) -> str:
    rows = [("Elo Heim vor dem Spiel", dec(m["elo_home"], 1)), ("Elo Gast vor dem Spiel", dec(m["elo_away"], 1)),
            ("Heimvorteil HFA", dec(m["hfa"], 1)),
            ("Differenz dr = Elo Heim − Elo Gast + HFA", dec(m["dr"], 1)),
            ("Erwartung E = 1 / (10<sup>−dr/400</sup> + 1)", dec(m["e_home"] * 100, 1) + " %")]
    if m["xr_home"] is not None:
        margin = abs(m["xr_home"] - m["xr_away"])
        r = m["result"]
        rows += [
            ("xG-Ergebnis (gerundet)", f'{xg(m["xg_home"])} : {xg(m["xg_away"])} → <b>{m["xr_home"]}:{m["xr_away"]}</b>'),
            ("Ergebnis R (Sieg 1, Remis ½, Niederlage 0)", "½" if r == 0.5 else f"{r:.0f}"),
            ("ΔElo<sub>1X2</sub> = (R − E) · k, k = 20", dec(m["d_1x2"], 2, sign=True)),
        ]
        if margin:
            rows += [("Normierung Σ √m · p<sub>m</sub> / p<sub>1X2</sub>", dec(m["norm"], 3)),
                     (f"ΔElo = ΔElo<sub>1X2</sub> · √{margin} / Normierung", dec(m["delta"], 2, sign=True))]
        else:
            rows.append(("ΔElo (Remis: keine Tordifferenz-Gewichtung)", dec(m["delta"], 2, sign=True)))
        rows += [("Elo Heim danach", dec(m["elo_home_post"], 1)), ("Elo Gast danach", dec(m["elo_away_post"], 1))]
    rows += [("Tilt Heim / Gast vor dem Spiel", f'{dec(m["tilt_home"], 3)} / {dec(m["tilt_away"], 3)}'),
             ("Erwartete Torsumme (Histogramm · Tilt Heim · Tilt Gast)", dec(m["exp_total"], 2))]
    return ('<table class="calc"><tbody>' + "".join(f"<tr><th>{a}</th><td>{b}</td></tr>" for a, b in rows)
            + "</tbody></table>")


def _opponent(r: dict, key: str) -> str:
    """'gegen Schalke' (home game of `key`) or 'bei Schalke' (away game)."""
    home = r["home"] == key
    return f'{"gegen" if home else "bei"} {h(r["away_name"] if home else r["home_name"])}'


def _tip_card(conn, m: dict) -> str:
    """Kicktipp tip of an open game, next to the market's tip and odds."""
    a = ((db.get_meta(conn, "kicktipp") or {}).get("advice") or {}).get(m["id"])
    if not a:
        return ""
    mk = a.get("market")
    rows = [("xG-Elo", a, "")]
    note = ""
    if mk:
        rows.append(("Buchmacher", mk, _market_class(a["tip"], mk["tip"])))
        r = odds.reading(conn, m["id"], config.ODDS_HOURS_BEFORE)
        raw = json.loads(r["raw"] or "{}") if r else {}
        parts = []
        if len(raw.get("1x2") or ()) == 3:
            parts.append("Quoten " + " · ".join(f"{k} {dec(v, 2)}" for k, v in zip("1X2", raw["1x2"])))
        if len(raw.get("ou") or ()) == 2:
            parts.append(f'über 2,5 Tore {dec(raw["ou"][0], 2)}, unter {dec(raw["ou"][1], 2)}')
        elif mk["p_over"] is None:
            parts.append(f"<b>vorläufig</b>: {NO_TOTALS}")
        parts.append(f'Stand {local_time(mk["taken_at"])}')
        note = f'<p class="legend">{" · ".join(parts)}</p>'
    else:
        note = '<p class="legend">Für dieses Spiel gibt es noch keine Wettquoten.</p>'
    trs = "".join(
        f'<tr><th scope="row">{label}</th><td class="n"><b class="{f"mk {cls}" if label != "xG-Elo" else "tip"}">{_score(x["tip"])}</b></td>'
        f'<td class="n">{dec(x["ev"], 2)}</td><td class="n">{pct(x["p_home"])}</td><td class="n">{pct(x["p_draw"])}</td>'
        f'<td class="n">{pct(x["p_away"])}</td></tr>' for label, x, cls in rows)
    alt = " · ".join(f"{t0}:{t1} ({dec(ev, 2)})" for t0, t1, ev in a["alternatives"])
    return f"""<section class="card"><div class="card-head"><h2>Kicktipp</h2><a href="/kicktipp">alle Tipps</a></div>
<table class="plain kicktipp-one"><thead><tr><th></th><th class="n">Tipp</th><th class="n" title="erwartete Punkte">erw. Pkt</th>
<th class="n">1</th><th class="n">X</th><th class="n">2</th></tr></thead><tbody>{trs}</tbody></table>{note}
<p class="legend">Andere Tipps von xG-Elo (erwartete Punkte): {alt}<br>Prozente hier für das echte Ergebnis, im Raster darunter für das xG-Ergebnis.</p></section>"""


def match_page(conn, meta: dict, match_id: str) -> str | None:
    m = queries.match(conn, match_id)
    if m is None or m["elo_home"] is None:
        return None
    season_rows = queries.with_matchdays(conn, queries.matches(conn, season=m["season"]))
    md = next((r["matchday"] for r in season_rows if r["id"] == m["id"]), None)
    played = m["xr_home"] is not None
    waiting = not played and m["goals_home"] is not None and m["goals_away"] is not None
    m["timed"] = not played and not waiting and queries.kickoff_fixed(conn, m)
    status = (f'gespielt {m["goals_home"]}:{m["goals_away"]}, xG fehlen noch' if waiting
              else "noch nicht gespielt")
    real = real_score(m)
    score = (f'<div class="res">{m["xr_home"]}<span>:</span>{m["xr_away"]}<small>xG-Ergebnis'
             f'{f" · echt {real}" if real else ""}</small></div>' if played
             else f'<div class="res open">–<span>:</span>–<small>{status}</small></div>')
    head = f"""<section class="head"><h1>{h(m["home_name"])} – {h(m["away_name"])}</h1>
<p class="sub">{when_de(m)} · {md}. Spieltag · Saison {season_label(m["season"])}{
f" · xG von {h(source_label(m['source']))}" if played else ""}</p></section>
<div class="scoreboard"><div class="side">{team_link(m["home"], m["home_name"])}<b>xG {xg(m["xg_home"])}</b>
<span>Elo {num(m["elo_home"])} {delta(m["delta"]) if played else ""}</span></div>{score}
<div class="side">{team_link(m["away"], m["away_name"])}<b>xG {xg(m["xg_away"])}</b>
<span>Elo {num(m["elo_away"])} {delta(-m["delta"]) if played else ""}</span></div></div>"""
    top = " · ".join(f"{a}:{b} ({pct(p)})" for a, b, p in m["top_scores"])
    probs = f"""<section class="card"><h2>xG-Ergebnisse vor dem Spiel</h2>
{prob_grid(m["buckets"], (m["xr_home"], m["xr_away"]) if played else None, big=True)}
{outcome_bar(m["p_home"], m["p_draw"], m["p_away"])}
<p class="legend">Heimsieg {pct(m["p_home"])} · Remis {pct(m["p_draw"])} · Auswärtssieg {pct(m["p_away"])} ·
Elo-Erwartung {pct(m["e_home"])}<br>Wahrscheinlichste xG-Ergebnisse: {top}</p></section>"""
    calc = f'<section class="card"><h2>Berechnung</h2>{_calc_table(m)}</section>'
    labels_h = _team_hover_labels(conn, m["home"])
    labels_a = _team_hover_labels(conn, m["away"])
    s1, mk1 = team_series(conn, m["home"], m["home_name"], "s0", m["season"], m["season"], labels_h)
    s2, mk2 = team_series(conn, m["away"], m["away_name"], "s1", m["season"], m["season"], labels_a)
    chart = charts.line_chart(with_gaps([s1, s2]), markers=mk1 + mk2, vline=charts.day_number(m["kickoff"]),
                              x_ticks=charts.month_ticks(m["season"]), chart_id="match-chart",
                              y_format=num, y_label="Elo-Verlauf beider Vereine")
    if s1["gaps"] or s2["gaps"]:
        chart += f'<p class="legend">{GAP_NOTE}</p>'
    idx = next(i for i, r in enumerate(season_rows) if r["id"] == m["id"])
    nav = []
    for key, name in ((m["home"], m["home_name"]), (m["away"], m["away_name"])):
        prev = next((r for r in reversed(season_rows[:idx]) if key in (r["home"], r["away"])), None)
        nxt = next((r for r in season_rows[idx + 1:] if key in (r["home"], r["away"])), None)
        links = [f"<b>{h(name)}</b>"]
        if prev:
            links.append(f'<a href="/spiel/{h(prev["id"])}" title="{date_de(prev["kickoff"])}">'
                         f'← voriges Spiel: {_opponent(prev, key)}</a>')
        if nxt:
            links.append(f'<a href="/spiel/{h(nxt["id"])}" title="{date_de(nxt["kickoff"])}">'
                         f'nächstes Spiel: {_opponent(nxt, key)} →</a>')
        nav.append('<div>' + " ".join(links) + "</div>")
    tip = "" if played or waiting else _tip_card(conn, m)
    body = (head + tip + f'<div class="cols even">{probs}{calc}</div>'
            + f'<section class="card"><h2>Verlauf {season_label(m["season"])}</h2>{chart}</section>'
            + f'<nav class="pager">{"".join(nav)}</nav>')
    return page(f'{m["home_name"]} – {m["away_name"]}', body, "/spiele", meta)


def fixtures_page(conn, meta: dict) -> str:
    rows = queries.fixtures(conn)
    head = ('<thead><tr><th>Datum</th><th>Heim</th><th>Gast</th><th class="n">Elo %</th><th class="n">1</th>'
            '<th class="n">X</th><th class="n">2</th>'
            + "".join(f'<th class="n r">{a}:{b}</th>' for a in BUCKETS for b in BUCKETS) + "</tr></thead>")
    size = len(BUCKETS)
    trs = []
    for m in rows:
        cells = "".join(f'<td class="n r" style="--p:{_heat(m["buckets"][a][b])}" '
                        f'title="{BUCKETS[a]}:{BUCKETS[b]}">{round_half_up(m["buckets"][a][b] * 100)}</td>'
                        for a in range(size) for b in range(size)) if len(m["buckets"]) == size else ""
        trs.append(f'<tr><td class="when"><a href="/spiel/{h(m["id"])}">{when_de(m)}</a></td>'
                   f'<td class="home">{team_link(m["home"], m["home_name"])}</td><td class="away">{team_link(m["away"], m["away_name"])}</td>'
                   f'<td class="n opt">{pct(m["e_home"])}</td><td class="n p1">{pct(m["p_home"])}</td>'
                   f'<td class="n px">{pct(m["p_draw"])}</td><td class="n p2">{pct(m["p_away"])}</td>{cells}</tr>')
    table = (f'<div class="scroll"><table class="fixtures-table">{head}<tbody>{"".join(trs)}</tbody></table></div>'
             if trs else '<p class="empty">Keine offenen Partien.</p>')
    body = f"""<section class="head"><h1>Vorschau</h1>
<p class="sub">{len(rows)} offene Partien · berechnet mit den aktuellen Ratings, Heimvorteil {num(meta.get("hfa"))} ·
<a href="/api/vorschau.csv">CSV</a></p></section>
<p class="legend wide-only">Spalten <b>H:G</b> = Wahrscheinlichkeit des xG-Ergebnisses in Prozent (gerundet), X = 4 oder mehr.</p>
<p class="legend phone-only">1 · X · 2 = Wahrscheinlichkeit nach xG-Ergebnis. Die einzelnen Ergebnisse stehen auf der Seite des
Spiels: auf das Datum tippen.</p>
<p class="legend">Spiele ohne Uhrzeit sind noch nicht genau angesetzt.</p>
{table}"""
    return page("Vorschau", body, "/vorschau", meta)


KICKTIPP_STRATEGIES = {
    "without_draws": "Bester Siegtipp (die Empfehlung)",
    "favourite": "Favorit 2:1",
    "real": "Meiste erwartete Punkte nach echten Toren",
    "expected": "Meiste erwartete Punkte nach xG, mit Remis-Tipps",
    "likely": "Wahrscheinlichstes xG-Ergebnis",
    "home": "Immer 2:1 für die Heimmannschaft",
}


def _score(t) -> str:
    return f"{t[0]}:{t[1]}"


MODEL_LABELS = {
    "xg": "xG-Elo (diese Seite)",
    "clubelo": "ClubElo-Methode (echte Tore)",
    "market_early": "Buchmacher, 1–3 Tage vorher",
    "market_close": "Buchmacher, Schlussquote",
    "blend": "Mischung: Buchmacher vorher + xG-Elo",
}
STRATEGY_LABELS = {"expected": "meiste erw. Punkte", "without_draws": "ohne Remis", "favourite": "Favorit 2:1"}


def tips_text(games: list[dict], advice: dict) -> str:
    """The tips as plain text to copy: a line per day, then 'Bayern – Werder Bremen → 3:1'."""
    lines, day = [], None
    for m in games:
        d, mo, y = local_time(m["kickoff"])[:10].split(".")
        if (y, mo, d) != day:
            day = (y, mo, d)
            lines.append(f"{y}-{mo}-{d}")
        tip, _ = kicktipp.final_tip(advice[m["id"]], m["kickoff"])
        lines.append(f'{teams.everyday_name(m["home"])} – {teams.everyday_name(m["away"])} → {_score(tip)}')
    return "\n".join(lines)


def calendar(conn, base: str) -> str:
    """Reminders to subscribe to: one entry before every fixed kickoff, once the fresh odds are in."""
    advice = (db.get_meta(conn, "kicktipp") or {}).get("advice") or {}
    slots: dict = {}
    for m in queries.fixtures(conn):
        if m["timed"] and m["id"] in advice:
            slots.setdefault(m["kickoff"], []).append(m)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    text = lambda s: s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//xG-Elo//Kicktipp//DE", "X-WR-CALNAME:Kicktipp (xG-Elo)",
             "REFRESH-INTERVAL;VALUE=DURATION:PT6H", "X-PUBLISHED-TTL:PT6H"]
    for kickoff, games in slots.items():
        at = datetime.strptime(kickoff[:16], "%Y-%m-%d %H:%M")
        names = [f'{teams.everyday_name(m["home"])} – {teams.everyday_name(m["away"])}' for m in games]
        clock = lambda d: d.strftime("%Y%m%dT%H%M%SZ")
        lines += ["BEGIN:VEVENT", f"UID:{clock(at)}@xgelo", f"DTSTAMP:{stamp}",
                  f"DTSTART:{clock(at - timedelta(minutes=REMIND_MINUTES))}", f"DTEND:{clock(at)}",
                  "SUMMARY:" + text("Kicktipp aktualisieren: " + (names[0] if len(names) == 1 else f"{len(names)} Spiele")),
                  "DESCRIPTION:" + text("\n".join([f"Anpfiff {local_time(kickoff)[11:]} Uhr", *names, base + "/kicktipp"])),
                  f"URL:{base}/kicktipp", "TRANSP:TRANSPARENT", "BEGIN:VALARM", "ACTION:DISPLAY",
                  "DESCRIPTION:Kicktipp", "TRIGGER:PT0M", "END:VALARM", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    out = []
    for line in lines:                       # at most 75 bytes a line, the rest folded
        while len(line.encode()) > 74:
            cut = 74
            while len(line[:cut].encode()) > 74:
                cut -= 1
            out.append(line[:cut])
            line = " " + line[cut:]
        out.append(line)
    return "\r\n".join(out) + "\r\n"


def _record_section(conn, season: int) -> str:
    """How the tips written down before kickoff have done since."""
    r = kicktipp.record(conn, season)
    if not r:
        return ('<section class="card"><h2>Bilanz</h2><p class="legend">Jeder Tipp wird vor dem Anpfiff festgehalten und danach '
                "nicht mehr geändert. Sobald die ersten dieser Spiele gespielt sind, stehen hier die Punkte.</p></section>")
    line = lambda name, pts, n: (f'<tr><td>{name}</td><td class="n">{n}</td><td class="n"><b>{pts}</b></td>'
                                 f'<td class="n">{dec(pts / n, 2) if n else "–"}</td></tr>')
    rows = line("Eingetragener Tipp", r["final"], r["games"]) + line("xG-Elo", r["xg"], r["games"])
    if r["market_games"]:
        rows += line("Markt", r["market"], r["market_games"])
        if r["market_games"] != r["games"]:
            rows += line("xG-Elo, dieselben Spiele wie Markt", r["xg_same"], r["market_games"])
    games = "".join(f'<tr><td>{date_de(g["kickoff"])}</td><td>{h(teams.everyday_name(g["home"]))} – {h(teams.everyday_name(g["away"]))}</td>'
                    f'<td class="n"><b>{g["goals_home"]}:{g["goals_away"]}</b></td><td class="n">{g["final"]}</td>'
                    f'<td class="n">{g["points"]["final"]}</td></tr>' for g in reversed(r["list"]))
    return f"""<section class="card"><h2>Bilanz {season_label(season)}</h2>
<p class="legend">Tipps, wie sie vor dem Anpfiff hier standen, gewertet mit den echten Toren. {r["fresh"]} von {r["games"]} mit
Quoten kurz vor dem Anpfiff. Erst nach mehreren Hundert Spielen sagt ein Unterschied etwas aus.</p>
<div class="scroll"><table class="plain"><thead><tr><th>Tipp</th><th class="n">Spiele</th><th class="n">Punkte</th><th class="n">je Spiel</th></tr></thead>
<tbody>{rows}</tbody></table></div><details class="table-view"><summary>Alle Spiele</summary><div class="scroll"><table class="plain"><thead><tr><th>Datum</th>
<th>Spiel</th><th class="n">Ergebnis</th><th class="n">Tipp</th><th class="n">Punkte</th></tr></thead><tbody>{games}</tbody></table></div></details></section>"""


def next_round(conn, fixtures: list[dict]) -> dict:
    """{matchday: its open games} in time order."""
    if not fixtures:
        return {}
    md_of = {r["id"]: r["matchday"] for r in queries.with_matchdays(conn, queries.matches(conn, season=fixtures[0]["season"]))}
    groups: dict = {}
    for m in fixtures:
        groups.setdefault(md_of.get(m["id"]), []).append(m)
    return groups


def widget_data(conn, meta: dict) -> dict:
    """The next matchday in short, for the iPhone widget."""
    advice = (db.get_meta(conn, "kicktipp") or {}).get("advice") or {}
    fixtures = [m for m in queries.fixtures(conn) if m["id"] in advice]
    matchday, games = next(iter(next_round(conn, fixtures).items()), (None, []))
    out = []
    for m in games:
        tip, source = kicktipp.final_tip(advice[m["id"]], m["kickoff"])
        out.append({"kickoff": m["kickoff"].replace(" ", "T") + "Z", "home": teams.everyday_name(m["home"]),
                    "away": teams.everyday_name(m["away"]), "home_short": m["home_short"], "away_short": m["away_short"],
                    "tip": _score(tip), "fresh": source == "market"})
    season = fixtures[0]["season"] if fixtures else (queries.seasons(conn) or [0])[-1]
    r = kicktipp.record(conn, season)
    return {"matchday": matchday, "games": out, "record": {"games": r["games"], "points": r["final"]} if r else None,
            "warning": "Daten nicht aktuell" if (meta.get("freshness") or {}).get("stale") else None}


def widget_page(meta: dict, base: str) -> str:
    warn = ("" if base.startswith("https://") else '<p class="note"><b>Achtung:</b> Bitte diese Seite über die https-Adresse '
            "(Tailscale) öffnen und das Skript dort kopieren, sonst erreicht das Widget xG-Elo unterwegs nicht.</p>")
    body = f"""<section class="head"><h1>iPhone-Widget</h1><p class="sub">Die Tipps des nächsten Spieltags auf dem Home- oder
Sperrbildschirm, mit der kostenlosen App Scriptable.</p></section>{warn}
<section class="card"><h2>Einrichten</h2><ol>
<li><a href="https://apps.apple.com/app/scriptable/id1405459188">Scriptable</a> aus dem App Store laden.</li>
<li>Hier das Skript kopieren:</li></ol>{copy_box("widget-code", WIDGET_JS.replace("__BASE__", base), "Skript für Scriptable", 5)}
<ol start="3"><li>In Scriptable auf <b>+</b> tippen, einfügen, oben den Namen „Kicktipp“ vergeben und einmal starten (▶).</li>
<li>Home-Bildschirm lange drücken, <b>Bearbeiten → Widget hinzufügen → Scriptable</b>, Größe wählen.</li>
<li>Das neue Widget lange drücken, <b>Widget bearbeiten</b>, bei „Script“ <b>Kicktipp</b> wählen.</li></ol>
<p>Für den Sperrbildschirm: dort lange drücken, <b>Anpassen</b>, Scriptable als Widget hinzufügen und genauso das Skript wählen.</p></section>
<section class="card"><h2>Was es zeigt</h2><ul><li><b>Klein:</b> die nächsten fünf Tipps</li><li><b>Mittel:</b> der ganze Spieltag in Kurzform</li>
<li><b>Groß:</b> der ganze Spieltag mit Vereinsnamen und Uhrzeiten</li><li><b>Sperrbildschirm:</b> die nächsten Spiele mit Tipp</li></ul>
<p>Ein grüner Punkt heißt: Tipp mit Quoten kurz vor dem Anpfiff. Dazu kommen die bisher geholten Punkte, sobald Spiele gewertet
sind. Antippen öffnet die Kicktipp-Seite.</p>
<p class="legend">Tailscale muss auf dem iPhone an sein, sonst zeigt das Widget den letzten Stand. Wann ein Widget neu lädt, entscheidet iOS,
meist alle 15 bis 60 Minuten. Vor dem Tippen deshalb kurz antippen und auf der Seite nachsehen.</p></section>"""
    return page("iPhone-Widget", body, "/kicktipp", meta)


def copy_box(box_id: str, text: str, label: str, rows: int) -> str:
    """Text field with a copy button (static/app.js)."""
    return (f'<p><button type="button" data-copy="{box_id}">Kopieren</button> <span class="muted" role="status"></span></p>'
            f'<textarea id="{box_id}" class="copy" readonly rows="{rows}" aria-label="{h(label)}">{h(text)}</textarea>')


def _reading_rule() -> str:
    hours = config.ODDS_HOURS_BEFORE
    return f"der Stand etwa {hours:.0f} Stunden vor dem Anpfiff" if hours else "der letzte Stand vor dem Anpfiff"


def fill_bookmark(base: str) -> str:
    """static/kicktipp-fill.js as a javascript: bookmark."""
    code = re.sub(r"/\*.*?\*/", "", FILL_JS, flags=re.S).replace("__BASE__", base)
    return "javascript:" + urllib.parse.quote("\n".join(line.strip() for line in code.splitlines() if line.strip()),
                                              safe="()[]{}=;,:/!*'$&|?+.-_~")


def fill_userscript(base: str) -> str:
    """The same for Tampermonkey & co.: fills whenever the page is opened."""
    return ("// ==UserScript==\n// @name        xG-Elo Kicktipp\n// @description Trägt die Tipps von xG-Elo ein, speichert nicht\n"
            "// @version     1.0\n// @match       https://www.kicktipp.de/*/tippabgabe*\n// @grant       none\n"
            "// @run-at      document-idle\n// ==/UserScript==\n" + FILL_JS.replace("__BASE__", base))


def fill_scriptable(base: str) -> str:
    """static/scriptable-fill.js with the fill script inside."""
    return SCRIPTABLE_FILL_JS.replace("__FILL__", json.dumps(FILL_JS)).replace("__BASE__", base)


def kicktipp_fill_page(meta: dict, base: str) -> str:
    mark = h(fill_bookmark(base))
    cal = re.sub("^https?", "webcal", base) + "/kicktipp.ics"
    warn = ("" if base.startswith("https://") else '<p class="note"><b>Achtung:</b> Diese Seite ist gerade ohne https geöffnet. '
            "Kicktipp darf die Tipps dann nicht lesen. Bitte die https-Adresse (Tailscale) öffnen und das Lesezeichen dort "
            "anlegen.</p>")
    body = f"""<section class="head"><h1>Tipps bei Kicktipp eintragen</h1>
<p class="sub">Ein Skript oder Lesezeichen füllt die Tippabgabe aus. Angemeldet bist du selbst, gespeichert wird erst,
wenn du es antippst.</p></section>{warn}
<section class="card"><h2>iPhone mit Scriptable</h2><ol>
<li><a href="https://apps.apple.com/app/scriptable/id1405459188">Scriptable</a> laden und hier das Skript kopieren:</li></ol>
{copy_box("scriptable-fill", fill_scriptable(base), "Skript für Scriptable", 4)}
<ol start="2"><li>In Scriptable auf <b>+</b> tippen, einfügen, „Kicktipp eintragen“ nennen und starten.</li>
<li>Beim ersten Mal nach dem Namen der Tipprunde gefragt werden, dann im Fenster selbst bei Kicktipp anmelden.</li>
<li>Die Tippabgabe füllt sich aus. Prüfen, speichern, schließen.</li></ol>
<p>Danach genügt ein Tipp auf das Skript. Mit „Zum Home-Bildschirm“ im Teilen-Menü des Skripts bekommt es ein eigenes Symbol.</p></section>
<section class="card"><h2>Oder mit einem Lesezeichen</h2>
<p><b>Computer:</b> Diesen Link in die Lesezeichenleiste ziehen: <a class="bookmarklet" href="{mark}">xG-Elo eintragen</a></p>
<p><b>iPhone (Safari):</b></p><ol><li>Den Text unten kopieren.</li><li>Irgendeine Seite als Lesezeichen sichern, Name
„xG-Elo eintragen“.</li><li>Lesezeichen öffnen, „Bearbeiten“, das neue antippen und die Adresse durch den kopierten Text
ersetzen.</li></ol>
{copy_box("mark", fill_bookmark(base), "Text für das Lesezeichen", 4)}
<p class="legend">Mit Tampermonkey oder „Userscripts“ für Safari geht es ohne Antippen: <a href="/kicktipp.user.js">Skript
installieren</a>. Es füllt aus, sobald du die Tippabgabe öffnest.</p></section>
<section class="card"><h2>Jeden Spieltag mit dem Lesezeichen</h2><ol><li>Auf <b>www.kicktipp.de</b> im Browser (nicht in der App) anmelden und die Tippabgabe deiner Runde öffnen.</li>
<li>Lesezeichen antippen: Leere Felder werden gefüllt, abweichende Tipps überschrieben.</li><li>Prüfen und speichern.</li></ol>
<p>Für die besten Tipps in der letzten Stunde vor dem Anpfiff noch einmal machen: Etwa {config.ODDS_LEAD_MINUTES:.0f} Minuten vorher
liest xG-Elo frische Quoten, dann gilt der Markt-Tipp. Davor steht dort der Tipp von xG-Elo.</p></section>
<section class="card"><h2>Erinnerung im Kalender</h2><p><a href="{h(cal)}">Kalender abonnieren</a>: ein Eintrag
{REMIND_MINUTES} Minuten vor jedem festen Anpfiff, wenn die frischen Quoten da sind. Fragt das iPhone, ob Hinweise entfernt
werden sollen, das bitte ausschalten. Öffnet der Link nichts, in der Kalender-App ein Kalenderabo mit dieser Adresse anlegen: <code>{h(base)}/kicktipp.ics</code></p></section>
<section class="card"><h2>Warum nicht ganz automatisch?</h2><p>Kicktipp hat keine Schnittstelle und prüft bei der Anmeldung,
ob ein Mensch davor sitzt, um automatisierte Programme fernzuhalten. xG-Elo umgeht das nicht.</p></section>"""
    return page("Kicktipp eintragen", body, "/kicktipp", meta)


NO_TOTALS = "Quote für über/unter 2,5 Tore fehlt noch, gerechnet mit 2,75 Toren"


def _market_class(tip, market_tip) -> str:
    """'' = same tip, 'diff' = another score, 'other' = another winner."""
    if tuple(tip) == tuple(market_tip):
        return ""
    sign = lambda t: (t[0] > t[1]) - (t[0] < t[1])
    return "diff" if sign(tip) == sign(market_tip) else "other"


def _market_cell(m: dict | None, tip) -> str:
    if not m:
        return '<span class="muted">–</span>'
    stand = local_time(m["taken_at"])
    cls = _market_class(tip, m["tip"])
    hint = {"": "gleicher Tipp", "diff": "gleicher Sieger, anderes Ergebnis", "other": "anderer Sieger"}[cls]
    early = f' · <span title="{NO_TOTALS}">vorläufig</span>' if m["p_over"] is None else ""
    return (f'<b class="mk {cls}" title="{hint}">{_score(m["tip"])}</b> '
            f'<small class="muted" title="Quelle {h(m["source"])}, Stand {h(stand)}">{dec(m["ev"], 2)}{early}</small>')


def _models_section(models: dict | None) -> str:
    """xG-Elo, the ClubElo method, the bookmakers and a blend on the same games."""
    if not models:
        return ""
    if "error" in models:
        return f'<section class="card"><h2>Modelle im Vergleich</h2><p class="muted">Nicht berechnet: {h(models["error"])}</p></section>'
    ms = models["models"]
    rows = []
    for key, label in MODEL_LABELS.items():
        m = ms.get(key)
        if not m:
            continue
        best = max(m["points"].values())
        cells = "".join(f'<td class="n">{"<b>" if v == best else ""}{num(v * 306)}{"</b>" if v == best else ""}</td>'
                        for v in (m["points"][s] for s in STRATEGY_LABELS))
        rows.append(f'<tr><td>{label}</td><td class="n">{dec(m["rps"], 4)}</td><td class="n">{pct(m["hit"])}</td>{cells}</tr>')
    seasons = models["seasons"]
    season_rows = []
    for s in seasons:
        season_rows.append(f'<tr><td>{season_label(s)}</td>' + "".join(
            f'<td class="n">{num(ms[k]["per_season"][st].get(str(s), 0) * 306)}</td>'
            for k in MODEL_LABELS if k in ms for st in ("expected", "without_draws")) + "</tr>")
    short = {"xg": "xG-Elo", "clubelo": "ClubElo-Methode", "market_early": "Markt vorher",
             "market_close": "Markt Schluss", "blend": "Mischung"}
    head2 = "".join(f'<th class="n" colspan="2">{short[k]}</th>' for k in MODEL_LABELS if k in ms)
    sub2 = "".join('<th class="n">erw.</th><th class="n">o. Remis</th>' for k in MODEL_LABELS if k in ms)
    return f"""<section class="card"><h2>Modelle im Vergleich</h2>
<p class="legend">{models["games"]} Spiele {season_label(seasons[0])} bis {season_label(seasons[-1])} mit Wettquoten, für alle Modelle
dieselben. Jedes Modell tippt eine Saison nur mit dem Wissen der Saisons davor; gewertet mit den echten Toren. Punkte je
Saison (306 Spiele), RPS = Güte der 1-X-2-Vorhersage (kleiner ist besser).</p>
<div class="scroll"><table class="plain"><thead><tr><th>Modell</th><th class="n">RPS</th><th class="n">Tendenz</th>
{"".join(f'<th class="n">{v}</th>' for v in STRATEGY_LABELS.values())}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>
<p class="legend">Die Schlussquoten kennen Aufstellungen und die letzten Nachrichten und sagen den Ausgang am besten voraus;
1–3 Tage vorher ist der Vorsprung kleiner. Bei Kicktipp liegen die Modelle nah beieinander – entscheidend ist, keine
Remis zu tippen. Die Mischung nimmt {round(models["blend"] * 100)} % xG-Elo zu den Quoten vorher hinzu.</p>
<details class="table-view"><summary>Je Saison</summary><div class="scroll"><table class="plain">
<thead><tr><th>Saison</th>{head2}</tr><tr><th></th>{sub2}</tr></thead><tbody>{"".join(season_rows)}</tbody></table></div></details>
</section>"""


def kicktipp_page(conn, meta: dict) -> str:
    """What to tip: the best win tip with its expected points, the alternatives,
    and how every strategy would have done (walk-forward backtest)."""
    data = db.get_meta(conn, "kicktipp") or {}
    advice = data.get("advice") or {}
    rule = data.get("rule") or list(config.KICKTIPP_POINTS)
    fixtures = [m for m in queries.fixtures(conn) if m["id"] in advice]
    groups = next_round(conn, fixtures)
    parts = []
    for md, games in list(groups.items())[:3]:      # the next three matchdays
        trs = []
        for m in games:
            a = advice[m["id"]]
            alt = " · ".join(f"{_score(t)} {dec(ev, 2)}" for t0, t1, ev in a["alternatives"] for t in [(t0, t1)])
            fav = a.get("favourite") or a["tip"]
            note = (f'<small class="muted fav">Favorit {_score(fav)}: {dec(a["favourite_ev"], 2)}</small>'
                    if fav != a["tip"] else "")
            trs.append(
                f'<tr><td class="when"><a href="/spiel/{h(m["id"])}">{when_de(m)}</a></td>'
                f'<td class="pair">{team_link(m["home"], m["home_name"])} – {team_link(m["away"], m["away_name"])}</td>'
                f'<td class="n tip-cell"><b class="tip">{_score(a["tip"])}</b></td>'
                f'<td class="n ev">{dec(a["ev"], 2)}{note}</td>'
                f'<td class="n tend">{pct(a["p_tendency"])}</td><td class="n muted draw">{pct(a["p_draw"])}</td>'
                f'<td class="n market{" early" if (a.get("market") or {"p_over": 1})["p_over"] is None else ""}">{_market_cell(a.get("market"), a["tip"])}</td>'
                f'<td class="muted small opt">{alt}</td></tr>')
        title = f"{md}. Spieltag" if md else "Offene Spiele"
        parts.append(f'<h2>{title}</h2><div class="scroll"><table class="plain kicktipp"><thead><tr>'
                     '<th>Datum</th><th>Spiel</th><th class="n">Tipp</th>'
                     '<th class="n" title="Punkte, die dieser Tipp im Schnitt bringt, gerechnet auf echte Ergebnisse">erw. Pkt</th>'
                     '<th class="n" title="Wahrscheinlichkeit, dass die Tendenz des Tipps stimmt (mindestens die Tendenz-Punkte)">'
                     'Tendenz</th><th class="n" title="Wahrscheinlichkeit, dass das Spiel wirklich remis endet">Remis</th>'
                     '<th class="n" title="Siegtipp mit den meisten erwarteten Punkten nach den Wettquoten '
                     f'({_reading_rule()})">Markt</th>'
                     '<th>andere Tipps (erw. Pkt)</th></tr></thead><tbody>' + "".join(trs) + "</tbody></table></div>")
    if not parts:
        parts.append('<p class="empty">Keine offenen Partien mit Tipp – das nächste Update rechnet sie.</p>')

    copy = ""
    if groups:
        games = next(iter(groups.values()))
        text = tips_text(games, advice)
        fresh = sum(kicktipp.final_tip(advice[m["id"]], m["kickoff"])[1] == "market" for m in games)
        copy = ('<section class="card"><h2>Tipps kopieren</h2>'
                + copy_box("tips-text", text, "Tipps des nächsten Spieltags", text.count("\n") + 1)
                + f'<p class="legend">Offene Spiele des nächsten Spieltags. {fresh} von {len(games)} Tipps mit Quoten kurz vor dem '
                'Anpfiff (Markt-Tipp), die übrigen von xG-Elo.</p></section>')

    shown = [advice[m["id"]].get("market") for games in list(groups.values())[:3] for m in games]
    market_note = ""
    if any(shown):
        stand = local_time(max(x["taken_at"] for x in shown if x))
        market_note = ('<p class="legend"><b>Markt</b> = Tipp nach den Wettquoten: <b class="mk diff">1:0</b> anderes Ergebnis, '
                       f'<b class="mk other">1:0</b> anderer Sieger als xG-Elo. Quoten vom {stand}.'
                       + (f" Vorläufig: {NO_TOTALS}." if any(x and x["p_over"] is None for x in shown) else "") + "</p>")
    bt = data.get("backtest")
    evidence = ""
    if bt:
        strategies = {k: v for k, v in KICKTIPP_STRATEGIES.items() if k in bt["overall"]}
        rows = []
        for key in sorted(bt["overall"], key=lambda k: -bt["overall"][k]):
            vs = (bt.get("vs_recommended") or {}).get(key)
            vs_txt = (f'{dec(vs[0], 3, sign=True)} ± {dec(vs[1], 3)}' if vs else "–")
            rows.append(f'<tr><td>{KICKTIPP_STRATEGIES.get(key, key)}</td><td class="n"><b>{dec(bt["overall"][key], 3)}</b></td>'
                        f'<td class="n">{num(bt["overall"][key] * 306)}</td><td class="n">{vs_txt}</td></tr>')
        seasons = "".join(
            f'<tr><td>{season_label(x["season"])}</td><td class="n">{x["games"]}</td>'
            + "".join(f'<td class="n">{dec(x[k], 2)}</td>' for k in strategies) + "</tr>"
            for x in bt["seasons"])
        promised, rec = "", bt.get("recommended")
        if bt.get("promised") and rec:
            promised = (f'<p class="legend"><b>Stimmen die erwarteten Punkte?</b> Für den empfohlenen Tipp waren im Schnitt '
                        f'{dec(bt["promised"], 2)} Punkte je Spiel vorhergesagt, gekommen sind {dec(bt["overall"][rec], 2)}.</p>')
        evidence = f"""<section class="card"><h2>Was hätte es gebracht?</h2>
<p class="legend">{bt["games"]} Spiele ab {season_label(config.DISPLAY_FROM_SEASON)}, jedes getippt mit
Histogrammen, die nur die Saisons davor kannten, und gewertet mit den echten Toren.
Punkte nach der Regel {rule[0]}/{rule[1]}/{rule[2]}.</p>
<div class="scroll"><table class="plain"><thead><tr><th>Strategie</th><th class="n">Pkt/Spiel</th>
<th class="n">je Saison</th><th class="n" title="Unterschied zur Empfehlung je Spiel, mit 95-%-Intervall">gegen Empfehlung</th>
</tr></thead><tbody>{"".join(rows)}</tbody></table></div>
{promised}
<details class="table-view"><summary>Je Saison</summary><div class="scroll"><table class="plain"><thead><tr><th>Saison</th>
<th class="n">Spiele</th>{"".join(f'<th class="n">{h(v.split(" (")[0])}</th>' for v in strategies.values())}</tr>
</thead><tbody>{seasons}</tbody></table></div></details></section>"""

    body = f"""<section class="head"><h1>Kicktipp</h1>
<p class="sub">Was tippen? Punkte nach der Kicktipp-Standardregel: exaktes Ergebnis {rule[0]}, richtige Tordifferenz
{rule[1]} (nicht bei Remis), richtige Tendenz {rule[2]}. <a href="/api/kicktipp.csv">CSV</a></p>
<p><a href="/kicktipp/eintragen"><b>Bei Kicktipp eintragen</b></a> · <a href="/kicktipp/widget">iPhone-Widget</a></p></section>
{copy}
{market_note}
{"".join(parts)}
<p class="note"><b>Kurz:</b> Der Tipp ist der Siegtipp mit den meisten erwarteten Kicktipp-Punkten nach den
xG-Ergebnis-Wahrscheinlichkeiten von xG-Elo. Meist ist das 2:1 bzw. 1:2: Alle Siegtipps teilen sich die Tendenz-Punkte, ein
Tor Vorsprung ist der häufigste Sieg und 2:1 dabei das häufigste Ergebnis; bei klaren Favoriten 3:1. Remis werden nicht
getippt, sie haben in der Rückrechnung unten Punkte gekostet. Die Zahlen neben dem Tipp gelten für echte Ergebnisse.</p>
{_record_section(conn, fixtures[0]["season"] if fixtures else (queries.seasons(conn) or [0])[-1])}
{evidence}
{_models_section(data.get("models"))}
<section class="card"><h2>Woher die Quoten kommen</h2>
<p>Bei jeder Aktualisierung (07:20 und 23:40) liest xG-Elo die Quoten der kommenden Spiele und speichert jeden Stand mit
Zeitpunkt; dazu einmal etwa {config.ODDS_LEAD_MINUTES:.0f} Minuten vor jedem Anpfiff.
Für den Markt-Tipp gilt {_reading_rule()}. Quellen: <b>football-data.co.uk</b> (ohne Anmeldung; die Datei der kommenden Runde mit dem Schnitt mehrerer
Anbieter, dazu je Saison Vorab- und Schlussquoten für die Rückrechnung) und, mit einem kostenlosen Schlüssel in
<code>XGELO_ODDS_API_KEY</code>, <b>The Odds API</b> (Quoten mehrere Tage im Voraus, zwei Credits je Abruf). Die Quoten werden
ohne Buchmacher-Marge in Wahrscheinlichkeiten umgerechnet; die Wahrscheinlichkeit jedes Ergebnisses folgt aus 1-X-2 und
über/unter 2,5 Tore (Poisson-Torzahl, auf die 1-X-2-Werte des Markts skaliert).</p></section>
<section class="card"><h2>Wie es gerechnet wird</h2>
<p><b>Der Tipp</b> kommt aus den eigenen xG-Ergebnis-Wahrscheinlichkeiten von xG-Elo – dieselben wie im 5×5-Raster jedes
Spiels, nur vollständig bis 6:6: das Histogramm der gerundeten xG-Ergebnisse über der Elo-Differenz, verschoben um den Tilt
beider Vereine. Die erwarteten Punkte eines Siegtipps sind 2 × P(Sieg) + P(gleiche Tordifferenz) + P(genau dieses Ergebnis)
(bei der Regel 4/3/2); getippt wird der Siegtipp mit den meisten. Remis bleiben außen vor, weil gerundete xG viel öfter
unentschieden enden als echte Spiele.</p>
<p><b>Die Zahlen neben dem Tipp</b> (erwartete Punkte, Tendenz, Remis, andere Tipps) kommen aus einem zweiten Histogramm mit
den echten Ergebnissen derselben Spiele. Deshalb weichen sie von den xG-Wahrscheinlichkeiten auf den anderen Seiten ab, und
ein anderer Tipp kann um wenige Hundertstel vorn liegen. In der Rückrechnung brachte es keinen Vorteil, danach zu
tippen.</p></section>"""
    return page("Kicktipp", body, "/kicktipp", meta)


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _meetings(conn, home: str, away: str, home_name: str) -> tuple[str, str]:
    """Earlier Bundesliga meetings of the selected clubs, seen from the selected home club:
    a one-line summary for the forecast card and the section listing every meeting."""
    start, meetings = queries.head_to_head(conn, home, away)
    since = season_label(start)
    head = f'<h2>Bisherige Duelle <small>seit {since}</small></h2>'
    if not meetings:
        text = f"Seit {since} kein Bundesliga-Duell."
        return text, f'<section id="bilanz">{head}<p class="empty">{text}</p></section>'
    w = d = l = 0
    xg_for = xg_against = 0.0
    played = [m for m in meetings if m["xr_home"] is not None]
    for m in played:
        mine = m["home"] == home
        gf, ga = (m["xr_home"], m["xr_away"]) if mine else (m["xr_away"], m["xr_home"])
        w, d, l = w + (gf > ga), d + (gf == ga), l + (gf < ga)
        xg_for += m["xg_home"] if mine else m["xg_away"]
        xg_against += m["xg_away"] if mine else m["xg_home"]
    if played:
        n = len(played)
        summary = (f'{_count(n, "Duell", "Duelle")} gespielt · nach xG-Ergebnis {_count(w, "Sieg", "Siege")}, '
                   f'{d} Remis, {_count(l, "Niederlage", "Niederlagen")} für {h(home_name)} · '
                   f'xG je Spiel {xg(xg_for / n)} : {xg(xg_against / n)}')
    else:
        summary = "noch kein Duell gespielt"
    rows = "".join(_match_row(m, home) for m in meetings)
    section = (f'<section id="bilanz">{head}<p class="muted">{summary[0].upper() + summary[1:]}</p>'
               f'<div class="scroll"><table class="matches">{MATCH_HEAD}<tbody>{rows}</tbody></table></div></section>')
    return f'Seit {since}: {summary} · <a href="#bilanz">alle Spiele</a>', section


def duel_page(conn, meta: dict, home: str | None, away: str | None) -> str:
    pairs = queries.pairings(conn)
    if not pairs:
        body = ('<section class="head"><h1>Duelle</h1></section><p class="empty">Noch nicht berechnet – '
                'nach dem nächsten <code>python3 -m xgelo update</code> bzw. <code>compute</code> erscheinen hier '
                'alle Paarungen.</p>')
        return page("Duelle", body, "/duell", meta)
    by = {(p["home"], p["away"]): p for p in pairs}
    elo = {p["home"]: p["elo_home"] for p in pairs}
    names = {p["home"]: (p["home_name"], p["home_short"]) for p in pairs}
    clubs = sorted(elo, key=lambda k: (-elo[k], names[k][0]))
    if (home, away) not in by:
        home, away = clubs[0], clubs[1]
    d = {**by[(home, away)], "xr_home": None}
    options = [(k, f"{names[k][0]} ({num(elo[k])})") for k in clubs]
    form = (f'<form class="inline" method="get" action="/duell"><label>Heim {select("heim", options, home)}</label>'
            f'<label>Gast {select("gast", options, away)}</label><button type="submit">Anzeigen</button>'
            f'<a href="/duell?heim={h(away)}&amp;gast={h(home)}">Heimrecht tauschen</a></form>')
    real = conn.execute("SELECT id, kickoff FROM matches WHERE home = ? AND away = ? AND is_result = 0 "
                        "ORDER BY kickoff LIMIT 1", (home, away)).fetchone()
    fixture = (f' · angesetzt am <a href="/spiel/{h(real["id"])}">{date_de(real["kickoff"])}</a>' if real else "")
    top = " · ".join(f"{a}:{b} ({pct(p)})" for a, b, p in d["top_scores"])
    meet_line, meet_section = _meetings(conn, home, away, d["home_name"])
    detail = f"""<div class="cols even"><section class="card" id="detail"><h2>{h(d["home_name"])} – {h(d["away_name"])}</h2>
<p class="muted">Mit den Ratings von heute{fixture}</p>
{prob_grid(d["buckets"], big=True)}
{outcome_bar(d["p_home"], d["p_draw"], d["p_away"])}
<p class="legend">Heimsieg {pct(d["p_home"])} · Remis {pct(d["p_draw"])} · Auswärtssieg {pct(d["p_away"])} ·
Elo-Erwartung {pct(d["e_home"])}<br>Wahrscheinlichste xG-Ergebnisse: {top}</p>
<p class="legend">{meet_line}</p></section>
<section class="card"><h2>Berechnung</h2>{_calc_table(d)}</section></div>"""
    head_cells = "".join(f'<th class="n" title="{h(names[a][0])}"><a href="/verein/{h(a)}">{h(names[a][1])}</a></th>'
                         for a in clubs)
    trs = []
    for hk in clubs:
        cells = []
        for ak in clubs:
            if hk == ak:
                cells.append('<td class="self"></td>')
                continue
            p = by[(hk, ak)]
            sel = " hit" if (hk, ak) == (home, away) else ""
            cells.append(f'<td class="m{sel}" style="--p:{p["p_home"]:.3f}"><a href="/duell?heim={h(hk)}&amp;gast={h(ak)}" '
                         f'title="{h(names[hk][0])} – {h(names[ak][0])}: Heimsieg {pct(p["p_home"])}, Remis '
                         f'{pct(p["p_draw"])}, Auswärtssieg {pct(p["p_away"])}">{round_half_up(p["p_home"] * 100)}</a></td>')
        trs.append(f'<tr><th scope="row"><a href="/verein/{h(hk)}"><span class="long">{h(names[hk][0])}</span>'
                   f'<span class="short" title="{h(names[hk][0])}">{h(names[hk][1])}</span></a></th>{"".join(cells)}</tr>')
    matrix = (f'<div class="scroll"><table class="duels"><thead><tr><th class="corner">Heim ↓ · Gast →</th>{head_cells}'
              f'</tr></thead><tbody>{"".join(trs)}</tbody></table></div>')
    body = f"""<section class="head"><h1>Duelle</h1>
<p class="sub">Jeder gegen jeden: alle {len(pairs)} Paarungen der {len(clubs)} aktuellen Bundesligisten mit den Ratings von
heute, Heimvorteil {num(d["hfa"])} · <a href="/api/duelle.csv">CSV</a></p>{form}</section>
{detail}
<section class="card"><h2>Jeder gegen jeden</h2>
<p class="legend">Zeile = Heim, Spalte = Gast, sortiert nach Elo. Zahl und Farbe: Wahrscheinlichkeit eines Heimsiegs nach
xG-Ergebnis in Prozent. Ein Klick zeigt alle 25 xG-Ergebnisse der Paarung.</p>
{matrix}</section>
{meet_section}"""
    return page("Duelle", body, "/duell", meta)


def table_page(conn, meta: dict, season: str | None) -> str:
    seasons = queries.seasons(conn)
    if not seasons:
        return empty_page(meta)
    try:
        sel = int(season) if season else seasons[-1]
    except ValueError:
        sel = seasons[-1]
    if sel not in seasons:
        sel = seasons[-1]
    rows = queries.xg_table(conn, sel)
    trs = "".join(
        f'<tr><td class="n">{r["rank"]}</td><td>{team_link(r["key"], r["name"])}</td><td class="n">{r["games"]}</td>'
        f'<td class="n opt">{r["w"]}</td><td class="n opt">{r["d"]}</td><td class="n opt">{r["l"]}</td>'
        f'<td class="n">{r["gf"]}:{r["ga"]}</td><td class="n opt">{delta(r["gf"] - r["ga"])}</td>'
        f'<td class="n"><b>{r["pts"]}</b></td><td class="n muted opt">{xg(r["xgf"])}:{xg(r["xga"])}</td>'
        f'{_luck_cells(r)}</tr>'
        for r in rows)
    form = (f'<form class="inline" method="get" action="/tabelle"><label>Saison '
            f'{select("saison", [(s, season_label(s)) for s in reversed(seasons)], sel)}</label><button>Anzeigen</button></form>')
    body = f"""<section class="head"><h1>xG-Tabelle {season_label(sel)}</h1>
<p class="sub">Die Tabelle, wenn jedes Spiel mit seinem gerundeten xG-Ergebnis geendet hätte.</p>{form}</section>
<div class="scroll"><table class="plain xg-table"><thead><tr><th class="n">#</th><th>Verein</th><th class="n">Sp.</th>
<th class="n opt">S</th><th class="n opt">U</th><th class="n opt">N</th><th class="n">xG-Tore</th><th class="n opt">Diff.</th>
<th class="n">Pkt</th><th class="n opt">xG (ungerundet)</th><th class="n" title="Punkte mit den echten Toren derselben Spiele">Pkt echt</th>
<th class="n" title="echte Punkte minus xG-Punkte: positiv = mehr Punkte geholt, als die Chancen hergaben">Glück / Pech</th>
</tr></thead><tbody>{trs}</tbody></table></div>
<p class="legend"><b>Glück / Pech</b>: echte Punkte minus xG-Punkte aus denselben Spielen. Ein großes Plus
heißt: mehr Punkte geholt, als die Chancen hergaben (Effizienz, Torwart – oder Glück).</p>
<p class="legend phone-only">Siege, Remis, Niederlagen und die Tordifferenz zeigt das Querformat.</p>"""
    return page(f"xG-Tabelle {season_label(sel)}", body, "/tabelle", meta)


def _luck_cells(r: dict) -> str:
    """Real points and real minus xG points, if every game has its real result."""
    if not r["games"] or r["real_games"] != r["games"]:
        return '<td class="n muted">–</td><td class="n muted">–</td>'
    return f'<td class="n">{r["real_pts"]}</td><td class="n">{delta(r["real_pts"] - r["pts"])}</td>'


def _game_cell(m: dict) -> str:
    real = real_score(m)
    return (f'<a href="/spiel/{h(m["id"])}">{h(m["home_name"])} – {h(m["away_name"])}</a> '
            f'<b>{m["xr_home"]}:{m["xr_away"]}</b>{f" <small class=muted>(echt {real})</small>" if real else ""}')


def _rows(items, cells) -> str:
    return "".join("<tr>" + "".join(cells(i)) + "</tr>" for i in items)


def facts_page(conn, meta: dict, season: str | None) -> str:
    """Records and facts of the rated seasons (all, or one), ClubElo's summary style."""
    seasons, sel = facts.period(conn, season)
    if not seasons:
        return empty_page(meta)
    rows = facts.played(conn, seasons)
    span = season_label(sel) if sel else f"{season_label(seasons[0])} bis {season_label(seasons[-1])}"
    opts = [("alle", f"alle gewerteten Saisons ({season_label(seasons[0] if not sel else facts._periods(conn)[0])} bis heute)")]
    opts += [(s, season_label(s)) for s in reversed(facts._periods(conn))]
    form = (f'<form class="inline" method="get" action="/fakten"><label>Zeitraum {select("saison", opts, sel or "alle")}</label>'
            f'<button>Anzeigen</button></form>')

    pk = facts.peaks(conn, seasons)
    def peak_table(items, label):
        return ('<div class="scroll"><table class="plain"><thead><tr><th class="n">#</th><th>Verein</th>'
                f'<th class="n">{label}</th><th>erreicht am</th><th title="Spiel, nach dem der Wert erreicht war, mit xG-Ergebnis">nach Spiel (xG)</th></tr></thead><tbody>'
                + _rows(enumerate(items, 1), lambda x: [
                    f'<td class="n">{x[0]}</td>', f'<td>{team_link(x[1]["key"], x[1]["name"])}</td>',
                    f'<td class="n"><b>{num(x[1]["elo"])}</b></td>', f'<td class="when">{date_de(x[1]["date"])}</td>',
                    f'<td>{_game_cell(x[1]["match"])}</td>'])
                + "</tbody></table></div>")
    peaks = peak_table(pk, "Höchstwert")
    lows = peak_table(facts.peaks(conn, seasons, lowest=True), "Tiefstwert")
    series = [team_series(conn, p["key"], p["name"], f"s{i}", seasons[0], seasons[-1])[0] for i, p in enumerate(pk[:4])]
    chart = charts.line_chart(with_gaps(series), bands=charts.season_bands(seasons[0], seasons[-1]),
                              x_ticks=charts.month_ticks(sel) if sel else None,
                              y_format=num, y_label="Elo-Verlauf der stärksten Vereine", chart_id="facts-chart")

    ch = facts.elo_change(conn, seasons)
    def change_rows(items):
        return _rows(items, lambda r: [f'<td>{team_link(r["key"], r["name"])}</td>', f'<td class="n">{num(r["from"])}</td>',
                                       f'<td class="n">{num(r["to"])}</td>', f'<td class="n"><b>{delta(r["change"])}</b></td>',
                                       f'<td class="n muted">{r["games"]}</td>'])
    change_head = ('<thead><tr><th>Verein</th><th class="n">von</th><th class="n">bis</th><th class="n">±</th>'
                   '<th class="n">Spiele</th></tr></thead>')
    changes = (f'<div class="cols even"><div><h3>Gewinner</h3><div class="scroll"><table class="plain">{change_head}<tbody>'
               f'{change_rows(ch[:6])}</tbody></table></div></div><div><h3>Verlierer</h3><div class="scroll"><table class="plain">'
               f'{change_head}<tbody>{change_rows(list(reversed(ch[-6:])))}</tbody></table></div></div></div>')

    def game_table(items, extra_head, extra) -> str:
        return ('<div class="scroll"><table class="plain"><thead><tr><th>Datum</th><th>Spiel (xG-Ergebnis)</th>'
                f'<th class="n">xG</th>{extra_head}</tr></thead><tbody>'
                + _rows(items, lambda m: [f'<td class="when">{date_de(m["kickoff"])}</td>', f'<td>{_game_cell(m)}</td>',
                                          f'<td class="n muted">{xg(m["xg_home"])}:{xg(m["xg_away"])}</td>', *extra(m)])
                + "</tbody></table></div>")

    up = game_table(facts.upsets(rows), '<th class="n" title="Siegchance des Siegers vor dem Spiel">Siegchance</th>',
                    lambda m: [f'<td class="n"><b>{pct(m["p_win"])}</b></td>'])
    sw = game_table(facts.biggest_swings(rows), '<th class="n">ΔElo</th>',
                    lambda m: [f'<td class="n"><b>{dec(abs(m["delta"]), 1)}</b></td>'])
    lop = game_table(facts.lopsided(rows), "", lambda m: [])
    lk = game_table(facts.luck(rows), "", lambda m: [])
    tx = ('<div class="scroll"><table class="plain"><thead><tr><th>Datum</th><th>Verein</th><th class="n">xG</th><th>Spiel</th>'
          '</tr></thead><tbody>'
          + _rows(facts.top_xg(rows), lambda m: [f'<td class="when">{date_de(m["kickoff"])}</td>',
                                                 f'<td>{team_link(m["team"], m["home_name"] if m["team"] == m["home"] else m["away_name"])}</td>',
                                                 f'<td class="n"><b>{xg(m["xg"])}</b></td>', f'<td>{_game_cell(m)}</td>'])
          + "</tbody></table></div>")
    st = facts.streaks(rows)
    def streak_table(items):
        return ('<div class="scroll"><table class="plain"><thead><tr><th>Verein</th><th class="n">Spiele</th><th>Zeitraum</th>'
                '</tr></thead><tbody>'
                + _rows(items, lambda r: [f'<td>{team_link(r["key"], r["name"])}</td>', f'<td class="n"><b>{r["length"]}</b></td>',
                                          f'<td class="muted">{date_de(r["from"], False)} – {date_de(r["to"], False)}</td>'])
                + "</tbody></table></div>")
    streaks = (f'<div class="cols even"><div><h3>Ohne xG-Niederlage</h3>{streak_table(st["unbeaten"])}</div>'
               f'<div><h3>xG-Siege in Folge</h3>{streak_table(st["wins"])}</div></div>')

    extra = ""
    if not sel:
        champ = facts.champions(conn, seasons)
        crow = []
        for c in champ:
            running = c["games"] < 34
            same = c["xg"]["key"] == c["real"]["key"]
            real_cell = (team_link(c["real"]["key"], c["real"]["name"]) if c["complete"]
                         else '<span class="muted">unvollständig</span>')
            real_pts = f' <small class="muted">{c["real"]["real_pts"]} Pkt</small>' if c["complete"] else ""
            crow.append(f'<tr><td>{season_label(c["season"])}{" <small class=muted>(läuft)</small>" if running else ""}</td>'
                        f'<td>{team_link(c["xg"]["key"], c["xg"]["name"])} <small class="muted">{c["xg"]["pts"]} Pkt</small></td>'
                        f'<td>{real_cell}{real_pts}</td>'
                        f'<td class="n">{"✓" if same and c["complete"] else ""}</td></tr>')
        rec = facts.season_records(conn, seasons)
        extra = f"""<section><h2>xG-Meister und echter Meister</h2>
<div class="scroll"><table class="plain"><thead><tr><th>Saison</th><th>xG-Meister</th><th>echter Meister</th><th class="n">gleich</th>
</tr></thead><tbody>{"".join(crow)}</tbody></table></div>
<p class="legend">xG-Meister: Platz 1 der xG-Tabelle. Echter Meister: die meisten echten Punkte aus denselben Spielen
(bei laufender Saison: der Tabellenführer).</p></section>
<section><h2>Meiste xG-Punkte in einer Saison</h2><div class="scroll"><table class="plain"><thead><tr><th>Saison</th>
<th>Verein</th><th class="n">S–U–N</th><th class="n">xG-Tore</th><th class="n">Pkt</th></tr></thead><tbody>
{_rows(rec, lambda r: [f'<td>{season_label(r["season"])}</td>', f'<td>{team_link(r["key"], r["name"])}</td>',
                       f'<td class="n">{r["w"]}–{r["d"]}–{r["l"]}</td>', f'<td class="n">{r["gf"]}:{r["ga"]}</td>',
                       f'<td class="n"><b>{r["pts"]}</b></td>'])}</tbody></table></div></section>"""

    body = f"""<section class="head"><h1>Fakten</h1>
<p class="sub">Rekorde und Besonderheiten der gewerteten Saisons · {span} · {len(rows)} Spiele</p>{form}</section>
<section><h2>Höchststände</h2>{peaks}
<p class="legend">Die höchste Elo jedes Vereins im Zeitraum und das Spiel, nach dem sie erreicht war.</p></section>
<section><h2>Tiefststände</h2>{lows}
<p class="legend">Die niedrigste Elo jedes Vereins im Zeitraum und das Spiel, nach dem sie erreicht war.</p></section>
<section class="card"><h2>Elo-Verlauf der vier besten</h2>{chart}</section>
<section><h2>Elo gewonnen und verloren</h2>{changes}</section>
<section><h2>Größte Überraschungen</h2>{up}
<p class="legend">xG-Siege der Mannschaft mit der kleinsten Siegchance vor dem Spiel.</p></section>
<section><h2>Größte Elo-Sprünge in einem Spiel</h2>{sw}</section>
<section><h2>Deutlichste xG-Ergebnisse</h2>{lop}</section>
<section><h2>Die meisten xG eines Teams in einem Spiel</h2>{tx}</section>
<section><h2>Glück und Pech</h2>{lk}
<p class="legend">Spiele, deren echtes Ergebnis gegen die xG-Tendenz ausging – nach dem Abstand der xG sortiert.</p></section>
<section><h2>Serien</h2>{streaks}</section>
{extra}"""
    return page("Fakten", body, "/fakten", meta)


SOURCE_LABEL = {"curated": "kuratiert", "openligadb": "OpenLigaDB", "unverified": "unbestätigt"}


def transitions_page(conn, meta: dict) -> str:
    groups: dict[int, list] = {}
    for t in queries.transitions(conn):
        groups.setdefault(t["season"], []).append(t)
    parts = []
    for season, items in groups.items():
        lis = []
        for t in items:
            pp = f'{t["promoted_pos"]}. der 2. Liga' if t["promoted_pos"] else "Platz unbekannt"
            src = (f'{team_link(t["relegated"], t["relegated_name"])} ({t["relegated_pos"] or "?"}. der Bundesliga)'
                   if t["relegated"] else "Mittel der Absteiger")
            lis.append(f'<li>{team_link(t["promoted"], t["promoted_name"])} <span class="muted">({pp})</span> '
                       f'übernimmt <b>{num(t["elo"])}</b> von {src} '
                       f'<span class="badge {t["source"]}">{SOURCE_LABEL.get(t["source"], t["source"])}</span></li>')
        note = next((t["note"] for t in items if t["note"]), "")
        parts.append(f'<section class="card"><h2>Saison {season_label(season)}</h2><ul class="plain">{"".join(lis)}</ul>'
                     + (f'<p class="legend">{h(note)}</p>' if note else "") + "</section>")
    body = f"""<section class="head"><h1>Auf- &amp; Abstieg</h1>
<p class="sub">Für die 2. Bundesliga gibt es hier keine xG-Daten. Ein Aufsteiger übernimmt deshalb die Elo eines
Absteigers – nach Platz: der bestplatzierte Aufsteiger erhält die Elo des bestplatzierten Absteigers, und so weiter.
Der Tilt eines Aufsteigers startet bei 1.</p></section>
<div class="cols even">{"".join(parts) or '<p class="empty">Noch keine Saisonwechsel in den Daten.</p>'}</div>"""
    return page("Auf- & Abstieg", body, "/aufstieg", meta)


def _forecast_section(conn) -> str:
    rep = queries.forecast_report(conn)
    head = '<h2 id="prognoseguete">Prognosegüte</h2>'
    if not rep:
        return head + '<p class="empty">Noch keine bewerteten Spiele.</p>'
    t = rep["total"]
    dec3 = lambda x: f"{x:.3f}".replace(".", ",")
    pct1 = lambda x: f"{x * 100:.1f}%".replace(".", ",")
    summary = (
        '<div class="scroll"><table class="plain eval"><thead><tr><th></th><th class="n">xG-Elo</th>'
        '<th class="n">ohne Elo</th></tr></thead><tbody>'
        f'<tr><th scope="row">Tendenz getroffen (Heimsieg, Remis, Auswärtssieg)</th><td class="n">{pct(t.hit)}</td>'
        f'<td class="n">{pct(t.hit_base)}</td></tr>'
        f'<tr><th scope="row">RPS der 1X2-Wahrscheinlichkeiten (0 = perfekt)</th><td class="n">{dec3(t.rps)}</td>'
        f'<td class="n">{dec3(t.rps_base)}</td></tr>'
        f'<tr><th scope="row">Wahrscheinlichkeit des eingetretenen Felds im 5×5-Raster (geometrisches Mittel)</th>'
        f'<td class="n">{pct1(t.field_p)}</td><td class="n">{pct1(t.field_p_base)}</td></tr>'
        '</tbody></table></div>')
    season_rows = "".join(
        f'<tr><td>{season_label(season)}</td><td class="n">{sc.n}</td><td class="n">{pct(sc.hit)}</td>'
        f'<td class="n opt">{dec3(sc.rps)}</td><td class="n opt">{dec3(sc.rps_base)}</td>'
        f'<td class="n">{delta(sc.rps_gain * 100)}%</td></tr>' for season, sc in rep["seasons"])
    seasons = ('<div class="scroll"><table class="plain eval"><thead><tr><th>Saison</th><th class="n">Spiele</th>'
               '<th class="n">Tendenz getroffen</th><th class="n opt">RPS</th><th class="n opt">RPS ohne Elo</th>'
               '<th class="n">RPS besser um</th></tr></thead><tbody>' + season_rows + "</tbody></table></div>")
    cal = rep["calibration"]
    ticks = [(x / 10, f"{x * 10}%") for x in range(0, 11, 2)]
    chart = charts.line_chart(
        [{"name": "eingetreten", "cls": "s0",
          "points": [(b["mean"], b["freq"], f'{b["n"]} Prognosen zwischen {b["lo"] * 100:.0f} und '
                                            f'{b["hi"] * 100:.0f} %') for b in cal]},
         {"name": "perfekt kalibriert", "cls": "ref", "points": [(b["mean"], b["mean"]) for b in cal]}],
        x_kind="number", x_min=0, x_max=1, y_min=0, y_max=1, x_ticks=ticks, height=300,
        y_format=lambda v: f"{v * 100:.0f}%", x_format=lambda x: f"Vorhersage {x * 100:.0f} %",
        v_format=lambda v: f"{v * 100:.0f} %", chart_id="calibration-chart",
        markers=[{"x": b["mean"], "y": b["freq"], "cls": "s0",
                  "title": f'Vorhersage {b["mean"] * 100:.0f} %, eingetreten {b["freq"] * 100:.0f} %'} for b in cal],
        y_label="Kalibrierung: vorhergesagte gegen eingetretene Häufigkeit")
    cal_rows = "".join(
        f'<tr><td>{b["lo"] * 100:.0f}–{b["hi"] * 100:.0f} %</td><td class="n">{b["n"]}</td>'
        f'<td class="n">{pct1(b["mean"])}</td><td class="n">{pct1(b["freq"])}</td></tr>' for b in cal)
    cal_table = ('<details class="table-view"><summary>Werte als Tabelle</summary><div class="scroll">'
                 '<table class="plain"><thead><tr><th>Bereich</th><th class="n">Prognosen</th>'
                 '<th class="n">Ø Vorhersage</th><th class="n">eingetreten</th></tr></thead><tbody>'
                 + cal_rows + "</tbody></table></div></details>")
    if rep["walk_forward"]:
        how = ("und zwar ohne Blick in die Zukunft: Die Elo-Werte kennen nur frühere Spiele, und das "
               "Ergebnis-Histogramm wird für diese Auswertung zu Beginn jeder Saison nur aus den Spielen davor "
               f"geschätzt – so, als liefe das System seit {season_label(config.FIRST_SEASON)} live.")
        inside = rep["in_sample_total"]
        note = ("Die Prognosen auf den Spielseiten rechnen dagegen mit dem Histogramm aus allen Spielen, so wie "
                "ClubElo seine Historie mit dem aktuellen System rechnet." + (
                    f" Über dieselben Spiele läge ihr RPS bei {dec3(inside.rps)} statt {dec3(t.rps)}."
                    if inside else ""))
    else:
        how = "die Elo-Werte jeder Prognose kennen nur frühere Spiele."
        note = ("Das Histogramm, das die Elo-Differenz in Wahrscheinlichkeiten übersetzt, ist hier noch aus allen "
                "Spielen geschätzt, auch aus den bewerteten; die Werte sind dadurch leicht geschönt. Nach der "
                "nächsten Berechnung erscheint die Auswertung ohne Blick in die Zukunft.")
    return f"""{head}
<p>Wie gut treffen die Wahrscheinlichkeiten <i>vor</i> dem Anpfiff das gerundete xG-Ergebnis? Bewertet werden
alle {t.n} Spiele ab {season_label(rep["from_season"])}, {how} Maßstab ist eine Prognose ohne Elo, die jedem
Spiel dieselbe Durchschnittsverteilung aller bewerteten Spiele gibt. Der RPS (Ranked Probability Score) bewertet
Heimsieg, Remis und Auswärtssieg zusammen; kleiner ist besser.</p>
{summary}
<h3>Je Saison</h3>
{seasons}
<h3>Kalibrierung</h3>
<p>Alle Heimsieg-, Remis- und Auswärtssieg-Wahrscheinlichkeiten, nach Höhe gruppiert: Von den Ausgängen, denen
das System rund 30 % gab, sollten auch rund 30 % eingetreten sein. Punkte nahe der gestrichelten Diagonale
bedeuten ehrliche Wahrscheinlichkeiten.</p>
{chart}
{cal_table}
<p class="muted">{note}</p>"""


def system_page(conn, meta: dict) -> str:
    sources_text = "; ".join(f"{h(source_label(k))}: {n} Spiele" for k, n in queries.xg_sources(conn)) or "noch keine"
    hist = meta.get("histogram") or {}
    curve = hist.get("curve") or []
    if curve:
        dr_label = lambda x: f"Elo-Differenz {int(x):+d}" if x else "Elo-Differenz 0"
        ticks = [(x, f"{x:+d}" if x else "0") for x in range(-600, 601, 200)]
        outcome = charts.line_chart(
            [{"name": "Heimsieg", "cls": "s0", "points": [(r["dr"], r["home"]) for r in curve]},
             {"name": "Remis", "cls": "draw", "points": [(r["dr"], r["draw"]) for r in curve]},
             {"name": "Auswärtssieg", "cls": "s1", "points": [(r["dr"], r["away"]) for r in curve]},
             {"name": "Elo-Erwartung E", "cls": "ref", "points": [(r["dr"], r["elo"]) for r in curve]}],
            x_kind="number", y_min=0, y_max=1, y_format=lambda v: f"{v * 100:.0f}%", x_format=dr_label,
            height=280, x_ticks=ticks, chart_id="curve-chart",
            y_label="Ergebniswahrscheinlichkeit nach Elo-Differenz")
        totals = charts.line_chart(
            [{"name": "Erwartete Torsumme", "cls": "s0", "points": [(r["dr"], r["total"]) for r in curve]}],
            x_kind="number", y_format=lambda v: f"{v:.1f}".replace(".", ","), x_format=dr_label,
            v_format=lambda v: f"{v:.2f} xG-Tore".replace(".", ","), height=220, x_ticks=ticks,
            chart_id="total-chart", y_label="Erwartete Torsumme nach Elo-Differenz")
        rows = "".join(
            f'<tr><td class="n">{r["dr"]:+d}</td><td class="n">{pct(r["home"])}</td><td class="n">{pct(r["draw"])}</td>'
            f'<td class="n">{pct(r["away"])}</td><td class="n">{pct(r["elo"])}</td>'
            f'<td class="n">{xg(r["total"])}</td></tr>' for r in curve)
        curve_table = ('<details class="table-view"><summary>Werte als Tabelle</summary><div class="scroll">'
                       '<table class="plain"><thead><tr><th class="n">dr</th><th class="n">Heimsieg</th>'
                       '<th class="n">Remis</th><th class="n">Auswärtssieg</th><th class="n">E</th>'
                       '<th class="n">Torsumme</th></tr></thead><tbody>' + rows + "</tbody></table></div></details>")
    else:
        outcome = totals = '<p class="empty">Noch nicht berechnet.</p>'
        curve_table = ""
    support = hist.get("support")
    support_note = (f" Elo-Differenzen jenseits von ±{num(support[1])} kamen zu selten vor; dort gilt unverändert die "
                    "Verteilung am Rand des Datenbereichs." if support and support[1] < config.HIST_GRID_MAX else "")
    try:
        last_curated = max(promotions.load_curated(), default=None)
    except (OSError, ValueError):  # broken promotions.local.json: compute reports it, the page stays up
        last_curated = None
    curated_text = (f"bis zum Wechsel in die Saison {season_label(last_curated)} sind sie kuratiert hinterlegt, "
                    "danach liest das System die 2.-Liga-Tabelle von OpenLigaDB." if last_curated else
                    "das System liest die Reihenfolge der Aufsteiger aus der 2.-Liga-Tabelle von OpenLigaDB.")
    hfa = queries.hfa_history(conn)
    hfa_chart = (charts.line_chart([{"name": "Heimvorteil", "cls": "s0", "points": [
        (charts.day_number(d), v) for d, v in hfa]}],
        bands=charts.season_bands(config.FIRST_SEASON, queries.season_of(hfa[-1][0])), height=240,
        v_format=lambda v: f"{v:.1f} Elo".replace(".", ","), chart_id="hfa-chart",
        y_label="Heimvorteil") if hfa else "")
    body = f"""<section class="head"><h1>Das System</h1>
<p class="sub">ClubElo-Methodik für die Bundesliga – mit gerundeten xG-Werten statt echter Tore.</p></section>
<article class="prose">
<h2>Die Idee</h2>
<p>Jedes Bundesliga-Spiel geht nicht mit seinem echten Ergebnis in die Wertung ein, sondern mit dem
<b>xG-Ergebnis</b>: die Expected Goals beider Teams am Spielende, jeweils auf die nächste ganze Zahl gerundet
(ab ,5 aufgerundet). Aus 2,37 : 0,81 wird 2 : 1, aus 1,49 : 0,51 ein 1 : 1. Echte Tore und Punkte spielen für
das Rating keine Rolle – sie werden nur gebraucht, um die reale Tabelle für Auf- und Abstieg zu kennen.</p>

<h2>Elo-Formel (wie ClubElo)</h2>
<p>Vor jedem Spiel wird die erwartete Punktausbeute der Heimmannschaft berechnet, Remis zählt als halber Sieg:</p>
<pre>E = 1 / (10^(−dr/400) + 1)        dr = Elo Heim − Elo Gast + HFA</pre>
<p>Nach dem Spiel tauschen beide Teams Punkte aus. R ist 1, ½ oder 0 nach dem xG-Ergebnis:</p>
<pre>ΔElo_1X2 = (R − E) · k             k = {config.K_FACTOR:.0f}</pre>
<h3>Tordifferenz</h3>
<p>Wie bei ClubElo wächst der Austausch mit der Wurzel der Tordifferenz – normiert so, dass im Mittel genau
ΔElo<sub>1X2</sub> getauscht wird. p<sub>m</sub> ist die Wahrscheinlichkeit, mit genau m Toren Unterschied zu
gewinnen (bzw. zu verlieren), p<sub>1X2</sub> die Wahrscheinlichkeit, überhaupt zu gewinnen (bzw. zu verlieren):</p>
<pre>ΔElo_1Tor = ΔElo_1X2 / Σ_m ( √m · p_m / p_1X2 )
ΔElo      = ΔElo_1Tor · √Tordifferenz</pre>
<h3>Heimvorteil (HFA)</h3>
<p>Der Heimvorteil wird zur Elo-Differenz addiert und einmal pro Spieltag-Datum angepasst – gewinnen die
Heimteams eines Tages mehr Elo als erwartet, steigt er:</p>
<pre>HFA += Σ ΔElo_Heimteams · {de(config.HFA_UPDATE_RATE)}</pre>
<p>Aktuell: <b>{num(meta.get("hfa"))} Elo-Punkte</b> (Startwert {config.HFA_START:.0f}).</p>
{hfa_chart}
<h3 id="tilt">Tilt</h3>
<p>Tilt misst die Offensivität eines Teams, nicht seine Stärke (das ist die Aufgabe von Elo): Fallen in seinen
Spielen mehr xG-Tore als erwartet, steigt er. Startwert 1:</p>
<pre>Tilt_neu = {de(config.TILT_KEEP)} · Tilt_alt + {de(config.TILT_LEARN)} · Torsumme / Tilt_Gegner / erwartete_Torsumme</pre>

<h2>Wahrscheinlichkeiten der xG-Ergebnisse</h2>
<p>Wie bei ClubElo stammen die Ergebniswahrscheinlichkeiten aus einem <b>Ergebnis-Histogramm über die
Elo-Differenz</b>: Für jede Differenz dr wird gezählt, wie oft welches (xG-)Ergebnis vorkam. ClubElo hat dafür ein
Jahrhundert an Spielen; hier sind es {hist.get("games", 0)} Bundesliga-Spiele. Deshalb wird das Histogramm über dr
geglättet – mit einer lokal-linearen Kernregression (Gauß-Kern, Breite {config.HIST_BANDWIDTH:.0f} Elo, die wächst,
bis mindestens {config.HIST_MIN_EFFECTIVE_N:.0f} Spiele Gewicht haben). Die lokal-lineare Form verhindert, dass die
Ränder zur Mitte hin verzerrt werden. Jedes Spiel geht zusätzlich gespiegelt (−dr, Gast/Heim getauscht) ein, weil
der Heimvorteil schon in dr steckt.{support_note}</p>
{outcome}
{curve_table}
<p>Der Tilt beider Teams verschiebt anschließend die erwartete Torsumme (Histogramm-Mittel · Tilt Heim · Tilt
Gast), ohne die Sieg-/Remis-/Niederlagen-Wahrscheinlichkeiten zu verändern – Stärke bleibt Sache von Elo.
Angezeigt werden die 25 Felder 0, 1, 2, 3 und X (4 oder mehr) für beide Teams, auf ganze Prozent gerundet.</p>
{totals}
<p>Ratings und Histogramm hängen voneinander ab (die Normierung der Tordifferenz nutzt p<sub>m</sub>). Deshalb wird
die ganze Historie wiederholt durchgerechnet, bis sich kein Rating mehr um mehr als {config.FIT_TOLERANCE} Elo
ändert (zuletzt {meta.get("iterations") or "–"} Durchläufe).</p>

<h2>Auf- und Abstieg</h2>
<p>Gewertet wird nur die Bundesliga. Ein Aufsteiger übernimmt die Elo eines Absteigers nach Platz: der
bestplatzierte Aufsteiger der 2. Liga die Elo des bestplatzierten Absteigers, der zweite die des zweiten usw.
Die Plätze stammen aus der realen Abschlusstabelle; {curated_text} <a href="/aufstieg">Alle Saisonwechsel</a>.</p>

{_forecast_section(conn)}

<h2 id="betrieb">Betrieb</h2>
{operator_notes(meta, [dict(r) for r in manual.played_without_xg(conn)])}
<h2>Daten und Annahmen</h2>
<table class="plain params"><tbody>
<tr><th>xG-Quellen</th><td>{sources_text}. Bundesliga ab {season_label(config.FIRST_SEASON)}.
Understat und xgscore.io rechnen xG mit verschiedenen Modellen; welche Quelle ein Spiel hat, steht auf seiner Seite.</td></tr>
<tr><th>Startwerte, Einschwingphase</th><td>{season_label(config.FIRST_SEASON)} bis {season_label(config.DISPLAY_FROM_SEASON - 1)}.
{"Die Startwerte der ersten Saison kommen aus der echten Tabelle der Saison davor: " + de(config.START_PER_GOAL)
 + " Elo je Tor Tordifferenz pro Spiel um " + f"{config.START_ELO:.0f}" + "; Aufsteiger übernehmen den Wert eines Absteigers. "
 + "Damit sind die Prognosen schon in der ersten Saison fast so gut wie später, und ab der dritten Saison ändern die "
 + "Startwerte keine Prognose mehr." if config.START_FROM_TABLE else
 f"Alle Teams starten mit {config.START_ELO:.0f}."}</td></tr>
<tr><th>k-Faktor</th><td>{config.K_FACTOR:.0f}</td></tr>
<tr><th>HFA</th><td>Start {config.HFA_START:.0f}, Anpassung {de(config.HFA_UPDATE_RATE)} · ΣΔElo pro Tag</td></tr>
<tr><th>Tilt</th><td>Start {config.TILT_START:.0f}, Gewichte {de(config.TILT_KEEP)} / {de(config.TILT_LEARN)}</td></tr>
<tr><th>Rundung</th><td>xG auf die nächste ganze Zahl, ,5 aufwärts; Anzeige von Elo und Prozent ganzzahlig</td></tr>
<tr><th>Histogramm</th><td>{h(hist.get("source", "–"))} · Raster {config.HIST_GRID_STEP} Elo · bis {config.GOAL_CAP} Tore je Team{f" · Datenbereich ±{num(support[1])} Elo" if support else ""}</td></tr>
</tbody></table>
<p class="muted">Formeln und Konstanten nach der Systembeschreibung von
<a href="http://clubelo.com/System">clubelo.com/System</a>. Diese Seite ist ein privates Projekt und nicht mit
ClubElo verbunden.</p>
</article>"""
    return page("System", body, "/system", meta)


def api_page(meta: dict) -> str:
    today = date.today().isoformat()
    body = f"""<section class="head"><h1>API</h1>
<p class="sub">CSV-Schnittstellen im Stil der ClubElo-API.</p></section>
<article class="prose"><table class="plain api"><thead><tr><th>Pfad</th><th>Inhalt</th></tr></thead><tbody>
<tr><td><a href="/api/rangliste.csv"><code>/api/rangliste.csv</code></a> · <a href="/api/{today}"><code>/api/{today}</code></a></td>
<td>Rangliste an einem Datum (<code>?datum=JJJJ-MM-TT</code>): Rank, Club, Country, Level, Elo, From, To</td></tr>
<tr><td><a href="/api/verein/bayern-muenchen.csv"><code>/api/verein/&lt;verein&gt;.csv</code></a> · <a href="/api/Bayern"><code>/api/Bayern</code></a></td>
<td>Elo-Historie eines Vereins als Intervalle From–To</td></tr>
<tr><td><a href="/api/spiele.csv"><code>/api/spiele.csv</code></a></td>
<td>Alle Spiele (<code>?saison=2020</code>): xG, xG-Ergebnis, Elo vorher, HFA, Wahrscheinlichkeiten, ΔElo</td></tr>
<tr><td><a href="/api/vorschau.csv"><code>/api/vorschau.csv</code></a> · <a href="/api/Fixtures"><code>/api/Fixtures</code></a></td>
<td>Offene Partien mit 1X2 und den 25 xG-Ergebnis-Wahrscheinlichkeiten (R:0-0 … R:X-X)</td></tr>
<tr><td><a href="/api/kicktipp.csv"><code>/api/kicktipp.csv</code></a></td>
<td>Kicktipp-Tipps der offenen Partien: Tipp, erwartete Punkte, Wahrscheinlichkeiten, Anstoß (deutsche Zeit), Tipp nach Wettquoten</td></tr>
<tr><td><a href="/api/duelle.csv"><code>/api/duelle.csv</code></a></td>
<td>Jeder gegen jeden: alle Paarungen der aktuellen Vereine mit den Ratings von heute, 1X2 und R:0-0 … R:X-X</td></tr>
<tr><td><a href="/api/status.json"><code>/api/status.json</code></a></td><td>Zeitpunkt von Berechnung und letztem Abruf,
HFA, Hinweise, Aktualität (<code>stale</code>, <code>overdue_matches</code>)</td></tr>
</tbody></table></article>"""
    return page("API", body, "/api", meta)
