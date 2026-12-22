// xG-Elo: fill in the Kicktipp tips with the free iPhone app Scriptable (scriptable.app).
// Opens Kicktipp in a window. You log in yourself; as soon as the page with the tips is open
// they are filled in once. You check and save them. Nothing runs without you.
const BASE = "__BASE__";
const FILL = __FILL__;

const files = FileManager.local();
const store = files.joinPath(files.documentsDirectory(), "xgelo-runde.txt");
const pause = (ms) => new Promise((done) => Timer.schedule(ms, false, done));

async function tell(title, message) {
  const a = new Alert();
  a.title = title;
  a.message = message;
  a.addAction("OK");
  await a.presentAlert();
}

// the name in the address of the tipping round, asked for once
async function round() {
  if (files.fileExists(store)) return files.readString(store);
  const a = new Alert();
  a.title = "Deine Tipprunde";
  a.message = "Der Name aus der Adresse, z. B. „meine-runde“ aus www.kicktipp.de/meine-runde. Leer lassen, wenn du ihn nicht weißt.";
  a.addTextField("meine-runde", "");
  a.addAction("Weiter");
  await a.presentAlert();
  const name = a.textFieldValue(0).trim().replace(/^(https?:\/\/)?(www\.)?kicktipp\.de\//i, "").split(/[/?#]/)[0].toLowerCase();
  if (!/^[a-z0-9_-]+$/.test(name)) return "";
  files.writeString(store, name);
  return name;
}

async function main() {
  let tips;
  try {
    const request = new Request(BASE + "/api/kicktipp.json");
    request.timeoutInterval = 15;
    tips = await request.loadJSON();
    if (request.response.statusCode !== 200 || !Array.isArray(tips.tips)) throw new Error("answer");
  } catch (e) {
    return tell("xG-Elo nicht erreichbar", "Ist Tailscale auf diesem iPhone an?");
  }
  const name = await round();
  const view = new WebView();
  try {
    await view.loadURL("https://www.kicktipp.de/" + (name ? name + "/tippabgabe" : "info/profil/login"));
  } catch (e) {
    return tell("Kicktipp nicht erreichbar", String(e.message || e));
  }
  let closed = false;
  view.present(true).then(() => { closed = true; });
  const filled = new Set();          // once per page: tips you change afterwards stay
  while (!closed) {
    try {
      const at = await view.evaluateJavaScript(
        `location.hostname === "www.kicktipp.de" && document.readyState === "complete" &&
         document.querySelector('input[name$="heimTipp"]:not([type=hidden]):not([disabled])') ? location.pathname + location.search : ""`);
      if (at && !filled.has(at)) {
        filled.add(at);
        await view.evaluateJavaScript(`window.xgeloTips = ${JSON.stringify(tips)};\n${FILL}\n0`);
      }
    } catch (e) { /* the page is just changing */ }
    await pause(700);
  }
}

await main();
Script.complete();
