// xG-Elo: fill in the Kicktipp tips with the free iPhone app Scriptable (scriptable.app).
// Opens Kicktipp in a window. You log in yourself; as soon as the page with the tips is open
// they are filled in once. You check and save them. Nothing runs without you.
// Version 2: the window opens at once and waits for nothing.
const BASE = "__BASE__";
const FILL = __FILL__;

const files = FileManager.local();
const store = files.joinPath(files.documentsDirectory(), "xgelo-runde.txt");
const pause = (ms) => new Promise((done) => Timer.schedule(ms, false, done));

// the promise's value, or `otherwise` when it fails or takes too long: a page full of ads may
// never finish loading, and nothing here may hang on that
const within = (ms, promise, otherwise) => Promise.race([promise.catch(() => otherwise), pause(ms).then(() => otherwise)]);

const note = (title, message) => `<meta name="viewport" content="width=device-width"><style>body{font:18px/1.5 -apple-system;padding:80px 24px;
  background:#fff;color:#111}@media(prefers-color-scheme:dark){body{background:#161616;color:#eee}}a{color:#1f8f65}</style><h2>${title}</h2><p>${message}</p>`;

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

async function getTips() {
  const request = new Request(BASE + "/api/kicktipp.json");
  request.timeoutInterval = 15;
  const tips = await request.loadJSON();
  return request.response.statusCode === 200 && Array.isArray(tips.tips) ? tips : null;
}

async function main() {
  const name = await round();
  const url = "https://www.kicktipp.de/" + (name ? name + "/tippabgabe" : "info/profil/login");
  const loading = getTips().catch(() => null);        // meanwhile the window opens
  const view = new WebView();
  await within(3000, view.loadHTML(note("Kicktipp wird geöffnet …", "")));
  let closed = false;
  const done = () => { closed = true; };
  view.present(true).then(done, done);
  await pause(600);
  view.loadURL(url).catch(() => {});                  // also "fails" on a mere redirect
  const started = Date.now(), filled = new Set();     // once per page: tips you change afterwards stay
  let arrived = false;
  while (!closed && Date.now() - started < 20 * 60e3) {
    const at = await within(3000, view.evaluateJavaScript(
      `location.hostname !== "www.kicktipp.de" ? "" : document.readyState !== "loading" &&
       document.querySelector('input[name$="heimTipp"]:not([type=hidden]):not([disabled])') ? location.pathname + location.search : "-"`), "");
    if (at) arrived = true;
    if (at && at !== "-" && !filled.has(at)) {
      filled.add(at);
      // without tips the fill script asks xG-Elo itself and says what is wrong
      const tips = await loading;
      await within(5000, view.evaluateJavaScript(`window.xgeloTips = ${JSON.stringify(tips)};\n${FILL}\n0`));
    }
    if (!arrived && !closed && Date.now() - started > 25e3) {
      arrived = true;
      await within(3000, view.loadHTML(note("Kicktipp lädt nicht", `Bitte schließen und noch einmal starten, oder <a href="${url}">hier antippen</a>.`)));
    }
    await pause(700);
  }
}

await main();
Script.complete();
