"""Server-side SVG charts. Hover tooltips are added by static/app.js, which
reads the point list from the <script type="application/json"> next to the SVG."""

import json
import math
from datetime import date, timedelta
from html import escape

EPOCH = date(1970, 1, 1)


def day_number(iso: str) -> int:
    return (date.fromisoformat(iso[:10]) - EPOCH).days


def day_label(day: float) -> str:
    return (EPOCH + timedelta(days=int(day))).strftime("%d.%m.%Y")


def _nice_step(span: float, target: int = 6) -> float:
    raw = span / max(target, 1)
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def line_chart(series: list[dict], *, width: int = 900, height: int = 320, x_kind: str = "date",
               y_label=None, y_min: float | None = None, y_max: float | None = None,
               x_min: float | None = None, x_max: float | None = None,
               y_format=lambda v: f"{v:.0f}", v_format=None, x_format=None,
               bands: list[tuple] | None = None, markers: list[dict] | None = None,
               vline: float | None = None, x_ticks: list[tuple] | None = None,
               chart_id: str = "chart") -> str:
    """series: [{"name", "cls", "points": [(x, y) | (x, y, extra) | None, ...], "aux": bool}]
    None inside points breaks the line. An "aux" series (e.g. the dashed bridge over a
    gap in the data) is drawn only: no legend entry, no hover values. x is a day number (x_kind="date") or any number.
    The hover layer shows x_format(x) as heading and, per series, v_format(y) plus the
    optional extra text of the point (v_format defaults to y_format)."""
    v_format = v_format or y_format
    if x_format is None:
        x_format = day_label if x_kind == "date" else (lambda x: f"{x:g}")
    pad_l, pad_r, pad_t, pad_b = 52, 14, 14, 30
    pts = [p for s in series for p in s["points"] if p is not None]
    if not pts:
        return '<p class="empty">Keine Daten für das Diagramm.</p>'
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0 = min(xs) if x_min is None else x_min
    x1 = max(xs) if x_max is None else x_max
    if x1 == x0:
        x1 = x0 + 1
    lo = min(ys) if y_min is None else y_min
    hi = max(ys) if y_max is None else y_max
    if hi - lo < 1e-9:
        hi, lo = hi + 1, lo - 1
    step = _nice_step(hi - lo)
    if y_min is None:
        lo = math.floor(lo / step) * step
    if y_max is None:
        hi = math.ceil(hi / step) * step
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b

    def sx(x):
        return pad_l + (x - x0) / (x1 - x0) * iw

    def sy(y):
        return pad_t + (hi - y) / (hi - lo) * ih

    out = [f'<svg class="chart" id="{chart_id}" viewBox="0 0 {width} {height}" role="img" tabindex="0" '
           f'preserveAspectRatio="xMidYMid meet" aria-label="{escape(y_label or "Diagramm")}">']
    for i, (bx0, bx1, label) in enumerate(bands or []):
        a, b = max(bx0, x0), min(bx1, x1)
        if b <= a:
            continue
        cls = "band" if i % 2 == 0 else "band alt"
        out.append(f'<rect class="{cls}" x="{sx(a):.1f}" y="{pad_t}" width="{sx(b) - sx(a):.1f}" height="{ih}"/>')
        if label and sx(b) - sx(a) > 26:
            out.append(f'<text class="band-label" x="{(sx(a) + sx(b)) / 2:.1f}" y="{height - 10}" '
                       f'text-anchor="middle">{escape(label)}</text>')
    v = lo
    y_ticks = []
    while v <= hi + 1e-9:
        y = sy(v)
        out.append(f'<line class="grid" x1="{pad_l}" x2="{width - pad_r}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(f'<text class="tick" x="{pad_l - 6}" y="{y + 4:.1f}" text-anchor="end">{escape(y_format(v))}</text>')
        y_ticks.append((y / height * 100, y_format(v)))
        v += step
    for xv, label in x_ticks or []:
        if x0 <= xv <= x1:
            out.append(f'<line class="grid" x1="{sx(xv):.1f}" x2="{sx(xv):.1f}" y1="{pad_t}" y2="{pad_t + ih}"/>')
            out.append(f'<text class="tick" x="{sx(xv):.1f}" y="{height - 10}" text-anchor="middle">{escape(label)}</text>')
    if vline is not None and x0 <= vline <= x1:
        out.append(f'<line class="vline" x1="{sx(vline):.1f}" x2="{sx(vline):.1f}" y1="{pad_t}" y2="{pad_t + ih}"/>')
    hover = []
    for s in series:
        segs, cur = [], []
        for p in s["points"]:
            if p is None:
                if cur:
                    segs.append(cur)
                cur = []
            else:
                cur.append(p)
        if cur:
            segs.append(cur)
        for seg in segs:
            d = "M" + " L".join(f"{sx(p[0]):.1f},{sy(p[1]):.1f}" for p in seg)
            out.append(f'<path class="line {s.get("cls", "s0")}" d="{d}"/>')
        if s.get("aux"):
            continue
        hover.append({"name": s["name"], "cls": s.get("cls", "s0"),
                      "pts": [[round(sx(p[0]), 1), round(sy(p[1]), 1), x_format(p[0]), v_format(p[1]),
                               (p[2] if len(p) > 2 else None) or ""]
                              for p in s["points"] if p is not None]})
    for m in markers or []:
        out.append(f'<circle class="marker {m.get("cls", "")}" cx="{sx(m["x"]):.1f}" cy="{sy(m["y"]):.1f}" '
                   f'r="{m.get("r", 4)}"><title>{escape(m.get("title", ""))}</title></circle>')
    out.append(f'<rect class="hover-area" x="{pad_l}" y="{pad_t}" width="{iw}" height="{ih}"/>')
    out.append("</svg>")
    legend = ""
    shown = [s for s in series if not s.get("aux")]
    if len(shown) > 1:
        legend = '<div class="legend">' + "".join(
            f'<span><i class="key {s.get("cls", "s0")}"></i>{escape(s["name"])}</span>'
            for s in shown) + "</div>"
    data = json.dumps(hover, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    # a copy of the y scale that stays in place while a wide chart is swiped sideways (narrow screens)
    axis = ('<div class="y-axis" aria-hidden="true">'
            + "".join(f'<span style="top:{t:.2f}%">{escape(label)}</span>' for t, label in y_ticks) + "</div>")
    return (f'<figure class="chart-wrap">{legend}<div class="chart-box"><div class="chart-scroll">{"".join(out)}</div>'
            f'{axis}</div>'
            f'<script type="application/json" class="chart-data" data-for="{chart_id}">{data}</script>'
            f'<div class="tooltip" hidden></div></figure>')


def season_bands(first_season: int, last_season: int) -> list[tuple]:
    return [(day_number(f"{s}-07-01"), day_number(f"{s + 1}-07-01"), f"{s % 100:02d}/{(s + 1) % 100:02d}")
            for s in range(first_season, last_season + 1)]


MONTHS = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]


def month_ticks(season: int) -> list[tuple]:
    """x ticks for one season: the first day of every month from August to May."""
    out = []
    for i in range(10):
        y, m = (season, 8 + i) if 8 + i <= 12 else (season + 1, 8 + i - 12)
        out.append((day_number(f"{y}-{m:02d}-01"), MONTHS[m - 1]))
    return out


def sparkline(values: list[float], width: int = 84, height: int = 22) -> str:
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = hi - lo or 1.0
    pts = " ".join(f"{i / (len(values) - 1) * (width - 2) + 1:.1f},{height - 2 - (v - lo) / span * (height - 4):.1f}"
                   for i, v in enumerate(values))
    trend = "up" if values[-1] >= values[0] else "down"
    return (f'<svg class="spark {trend}" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'aria-hidden="true"><polyline points="{pts}"/></svg>')
