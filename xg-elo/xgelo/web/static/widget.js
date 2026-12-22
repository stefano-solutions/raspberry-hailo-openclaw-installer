// xG-Elo Kicktipp: iPhone widget for the free app Scriptable (scriptable.app).
// Home screen small, medium, large; lock screen rectangular, round, inline.
// Reads /api/widget.json; without a connection it shows the last data it got.
const BASE = "__BASE__";

const INK = Color.dynamic(new Color("#111111"), new Color("#f2f2f2"));
const MUTED = Color.dynamic(new Color("#6b6b6b"), new Color("#a0a0a0"));
const PAPER = Color.dynamic(new Color("#ffffff"), new Color("#161616"));
const GREEN = Color.dynamic(new Color("#1f6f50"), new Color("#5cc79a"));
const AMBER = Color.dynamic(new Color("#9a5b00"), new Color("#f0b44c"));

const files = FileManager.local();
const store = files.joinPath(files.documentsDirectory(), "xgelo-widget.json");

async function load() {
  try {
    const request = new Request(BASE + "/api/widget.json");
    request.timeoutInterval = 10;
    const data = await request.loadJSON();
    if (request.response.statusCode !== 200 || !Array.isArray(data.games)) throw new Error("answer");
    data.read = Date.now();
    files.writeString(store, JSON.stringify(data));
    return data;
  } catch (e) {
    try {
      return { ...JSON.parse(files.readString(store)), offline: true };
    } catch (_) {
      return null;
    }
  }
}

function when(date, pattern) {
  const f = new DateFormatter();
  f.locale = "de_DE";
  f.dateFormat = pattern;
  return f.string(date);
}

function text(parent, value, font, color) {
  const t = parent.addText(value);
  t.font = font;
  if (color) t.textColor = color;
  t.lineLimit = 1;
  t.minimumScaleFactor = 0.7;
  return t;
}

const kickoff = (g) => new Date(g.kickoff);
const upcoming = (data) => data.games.filter((g) => kickoff(g) > new Date());

function header(w, data, small) {
  const row = w.addStack();
  row.centerAlignContent();
  text(row, small ? "Kicktipp" : `Kicktipp · ${data.matchday}. Spieltag`, Font.boldSystemFont(13), GREEN);
  row.addSpacer();
  const r = data.record;
  if (r) text(row, small ? `${r.points} P` : `${r.points} Punkte in ${r.games} Spielen`, Font.mediumSystemFont(11), MUTED);
}

function footer(w, data, small) {
  const row = w.addStack();
  row.centerAlignContent();
  const next = upcoming(data)[0];
  if (data.warning) text(row, data.warning, Font.mediumSystemFont(10), AMBER);
  else if (data.offline) text(row, `Offline, Stand ${when(new Date(data.read), "dd.MM. HH:mm")}`, Font.mediumSystemFont(10), AMBER);
  else if (next && !small) {
    const fresh = upcoming(data).filter((g) => g.fresh).length;
    text(row, `Nächster Anpfiff ${when(kickoff(next), "EE dd.MM. HH:mm")}`, Font.systemFont(10), MUTED);
    row.addSpacer();
    text(row, fresh ? `● ${fresh}× frische Quoten` : "Quoten 1 Std. vorher", Font.systemFont(10), fresh ? GREEN : MUTED);
  } else if (next) text(row, when(kickoff(next), "EE dd.MM. HH:mm"), Font.systemFont(10), MUTED);
}

function line(parent, g, long, size) {
  const row = parent.addStack();
  row.centerAlignContent();
  const over = kickoff(g) <= new Date();
  if (long) {
    const t = row.addStack();
    t.size = new Size(66, 0);
    text(t, when(kickoff(g), "EE HH:mm"), Font.systemFont(size - 2), MUTED);
    t.addSpacer();
  }
  text(row, long ? `${g.home} – ${g.away}` : `${g.home_short}–${g.away_short}`, Font.systemFont(size), over ? MUTED : INK);
  row.addSpacer(4);
  if (g.fresh) text(row, "●", Font.systemFont(size - 5), GREEN);
  row.addSpacer();
  text(row, g.tip, Font.boldMonospacedSystemFont(size), over ? MUTED : INK);
}

function build(data, family) {
  const w = new ListWidget();
  w.url = BASE + "/kicktipp";
  const lock = family.startsWith("accessory");
  if (!lock) {
    w.backgroundColor = PAPER;
    w.setPadding(12, 14, 12, 14);
  }
  if (!data || !data.games.length) {
    text(w, data ? "Keine offenen Spiele" : "xG-Elo nicht erreichbar", Font.boldSystemFont(13), lock ? null : INK);
    if (!lock && !data) {
      const t = w.addText("Ist Tailscale an?");
      t.font = Font.systemFont(11);
      t.textColor = MUTED;
    }
    return w;
  }
  const open = upcoming(data);
  const next = open[0];
  // half an hour is about as often as iOS allows; sooner once the fresh odds are due
  let refresh = Date.now() + 30 * 60e3;
  for (const g of open) {
    const odds = kickoff(g).getTime() - 52 * 60e3;
    if (odds > Date.now()) refresh = Math.min(refresh, odds);
  }
  w.refreshAfterDate = new Date(refresh);

  if (lock) {
    const g = next || data.games[data.games.length - 1];
    if (family === "accessoryInline") w.addText(`${g.home_short}–${g.away_short} ${g.tip} · ${when(kickoff(g), "EE HH:mm")}`);
    else if (family === "accessoryCircular") {
      w.addAccessoryWidgetBackground = true;
      for (const [value, font] of [[g.home_short, Font.mediumSystemFont(10)], [g.tip, Font.boldSystemFont(16)], [g.away_short, Font.mediumSystemFont(10)]])
        text(w, value, font).centerAlignText();
    } else for (const x of (open.length ? open : data.games).slice(0, 3)) {
      const row = w.addStack();
      text(row, `${x.home_short}–${x.away_short}`, Font.mediumSystemFont(13));
      row.addSpacer();
      text(row, x.tip, Font.boldMonospacedSystemFont(13));
    }
    return w;
  }

  const small = family === "small";
  header(w, data, small);
  w.addSpacer(small ? 6 : 5);
  if (family === "large") {
    const shown = data.games.slice(0, 10);
    for (const g of shown) {
      line(w, g, true, 15);
      w.addSpacer(shown.length > 9 ? 7 : 10);
    }
  } else if (small) {
    for (const g of (open.length ? open : data.games).slice(0, 5)) {
      line(w, g, false, 13);
      w.addSpacer(3);
    }
  } else {
    const shown = data.games.slice(0, 10), half = Math.ceil(shown.length / 2);
    const columns = w.addStack();
    [shown.slice(0, half), shown.slice(half)].forEach((games, i) => {
      if (i) columns.addSpacer(22);
      const column = columns.addStack();
      column.layoutVertically();
      for (const g of games) {
        line(column, g, false, 13);
        column.addSpacer(2);
      }
    });
  }
  w.addSpacer();
  footer(w, data, small);
  return w;
}

const data = await load();
const widget = build(data, config.runsInWidget ? config.widgetFamily : "large");
if (config.runsInWidget) Script.setWidget(widget);
else await widget.presentLarge();
Script.complete();
