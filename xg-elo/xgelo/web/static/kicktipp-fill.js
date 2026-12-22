/* Fills the tips of xG-Elo into the open Kicktipp page (/<runde>/tippabgabe). Runs in the
   visitor's own, logged-in browser as a bookmark or userscript. It never logs in and never
   sends the form: the visitor checks the tips and saves them. __BASE__ = address of xG-Elo. */
(async () => {
  const base = "__BASE__";
  const say = (text, ok) => {
    let box = document.getElementById("xgelo-box");
    if (!box) {
      box = document.createElement("div");
      box.id = "xgelo-box";
      box.style.cssText = "position:fixed;left:8px;right:8px;top:8px;z-index:2147483647;padding:12px 14px;border-radius:10px;" +
        "font:16px/1.4 system-ui,sans-serif;color:#fff;box-shadow:0 4px 16px rgba(0,0,0,.4);white-space:pre-line";
      box.onclick = () => box.remove();
      document.body.appendChild(box);
    }
    box.style.background = ok ? "#14653a" : "#9a3412";
    box.textContent = text;
  };
  const norm = (s) => s.trim().toLowerCase().replace(/ß/g, "ss").normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
    .replace(/ue/g, "u").replace(/oe/g, "o").replace(/ae/g, "a").replace(/[^a-z0-9]/g, "");
  const field = (row, end) => row.querySelector(`input[name$="${end}"]:not([type=hidden]):not([disabled]):not([readonly])`);
  const rows = [...document.querySelectorAll("tr")].filter((r) => field(r, "heimTipp") && field(r, "gastTipp") &&
    !r.querySelector("tr"));
  if (!rows.length) {
    say("xG-Elo: Hier sind keine offenen Tippfelder. Bitte anmelden und die Tippabgabe deiner Runde öffnen.", false);
    return;
  }
  let data = window.xgeloTips;             // brought along by scriptable-fill.js
  if (!data) try {
    const answer = await fetch(base + "/api/kicktipp.json", { cache: "no-store", credentials: "omit" });
    if (!answer.ok) throw new Error("HTTP " + answer.status);
    data = await answer.json();
  } catch (e) {
    say("xG-Elo ist nicht erreichbar. Ist Tailscale auf diesem Gerät an?\n(" + e.message + ")", false);
    return;
  }
  const tips = new Map(data.tips.map((t) => [t.home + "|" + t.away, t]));
  let changed = 0, same = 0, market = 0;
  const missing = [];
  for (const row of rows) {
    const clubs = [];
    for (const el of row.querySelectorAll("*")) {
      const key = el.matches("script,style,option") ? undefined : data.clubs[norm(el.textContent)];
      if (key && !clubs.includes(key)) clubs.push(key);
    }
    const t = clubs.length === 2 ? tips.get(clubs.join("|")) : undefined;
    if (!t) {
      missing.push(row.textContent.replace(/\s+/g, " ").trim().slice(0, 60));
      continue;
    }
    let touched = false;
    ["heimTipp", "gastTipp"].forEach((end, i) => {
      const input = field(row, end), value = String(t.tip[i]);
      if (input.value.trim() === value) return;
      input.value = value;
      for (const type of ["input", "change"]) input.dispatchEvent(new Event(type, { bubbles: true }));
      touched = true;
    });
    row.style.outline = touched ? "2px solid #14653a" : "";
    if (touched) changed++; else same++;
    if (t.source === "market") market++;
  }
  say(`xG-Elo: ${changed} Tipps eingetragen, ${same} waren schon richtig (${market} mit frischen Quoten).` +
    (missing.length ? `\nNicht zugeordnet, bitte selbst tippen: ${missing.join(" · ")}` : "") +
    (changed ? "\nNoch nicht gespeichert: prüfen und auf der Seite speichern." : ""), !missing.length);
})();
