# xG-Elo Bundesliga

Ein Elo-Ranking im Stil von [ClubElo](http://clubelo.com) – nur für die Bundesliga
und mit einer Änderung: Jedes Spiel geht nicht mit seinem echten Ergebnis in die Wertung
ein, sondern mit dem **xG-Ergebnis**. Die Expected Goals beider Teams am Spielende werden
dafür jeweils auf die nächste ganze Zahl gerundet (ab ,5 aufwärts). Aus 2,37 : 0,81 wird
also 2 : 1.

Das Projekt läuft auf einem Raspberry Pi oder jedem anderen Linux, etwa Ubuntu
(Python 3.10+, nur Standardbibliothek, kein venv, keine Pakete). Es besteht aus einer
SQLite-Datenbank, einem Update-Dienst und einer Webseite auf Port 8780.

> Privates Projekt. Methodik nach der Systembeschreibung von clubelo.com/System,
> **nicht** mit ClubElo verbunden.

## Schnellstart auf dem Pi (oder unter Debian/Ubuntu)

```bash
git clone <dieses Repository> && cd <Repository>/xg-elo
python3 -m xgelo probe         # optional: testet Understat und die Vereinsnamen, speichert nichts
./deploy/install.sh            # fragt nach sudo, holt alle Daten, startet die Dienste
```

Danach ist die Seite unter `http://<pi-adresse>:8780/` erreichbar.

`install.sh` richtet drei systemd-Units ein:

| Unit | Aufgabe |
|---|---|
| `xgelo.service` | Webseite (`python3 -m xgelo serve`) |
| `xgelo-update.service` | Sicherung der Datenbank, dann xG holen (Understat, sonst Webarchiv; Spielplan von OpenLigaDB) und Quoten; neu berechnet wird nur, wenn sich Spieldaten, Einstellungen oder das Programm geändert haben (`python3 -m xgelo compute` rechnet immer) |
| `xgelo-update.timer` | startet das Update täglich um 07:20 und 23:40 |

Weitere Optionen: `--no-import` (ohne ersten Import), `--check` (vorher Tests laufen
lassen), `--print` (Units nur anzeigen) und `--uninstall` (Daten bleiben erhalten).
Die Datenbank liegt in `~/.local/share/xgelo/xgelo.sqlite`, die täglichen Sicherungen in
`~/.local/share/xgelo/backups/` (siehe [Datensicherung](#datensicherung)).

**Neue Version einspielen:** im Verzeichnis `xg-elo` `git pull` und danach noch einmal
`./deploy/install.sh`. Das schreibt die Units neu, holt die aktuellen Daten, rechnet alles
neu und startet die Webseite neu. Datenbank, Sicherungen und `xgelo.env` bleiben erhalten.

Hängt die Aktualisierung (keine Quelle erreichbar oder Format geändert), zeigt jede
Seite einen Hinweis „Daten nicht aktuell“. Das passiert, sobald Spiele seit über 36 Stunden
ohne xG-Werte sind und der letzte erfolgreiche Abruf älter als 36 Stunden ist. Verlegte
Spiele allein lösen ihn nicht aus. Die Ursache steht im Journal:
`journalctl -u xgelo-update -n 30`.
Kommt nur der Spielplan an (OpenLigaDB, ohne xG), heißt der Hinweis „xG fehlen“. Er nennt,
wie viele gespielte Spiele noch auf ihre xG-Werte warten. Diese Spiele zählen erst, wenn
die Werte da sind (siehe [Kostenlose Datenwege](#kostenlose-datenwege)).

Ohne systemd (etwa in einem Container oder unter WSL) bricht `install.sh` mit einem
Hinweis ab. Dann startet ein einziger Befehl Webseite und Aktualisierung zusammen:

```bash
python3 -m xgelo run           # Webseite auf :8780, Aktualisierung um 07:20 und 23:40
```

`run` holt die Daten sofort, solange die Datenbank leer ist oder Saisons fehlen, und
versucht es dann stündlich wieder, bis alles da ist. Vor jeder Aktualisierung legt es
wie der Dienst eine Sicherung an. Es läuft im Vordergrund; für den Hintergrund z. B.
`nohup python3 -m xgelo run > ~/xgelo.log 2>&1 &`.

Einzeln geht es auch:

```bash
python3 -m xgelo update        # erster Lauf: alle Saisons ab 2014/15 (einige Minuten)
python3 -m xgelo serve         # http://0.0.0.0:8780/
```

### Claude Remote Control als Autostart (optional)

Wer am Projekt mit Claude Code aus der App oder von claude.ai/code arbeitet, kann
`claude remote-control` nach jedem Systemstart in einer tmux-Sitzung starten lassen:
`deploy/remote-control.sh` startet die Sitzung `xgelo` auf einem eigenen tmux-Server
und startet `claude remote-control` nach jedem Ende neu; `deploy/xgelo-remote.service`
ist der passende systemd-User-Dienst (Einrichtung steht in der Datei). Ein Ordner kann
nur von einem `remote-control` zugleich bedient werden: Läuft schon eines von Hand,
versucht es die Schleife alle 30 Sekunden wieder. Ansehen: `tmux -L xgelo attach -t xgelo`,
Protokoll: `data/remote-control.log`.

Damit ein bestimmter Chat einen Neustart oder Stromausfall übersteht:
`deploy/remote-control.sh --merken session_… <uuid>`. Er kommt dann unter derselben
Adresse zurück; war der Rechner länger als etwa 4 Stunden aus, wird der Verlauf von der
Platte fortgesetzt und erscheint in der App als neuer Eintrag. Solange ein Chat gemerkt
ist, lassen sich in der App keine weiteren Chats für diesen Ordner öffnen; `--neu`
hebt das ab dem nächsten Start auf.

## Seiten

| Pfad | Inhalt |
|---|---|
| `/` | Rangliste mit Elo, letzter Änderung, Tilt und Verlauf. Mit `?datum=JJJJ-MM-TT` an jedem Tag seit 2014. Rechts die nächsten Spiele. |
| `/spiele` | Alle Spiele einer Saison nach Spieltagen. Je Spiel: xG, xG-Ergebnis mit dem echten Ergebnis darunter, Elo vorher, 1-X-2 und das **5×5-Raster der xG-Ergebnisse** (0, 1, 2, 3, X für beide Teams, X = 4+). Filter nach Saison und Verein; die laufende Saison öffnet beim aktuellen Spieltag. |
| `/spiel/<id>` | Einzelnes Spiel: xG- und echtes Ergebnis, Quelle der xG, großes Wahrscheinlichkeitsraster, die komplette Rechnung (E, ΔElo, Normierung, HFA, Tilt) und der Elo-Verlauf beider Teams in dieser Saison. |
| `/verein/<verein>` | Elo-Graph des Vereins mit Auf- und Abstiegen, Saisonbilanz und Spielliste. |
| `/vorschau` | Offene Partien mit 1-X-2 und allen 25 xG-Ergebnis-Wahrscheinlichkeiten. |
| `/duell` | **Jeder gegen jeden:** für jede Paarung der aktuellen 18 Bundesligisten das 5×5-Raster und 1-X-2 mit den Ratings von heute (`?heim=…&gast=…`), die bisherigen Duelle der beiden seit 2016/17 mit Bilanz nach xG-Ergebnis und die Matrix aller 306 Paarungen mit der Heimsieg-Wahrscheinlichkeit. |
| `/tabelle` | Die Tabelle, wenn jedes Spiel mit seinem gerundeten xG-Ergebnis geendet hätte, daneben die echten Punkte derselben Spiele und **Glück / Pech** (echte minus xG-Punkte). |
| `/kicktipp` | **Was tippen?** Für die nächsten drei Spieltage der Siegtipp mit den meisten erwarteten Kicktipp-Punkten nach den eigenen **xG-Ergebnis-Wahrscheinlichkeiten** (dieselben wie im 5×5-Raster, vollständig bis 6:6, mit Tilt). Remis werden nicht getippt: Gerundete xG enden viel öfter unentschieden als echte Spiele. Die Zahlen daneben (erwartete Punkte, Tendenz, Remis, andere Tipps) kommen aus einem zweiten Histogramm mit den **echten Ergebnissen** derselben Spiele. Meist ist der Tipp 2:1 bzw. 1:2, bei klaren Favoriten 3:1. Rückrechnung ohne Blick in die Zukunft (ab 2016/17, gewertet mit den echten Toren), Punkte je Spiel: Siegtipp 1,342 (vorhergesagt 1,326), Favorit 2:1 1,336, nach echten Toren getippt 1,329, mit Remis-Tipps 1,269, das wahrscheinlichste xG-Ergebnis 1,143. CSV: `/api/kicktipp.csv`. Dazu je Spiel der **Markt-Tipp** aus den Wettquoten (letzter Stand vor dem Anpfiff) und die **Modelle im Vergleich**: xG-Elo, die ClubElo-Methode mit echten Toren, Buchmacher 1–3 Tage vorher und zum Anpfiff, eine Mischung – mit RPS, Trefferquote und Kicktipp-Punkten je Strategie und Saison. Die Schlussquoten sagen den Ausgang am besten voraus; bei Kicktipp liegen alle Modelle dicht beieinander. **Bilanz:** Jeder Tipp wird bis zum Anpfiff festgehalten (Tabelle `tip_log`), danach nicht mehr geändert und mit dem echten Ergebnis gewertet. Weitere Strategien über fünf Saisons: `research/ERGEBNISSE.md`. |
| `/kicktipp/eintragen` | **Tipps bei Kicktipp eintragen:** Skript für die iPhone-App Scriptable, Lesezeichen (oder Userscript `/kicktipp.user.js`), das die geöffnete Tippabgabe im eigenen, angemeldeten Browser ausfüllt; speichern bleibt Handarbeit. Es liest `/api/kicktipp.json`: der Markt-Tipp, sobald dessen Quoten höchstens 3 Stunden vor dem Anpfiff gelesen wurden, sonst der Tipp von xG-Elo. Eine Anmeldung durch das Programm gibt es nicht, Kicktipp sichert sie gegen automatisierte Zugriffe. |
| `/kicktipp/widget` | iPhone-Widget für die App Scriptable (Home- und Sperrbildschirm): Skript zum Kopieren und Anleitung. Daten: `/api/widget.json`. |
| `/kicktipp.ics` | Kalender zum Abonnieren: Erinnerung 50 Minuten vor jedem festen Anpfiff. |
| `/fakten` | **Rekorde und Fakten** der gewerteten Saisons, alle zusammen oder je Saison: Höchst- und Tiefststände der Vereine mit Datum und dem Spiel, nach dem sie erreicht waren, und der Verlauf der vier besten (wie ClubElos „Peak moments“), Elo gewonnen und verloren, größte Überraschungen (xG-Siege mit der kleinsten Siegchance), größte Elo-Sprünge, deutlichste xG-Ergebnisse, die meisten xG eines Teams, Glück und Pech (echtes Ergebnis gegen die xG-Tendenz), Serien ohne xG-Niederlage und xG-Siegesserien, über alle Saisons dazu xG-Meister gegen echten Meister und die meisten xG-Punkte einer Saison. |
| `/aufstieg` | Welcher Aufsteiger welche Elo übernommen hat. |
| `/system` | Betrieb (fehlende Daten mit Ursache und Befehl), Methodik, aktuelle Parameter, xG-Quellen, Ergebnis-Histogramm, HFA-Verlauf und Prognosegüte ohne Blick in die Zukunft (Trefferquote, RPS und Kalibrierung gegenüber einer Prognose ohne Elo, je Saison; das Histogramm wird dafür zu Beginn jeder Saison nur aus den Spielen davor geschätzt). |
| `/api` | CSV-Schnittstellen im Stil der ClubElo-API (siehe unten). |

Understat liefert keine Spieltagsnummern. Die offiziellen kommen von OpenLigaDB (ein Abruf je Saison, danach gespeichert); Nachholspiele stehen damit bei ihrem eigentlichen Spieltag. Fehlen sie noch, wird aus der Reihenfolge der Spiele geschätzt.

Die Diagramme werden auf dem Server als SVG erzeugt. Ein kleines Skript zeigt beim
Überfahren (oder mit Tab und Pfeiltasten) die Werte aller Linien an diesem Tag.

### API

| Pfad | Inhalt |
|---|---|
| `/api/rangliste.csv?datum=…`, `/api/2024-05-01` | `Rank,Club,Country,Level,Elo,From,To` |
| `/api/verein/fc-koeln.csv`, `/api/Koeln` | Elo-Historie als Intervalle `From`–`To` |
| `/api/duelle.csv` | Jeder gegen jeden: alle Paarungen mit 1-X-2 und `R:0-0` … `R:X-X` |
| `/api/spiele.csv?saison=2024` | Spiele mit xG, xG-Ergebnis, Elo, HFA, 1X2, `R:0-0` … `R:X-X`, ΔElo |
| `/api/vorschau.csv`, `/api/Fixtures` | Offene Partien mit 1X2 und `R:0-0` … `R:X-X` |
| `/api/status.json` | Zeitpunkt von Berechnung und letztem Abruf, HFA, Hinweise, `stale`/`overdue_matches` (Aktualität), `missing_seasons` (noch nicht geladene Saisons), `played_without_xg` (gespielt, aber noch ohne xG) |

## Methodik

### Übernommen von ClubElo

* Erwartung `E = 1 / (10^(−dr/400) + 1)` mit `dr = Elo Heim − Elo Gast + HFA`.
  Ein Remis zählt als halber Sieg.
* `ΔElo_1X2 = (R − E) · k`, `k = 20`.
* Tordifferenz: `ΔElo = ΔElo_1X2 / Σ_m(√m · p_m / p_1X2) · √Tordifferenz`. Damit wird im
  Mittel genau `ΔElo_1X2` getauscht. `p_m` kommt aus dem Ergebnis-Histogramm.
* Heimvorteil: wird zu `dr` addiert und **einmal pro Tag** angepasst:
  `HFA += Σ ΔElo_Heimteams · 0,075`.
* Tilt (Offensivität, Start 1):
  `Tilt_neu = 0,98 · Tilt_alt + 0,02 · Torsumme / Tilt_Gegner / erwartete_Torsumme`.
* Ergebniswahrscheinlichkeiten aus einem **Ergebnis-Histogramm über die Elo-Differenz**.
  Die erwartete Torsumme ist der langjährige Schnitt bei gleicher Elo-Differenz.
* Vorschau-Spiele werden mit den aktuellen Ratings berechnet.

### Eigene Entscheidungen

Hier macht ClubElo keine Angaben, oder der xG-Ansatz verlangt etwas anderes:

* **Ergebnis = gerundetes xG** (`floor(x + 0,5)`). Echte Tore werden nur gespeichert, um
  die reale Abschlusstabelle zu kennen. Die braucht man für die Reihenfolge beim Abstieg.
* **Geschlossene Liga, Startwerte, Einschwingphase.** Understat hat Bundesliga-xG ab 2014/15.
  Die Startwerte kommen aus der echten Abschlusstabelle 2013/14 (`data/start_tables.json`):
  150 Elo je Tor Tordifferenz pro Spiel, um 1700 zentriert (Bayern startet bei 2011, Absteiger
  um 1550); die Aufsteiger Köln und Paderborn übernehmen wie jede Saison den Wert eines
  Absteigers. Die 150 sind die Steigung der Saison-End-Elo über der echten Tordifferenz je
  Spiel in dieser Datenbank (2019/20 bis 2024/25, r = 0,93). HFA startet bei 50.
  Untersucht (Prognosen mit den Ratings vor jedem Spiel, RPS kleiner = besser): Mit allen
  Vereinen bei 1700 liegt 2014/15 bei 0,191, mit den Startwerten bei 0,180 – so gut wie die
  späteren Saisons (Mittel 0,186). Ab 2016/17 ändern die Startwerte keine Prognose mehr.
  Die Einschwingphase ist deshalb nur noch 2014/15 und 2015/16; angezeigt und gewertet wird
  ab 2016/17 (vorher, mit allen bei 1700: ab 2019/20). Die Einschwingphase ist einblendbar.
  Zurück zum alten Verfahren: `XGELO_START_TABLE=0` und `XGELO_DISPLAY_FROM=2019`.
* **Histogramm-Glättung.** Ein Jahrhundert an Spielen wie bei ClubElo gibt es hier nicht,
  nur ein paar tausend. Jede Wahrscheinlichkeit wird deshalb mit einer lokal-linearen
  Kernregression über dr geschätzt. Der Gauß-Kern hat 50 Elo Breite und wächst, bis
  ≥ 300 Spiele Gewicht haben. Jedes Spiel zählt zusätzlich gespiegelt, und gezählt wird
  bis 6 Tore je Team. Jenseits des Datenbereichs, also wo weniger als 50 Spiele im
  Fenster liegen, gilt die Verteilung am Rand. Ratings und Histogramm hängen
  voneinander ab: Die Berechnung wird wiederholt, bis sich keine Elo um mehr als
  0,25 Punkte ändert.
* **Tilt ohne Einfluss auf die Stärke.** Tilt verschiebt nur die erwartete Torsumme. Das
  geschieht durch Umgewichten innerhalb jeder Tordifferenz, deshalb bleiben Sieg, Remis
  und Niederlage unverändert.
* **Anzeige im 5×5-Raster** 0, 1, 2, 3, X für beide Teams (X = 4 oder mehr). Prozent und
  Elo werden ganzzahlig angezeigt, gerechnet wird ungerundet.
* **Auf- und Abstieg.** Ein Aufsteiger hat keine eigenen xG-Daten. Er übernimmt deshalb
  die Elo eines Absteigers, und zwar nach Platz: Der Erste der 2. Liga bekommt die Elo
  des bestplatzierten Absteigers, der Zweite die des nächsten usw. (Relegationssieger
  inklusive). Sein Tilt startet bei 1. Mit
  `XGELO_INHERIT_ORDER=best_to_worst` bekommt stattdessen der Zweitliga-Meister die
  Elo des Letzten.
* **Saisonwechsel** am 1. Juli.

### Auf- und Abstieg pflegen

Bis 2025/26 → 2026/27 sind die Plätze in `data/promotions.json` hinterlegt.
Relegationen sind dort berücksichtigt. Für spätere Saisonwechsel arbeitet das System
automatisch: Die Absteiger werden nach der echten Abschlusstabelle sortiert (aus den
Understat-Toren), die Aufsteiger nach der 2.-Liga-Tabelle von OpenLigaDB. Ist OpenLigaDB
nicht erreichbar, wird der Wechsel als „unbestätigt“ markiert. Er lässt sich dann von
Hand festlegen in `~/.local/share/xgelo/promotions.local.json`:

```json
{
  "2026": {
    "relegated": [["vfl-wolfsburg", 16], ["fc-heidenheim", 17], ["st-pauli", 18]],
    "promoted":  [["schalke-04", 1], ["sv-elversberg", 2], ["sc-paderborn", 3]],
    "note": "SC Paderborn 07 (3. der 2. Liga) gewann die Relegation gegen den VfL Wolfsburg (16.)."
  }
}
```

So sieht der hinterlegte Wechsel in die Saison 2026/27 aus. Schalke übernimmt die Elo
von Wolfsburg, Elversberg die von Heidenheim und Paderborn die von St. Pauli. Der
Schlüssel ist die Saison, in die aufgestiegen wird; für 2027/28 also `"2027"`. Die
Vereinsschlüssel zeigt `python3 -m xgelo teams`. Danach `python3 -m xgelo compute`
ausführen.

## Daten

* **Understat** (understat.com) ist die Hauptquelle: xG am Spielende für alle
  Bundesliga-Spiele ab 2014/15, offene Partien inklusive. Abruf über
  `getLeagueData/Bundesliga/<Saison>`. Das ältere Seitenformat (`datesData`) wird als
  Rückfallebene ebenfalls gelesen. Pro Lauf werden die aktuelle Saison und im
  Juli/August zusätzlich die vorige geholt, außerdem jede Saison seit 2014/15, von der
  noch kein Spiel in der Datenbank steht. Bricht der erste Import ab, holt der nächste
  Lauf den Rest von selbst nach. Bis dahin zeigt jede Seite den Hinweis „Daten
  unvollständig“ mit den fehlenden Saisons.
  Zwischen zwei Saisons wartet der Abruf 1,5 Sekunden. Bittet Understat um eine Pause
  (HTTP 429 oder 503), wartet er die verlangte Zeit, wenn sie höchstens zwei Minuten
  beträgt, und versucht es erneut. Bleibt Understat dabei, verschiebt er die übrigen
  Saisons auf den nächsten Lauf.
  **Stand Dezember 2026:** understat.com ist seit dem 2. November 2026 nicht erreichbar,
  und es gibt keine Aussage, ob die Seite zurückkommt. Bis dahin greifen die kostenlosen
  Wege unten.
* **OpenLigaDB** (api.openligadb.de, frei und offen) liefert die 2.-Liga-Abschlusstabelle
  für Saisonwechsel, die nicht kuratiert sind, und den Spielplan der laufenden Saison mit
  den echten Ergebnissen, aber ohne xG.

### Kostenlose Datenwege

Für die laufende Saison holt `update` die xG automatisch von xgscore.io (siehe unten).
FBref zeigt seit Januar 2026 keine xG mehr. Für alte Saisons gibt es freie Archive.

| Weg | Saisons | Wie |
|---|---|---|
| Webarchiv | was die Wayback Machine von Understat gespeichert hat | automatisch bei jedem `update`, wenn Understat nicht antwortet |
| xGTables-Archiv | 2017/18–2025/26 | CSV herunterladen, `import-csv` |
| Understat-Vereinsstatistik (`understat_per_game.csv`) | 2014/15–2019/20 | CSV herunterladen, `import-csv` |
| OpenLigaDB | laufende Saison: Spielplan und echte Tore, keine xG | automatisch bei jedem `update` |
| xgscore.io | laufende Saison: xG jedes gespielten Spiels | automatisch bei jedem `update` |
| xgtables.io (Understat-Archiv) | abgeschlossene Saisons bis 2025/26: die von Understat veröffentlichten xG jedes Spiels; füllt Lücken und stellt xgscore.io-Werte auf Understat um | automatisch bei jedem `update` |
| football-data.co.uk | Wettquoten (1-X-2, über/unter 2,5): je Saison vorab und zum Anpfiff, dazu die kommende Runde | automatisch bei jedem `update`, jeder Stand mit Zeitpunkt gespeichert |
| The Odds API | Wettquoten der kommenden Spiele, mehrere Tage im Voraus | mit `XGELO_ODDS_API_KEY` bei jedem `update` |
| kopierter Text | Spiele, die eine Seite mit xG auflistet (z. B. xgscore.io) | markieren, kopieren, `xg --text` |
| von Hand | jedes gespielte Spiel | `python3 -m xgelo xg` |

* **Webarchiv.** Liefert Understat eine Saison nicht, sucht `update` über die CDX-Schnittstelle
  von web.archive.org nach gespeicherten Kopien der Understat-Daten und der Ligaseite. Je
  Adresse nimmt es die jüngste brauchbare unter den drei neuesten Kopien, von beiden dann
  die mit mehr gespielten Spielen. Zwischen zwei Abrufen wartet es eine Sekunde. Bittet
  das Archiv um eine Pause oder ist es zwei Saisons in Folge nicht erreichbar, hört der
  Lauf auf und versucht die übrigen Saisons beim nächsten Mal. Diese Spiele tragen die
  Quelle `understat-archiv` und dieselben Kennungen wie der direkte Abruf; kommt
  Understat zurück, setzt es auf denselben Zeilen auf. Für die laufende Saison reicht
  eine Kopie höchstens bis zum Ausfall Anfang November 2026. Abschalten mit
  `XGELO_WAYBACK=0`.
* **xGTables-Archiv** ([xgtables.io/understat-data](https://www.xgtables.io/understat-data/)):
  eine kostenlose Kopie der Understat-Daten als CSV je Saison, ohne Konto. Die Fixtures-Datei
  jeder Saison herunterladen und alle auf einmal importieren:
  `python3 -m xgelo import-csv ~/Downloads/*.csv` (Links auf die CSV-Dateien gehen auch). Die Spalte `understat_id` ergibt dieselben Kennungen wie der direkte
  Abruf. Ein Link auf die Downloadseite statt auf die Datei wird mit einem Hinweis
  abgelehnt. Die laufende Saison rechnet xGTables mit einem anderen xG-Modell
  (Sportmonks) und bietet sie nicht zum Download an.
* **Understat-Vereinsstatistik** 2014/15–2019/20 (eine Zeile je Verein und Spiel, sechs
  Ligen in einer Datei), etwa auf [OpenML](https://api.openml.org/index.php/d/43655) oder
  auf Kaggle als „extended-football-stats-for-european-leagues-xg“. Der Import behält
  nur die Bundesliga und setzt je Spiel die beiden Zeilen zusammen (siehe unten). Er
  schließt die Lücke 2014/15–2016/17, die das xGTables-Archiv nicht hat. Gegen die
  Originaldatei konnte das hier nicht getestet werden, nur gegen Testdaten mit
  denselben Spalten. Weichen die Spaltennamen ab, hilft `--map`.
* **OpenLigaDB-Spielplan.** Kommt für die laufende Saison keine xG-Quelle durch, lädt
  `update` den Spielplan mit den echten Ergebnissen. Gespielte Spiele erscheinen dann
  als „gespielt 2:1, xG fehlen noch“ und zählen erst, wenn ihre xG da sind. Die
  Vorschau zeigt nur Spiele, die noch nicht gespielt sind. Abschalten mit
  `XGELO_OPENLIGADB=0`.
* **xgscore.io.** Die Seite hat für jede Bundesliga-Paarung eine eigene Seite
  (`xgscore.io/bundesliga/<heim>-<gast>/xg-statistics`) mit Ergebnis, Datum und den xG
  beider Teams. Bei jedem `update` schlägt xG-Elo dort jedes gespielte Spiel der
  laufenden Saison nach, das noch keine xG hat. Gespeichert wird nur, wenn Datum und
  Ergebnis der Seite zum Spiel aus OpenLigaDB passen, denn die Seite einer Paarung
  zeigt immer das letzte Duell der beiden. Zurückhaltend: Ohne offene Spiele wird gar
  nichts abgerufen; die robots.txt der Seite wird gelesen und befolgt; zwischen zwei
  Abrufen liegen drei Sekunden, höchstens 40 Seiten je Lauf. Welche Seite zu welcher
  Paarung gehört, lernt xG-Elo aus den Links der Ligaseite und merkt es sich; danach
  geht jeder Lauf direkt zur richtigen Seite. Die Ligaseite verlinkt nur den aktuellen
  Spieltag. Für frühere Spieltage lernt xG-Elo aus den bekannten Seiten, wie xgscore.io
  jeden Verein in der Adresse schreibt (`bayern-munich`, `borussia-d`, `cologne`), und
  setzt die Adresse daraus zusammen; auch Seiten noch nicht gespielter Partien zählen
  dafür. Fehlen viele Spiele, dauert das Nachholen wegen der 40 Seiten je Lauf ein paar
  Läufe.
  Auch Spiele der **Vorsaison** ohne xG holt `update` dort nach, etwa die nach der
  letzten Kopie im Webarchiv. Ältere Duelle haben eine Seite mit dem Datum in der
  Adresse (`/bundesliga/borussia-d-mainz-13-02-26/xg-statistics`). Weil eine alte
  Archivkopie nur vorläufige Termine kennt, holt `update` dafür einmal den Spielplan der
  Vorsaison mit echten Terminen und Ergebnissen von OpenLigaDB. Quelle `xgscore.io`. Die
  Nutzungsbedingungen von xgscore.io ließen sich von hier aus nicht prüfen (die Seite
  war in der Entwicklungsumgebung gesperrt); sie gelten trotzdem. Den Aufbau der
  Seiten kennt der Code nur aus den Titeln und Texten, die Suchmaschinen zeigen: Ändert
  sich die Seite, meldet `update` „0 Spiele mit xG eingetragen“. Abschalten mit
  `XGELO_XGSCORE=0`. Die xG kommen aus dem Modell von xgscore.io, nicht aus dem von
  Understat.
* **Von Hand.** `python3 -m xgelo xg` fragt jedes gespielte Spiel ohne xG ab (Eingabe
  `1,8 0,6`, leer überspringt, `q` beendet). Einzeln geht es auch:
  `python3 -m xgelo xg Bayern Dortmund 1,8 0,6`. Die Werte stammen aus einer frei
  zugänglichen Seite, die xG je Spiel zeigt. Die Quelle heißt dann `manuell`; ein
  späterer Import mit xG ersetzt sie.
* **Kopierter Text.** Schneller als Spiel für Spiel: Auf einer Seite mit Ergebnissen und
  xG (etwa xgscore.io) die Spielliste im Browser markieren, kopieren, in eine Textdatei
  einfügen und `python3 -m xgelo xg --text liste.txt` aufrufen. Gelesen werden
  Vereinsnamen und Zahlen mit Nachkommastellen in der Form „Heim 1,85 0,92 Gast“ oder
  „Heim Gast 1,85 0,92“; ganze Zahlen (Tore, Minuten), Prozente und Werte über 8
  zählen nicht, Tabellen mit Werten je Verein werden erkannt und übergangen. Es folgt
  eine Vorschau, gespeichert wird erst nach „j“ (oder mit `--yes`). Eingetragen wird nur
  bei gespielten Spielen der Saison ohne xG oder mit früher von Hand eingetragenen
  Werten; Spiele mit xG aus einer anderen Quelle bleiben, wie sie sind. Ohne Datei:
  `python3 -m xgelo xg --text - --yes`, Text einfügen, Strg+D. Das ist Abschreiben
  per Zwischenablage, kein automatischer Abruf: Die Seite liest der Mensch im Browser.
  Ihre xG kommen aus einem anderen Modell als Understats (siehe unten).

Nicht eingebaut, obwohl dort xG stehen: FotMob (signierte Schnittstelle, dazu die
ausdrückliche Bitte, sie nicht automatisch abzurufen), Sofascore (Schutz gegen
automatische Abrufe, Nutzungsbedingungen), ESPN (Nutzungsbedingungen verbieten
automatischen Zugriff) und bundesliga.com (Daten der DFL, lizenzpflichtig). Der kostenlose
Tarif von API-Football reicht nur für die Saisons 2022 bis 2024.

### CSV-Import

`python3 -m xgelo import-csv DATEI_ODER_LINK …` liest jede andere xG-Quelle. Spalten:
`date` (oder `kickoff`), `home`, `away`, `xg_home`, `xg_away`, optional `goals_home`,
`goals_away`, `id`, `is_result`, `source`. Die üblichen Schreibweisen anderer Werkzeuge
werden ebenfalls erkannt: `home_team`/`away_team` und `home_xg`/`away_xg` (soccerdata,
worldfootballR), `h.title`/`xG.h` (Understat-JSON, mit pandas abgeflacht),
`HomeTeam`/`FTHG`, die alte FBref-Spielliste mit zwei `xG`-Spalten
(`Home, xG, Score, xG, Away`) und deutsche Kopfzeilen wie
`Datum;Uhrzeit;Heim;Gast;xG Heim;xG Gast`.

* **Eine Zeile je Verein und Spiel** geht auch: die Understat-Vereinsstatistik (`h_a`,
  `xG`, `xGA`, `scored`, `missed`, `date`, `team`) und Spiellisten eines Vereins mit
  Gegner-Spalte, wie FBref und worldfootballR sie ausgeben (`Venue`, `Opponent`, `xG`,
  `xGA`, `GF`, `GA`). Mit Gegner-Spalte ergibt jede Zeile ein Spiel; steht ein Spiel in
  den Listen beider Vereine, zählt es einmal. Ohne Gegner-Spalte werden die beiden
  Zeilen eines Spiels über die gleiche Anstoßzeit und gespiegelte Werte gefunden: Das
  xG der einen Seite ist das xGA der anderen, ebenso die Tore. Zeilen ohne eindeutige
  Gegenseite werden gemeldet, nicht geraten.
* **Wettbewerbe.** Hat die Datei eine Spalte wie `league`, `Comp` oder `Div`, bleiben nur
  Zeilen der Bundesliga (`Bundesliga`, `GER-Bundesliga`, `1. Bundesliga`, `D1`, `bl1`).
  Andere Ligen, 2. Bundesliga, Pokal und Europapokal werden gezählt und gemeldet. Wird
  keine Zeile als Bundesliga erkannt, ist das ein Fehler mit Hinweis; ist es doch die
  Bundesliga, ignoriert `--map league=-` die Spalte.
* **Spalten von Hand:** `--map "xg_home=Heim xG,xg_away=Gast xG"` ordnet Spalten zu,
  `Feld=-` ignoriert eine erkannte Spalte.
* Trenner `,` oder `;`, Dezimalkomma, UTF-8 oder Windows-1252 (Excel). Datumsangaben als
  `2020-09-18`, `2020-09-18 18:30`, ISO 8601 mit Zeitzone (wird wie bei Understat in UTC
  gespeichert), `18.09.2020` oder `18/09/2020`, auch mit eigener Uhrzeit-Spalte, oder als
  Unix-Zeitstempel. Die Saison ergibt sich aus dem Datum (Wechsel am 1. Juli). Zeilen ohne
  lesbares Datum oder Verein werden mit Zeilennummer gemeldet. Eine `id` mit
  Quellen-Präfix (`us:14090`, wie sie `export` schreibt) wird unverändert übernommen.
* **Links** statt Dateien gehen ebenfalls (`https://…/datei.csv`).
* Jede Paarung gibt es in einer Saison genau einmal. Bringt ein Import ein Spiel, das
  schon unter einer anderen Kennung in der Datenbank steht (gleiche Saison, gleiche
  Heim- und Gastmannschaft), übernimmt er dessen neue Werte, statt es ein zweites Mal
  anzulegen. Was die neue Quelle nicht hat, bleibt erhalten: Ein offenes Spiel löscht
  kein Ergebnis, und fehlende echte Tore lassen die vorhandenen stehen. Stehen trotzdem
  Paarungen doppelt in der Datenbank, warnt die Berechnung.
* Verschiedene Anbieter rechnen xG mit verschiedenen Modellen. Wer Quellen mischt,
  sollte deshalb eine Saison aus beiden Quellen vergleichen, bevor er sie kombiniert.
  Die Archive oben stammen alle von Understat, sie passen also zueinander.

Vereinsnamen aller Quellen werden auf einheitliche deutsche Namen abgebildet
(`xgelo/teams.py`). Unbekannte Namen erscheinen 1:1 und werden beim Import gemeldet.

## Befehle

```text
python3 -m xgelo [--db DATEI] init          Datenbank anlegen
python3 -m xgelo update [--seasons 2020-2025 | --all]
                                             xG holen (Understat, sonst Webarchiv), Spielplan von
                                             OpenLigaDB, 2.-Liga-Tabellen ergänzen, neu rechnen
python3 -m xgelo import-csv DATEI_ODER_LINK … [--map FELD=SPALTE,…] [--source NAME] [--no-compute]
python3 -m xgelo xg [--list] [--season 2026 | --all-seasons]
                                             xG gespielter Spiele von Hand eintragen
python3 -m xgelo xg HEIM GAST XG_HEIM XG_GAST  ein Spiel direkt, z. B. xg Bayern Dortmund 1,8 0,6
python3 -m xgelo xg --text DATEI [--yes]       xG aus kopierter Ergebnisliste, mit Vorschau
python3 -m xgelo compute                     nur neu rechnen
python3 -m xgelo probe [--season 2025]       Understat testen, ohne zu speichern
python3 -m xgelo status                      Überblick, Aktualität, Prognosegüte und Top 10
python3 -m xgelo teams                       Vereinsschlüssel
python3 -m xgelo serve [--host H] [--port P]
python3 -m xgelo run [--host H] [--port P]   Webseite und Aktualisierung in einem Prozess (ohne systemd)
python3 -m xgelo backup [--dir D] [--keep 14] Sicherung der Datenbank (eine pro Tag)
python3 -m xgelo restore DATEI               Datenbank aus einer Sicherung wiederherstellen
python3 -m xgelo export [DATEI]              alle Spiele als CSV im Format von import-csv
```

`probe` gibt 1 zurück, wenn Vereinsnamen unbekannt sind (dann `xgelo/teams.py` ergänzen).
`update` gibt 0 zurück, wenn alles geklappt hat. Bei 1 fehlten einzelne Saisons (der
nächste Lauf holt sie nach) oder für die laufende Saison kam nur der Spielplan ohne xG.
Bei 2 kam gar nichts an, und die Datenbank bleibt dann unverändert.

## Datensicherung

Unersetzlich sind nur die xG-Werte der Spiele, denn eine Quelle kann sich ändern oder
verschwinden. Alles andere rechnet `compute` jederzeit neu aus.

* **Automatisch:** Vor jedem Update sichert `xgelo-update.service` die Datenbank nach
  `~/.local/share/xgelo/backups/xgelo-JJJJ-MM-TT.sqlite`. Pro Tag gibt es eine Datei, die
  letzten 14 Tage bleiben erhalten. Die Sicherung nutzt die Online-Backup-Funktion von
  SQLite und ist deshalb auch bei laufender Webseite konsistent. Eine fehlgeschlagene
  Sicherung hält das Update nicht auf.
* **Nach einem Stromausfall:** Vor jedem Start von Webseite und Update prüft
  `python3 -m xgelo check --repair` die Datenbank. Ist sie beschädigt oder fehlt sie,
  wird sie als `xgelo-defekt-….sqlite` zur Seite gelegt und durch die neueste intakte
  Sicherung ersetzt; der nächste Update-Lauf holt den Rest nach. Eine beschädigte
  Datenbank überschreibt nie eine Sicherung, und jede Sicherung ist geprüft und auf der
  Platte (`fsync`), bevor sie die alte Datei ersetzt. Ohne `--repair` meldet `check`
  nur den Zustand (Rückgabewert 1 bei einem Schaden).
* **Wiederherstellen:** `python3 -m xgelo restore ~/.local/share/xgelo/backups/xgelo-2026-12-18.sqlite`.
  Der bisherige Stand wird vorher als `xgelo-vor-wiederherstellung-….sqlite` abgelegt
  und nie automatisch gelöscht. Die Webseite darf dabei weiterlaufen.
* **Export:** `python3 -m xgelo export spiele.csv` schreibt alle Spiele mit Kennung und
  Quelle. `python3 -m xgelo import-csv spiele.csv` stellt genau diese Zeilen in jeder,
  auch einer neuen, Datenbank wieder her. Ein späterer Understat-Abruf setzt dann auf
  denselben Zeilen auf.
* **Auf ein anderes Gerät** (USB-Stick, NAS): `XGELO_BACKUP_DIR` in `xgelo.env` setzen.
  Wegen der Härtung der Dienste darf `xgelo-update.service` dort erst schreiben, wenn
  man es freigibt: `sudo systemctl edit xgelo-update.service` öffnen und eintragen

  ```ini
  [Service]
  ReadWritePaths=/media/usb/xgelo-backups
  ```

## Einstellungen

Umgebungsvariablen. Für die Dienste trägt man sie in `~/.local/share/xgelo/xgelo.env` ein
(Vorlage: `deploy/xgelo.env.example`):

| Variable | Standard | Bedeutung |
|---|---|---|
| `XGELO_DATA_DIR` | `~/.local/share/xgelo` | Datenverzeichnis |
| `XGELO_DB` | `$XGELO_DATA_DIR/xgelo.sqlite` | Datenbank |
| `XGELO_HOST` / `XGELO_PORT` | `0.0.0.0` / `8780` | Webserver |
| `XGELO_FIRST_SEASON` | `2014` | erste geladene Saison (Startjahr); `2017`, wenn es für 2014/15–2016/17 keine Daten gibt |
| `XGELO_DISPLAY_FROM` | `2016` | ab hier angezeigt und gewertet (vorher Einschwingphase) |
| `XGELO_START_ELO` / `XGELO_HFA_START` | `1700` / `50` | Startwerte |
| `XGELO_INHERIT_ORDER` | `best_to_best` | oder `best_to_worst` |
| `XGELO_BACKUP_DIR` | `$XGELO_DATA_DIR/backups` | Ziel der täglichen Sicherungen |
| `XGELO_BACKUP_KEEP` | `14` | so viele Tage aufheben |
| `XGELO_WAYBACK` | `1` | `0`: keine Understat-Kopien aus dem Webarchiv |
| `XGELO_OPENLIGADB` | `1` | `0`: kein Spielplan von OpenLigaDB, wenn xG fehlen |
| `XGELO_XGSCORE` | `1` | `0`: keine xG der laufenden Saison von xgscore.io |
| `XGELO_XGTABLES` | `1` | `0`: keine Understat-xG abgeschlossener Saisons von xgtables.io |
| `XGELO_ODDS` | `1` | `0`: keine Wettquoten (football-data.co.uk, The Odds API) |
| `XGELO_ODDS_API_KEY` | – | kostenloser Schlüssel von the-odds-api.com: Quoten mehrere Tage im Voraus (2 Credits je Abruf: zwei am Tag und einer vor jedem Anpfiff, etwa 170 der 500 im Monat; unter 50 Rest entfallen die vor dem Anpfiff) |
| `XGELO_ODDS_HOURS_BEFORE` | `0` | welcher gespeicherte Quotenstand für den Markt-Tipp gilt (Stunden vor Anpfiff, `0` = der letzte) |
| `XGELO_ODDS_LEAD` | `60` | Minuten vor jedem Anpfiff, zu denen `quoten` (`xgelo-odds.timer`, nur mit systemd) die Quoten noch einmal liest |
| `XGELO_START_TABLE` | `1` | `0`: alle Vereine starten mit 1700 statt mit Werten aus der Tabelle 2013/14 |
| `XGELO_START_PER_GOAL` | `150` | Elo je Tor Tordifferenz pro Spiel für die Startwerte |
| `XGELO_KICKTIPP` | `4,3,2` | Kicktipp-Punkte für exaktes Ergebnis, Tordifferenz, Tendenz (`/kicktipp`) |

## Entwicklung

```bash
python3 -m unittest discover -s tests -t .     # 248 Tests, knapp eine Minute auf dem Pi
```

Die Tests nutzen **synthetische** Saisons (`tests/synthetic.py`). Die Vereine je Saison
sind echt, die xG-Werte zufällig. Damit sind geprüft:

* Rundung, Elo-Formeln und die Normierung der Tordifferenz (erwarteter Austausch bleibt
  erhalten).
* Symmetrie und Monotonie des Histogramms, Tilt und das 5×5-Raster.
* Nullsumme je Spiel, HFA-Tagesupdate und Elo-Übernahme bei Auf- und Abstieg (kuratiert,
  OpenLigaDB-Reihenfolge, unbestätigt).
* Alle Seiten und CSV-Schnittstellen, gzip und eine leere Datenbank.
* Der Abruf gegen einen lokalen Testserver: Wiederholungen, `Retry-After`, defekte
  Antworten, kein Ausweichen auf die Seite, solange Understat bremst, und ein `update`,
  dessen erster Import abbricht und beim nächsten Lauf vollständig wird.
* Der CSV-Import in den Formaten anderer Werkzeuge, auch mit einer Zeile je Verein und
  Spiel (eine ganze Saison übersteht den Weg über diese Form unverändert), der Filter auf
  die Bundesliga, Links, und dass ein Spiel aus zwei Quellen nur einmal zählt.
* Die kostenlosen Wege gegen einen lokalen Testserver: Kopien aus dem Webarchiv, der
  OpenLigaDB-Spielplan (Zeiten aus Berlin in UTC, gespielte Spiele ohne xG zählen nicht
  und stehen nicht in der Vorschau), das Eintragen von Hand und aus kopiertem Text
  (Tabellen je Verein, Prozente und Summen werden nicht für Spiele gehalten), dazu
  xgscore.io (nur passende Seiten zählen, robots.txt, Seitenbudget, gemerkte Seiten). Dazu ein `update`, bei
  dem Understat ausfällt.

Zusätzlich lief der Understat-Parser gegen echte, mitgeschnittene Understat-Antworten
(Premier League 2020/21, aus den Testdaten des Open-Source-Pakets `understatapi`), und
zwar über beide Formate: `getLeagueData` und `datesData` in der Seite. Beide ergaben
identische Spiele. Mit diesen echten xG-Werten liefen auch Berechnung und alle Seiten
fehlerfrei. Gegen die laufende Understat-Seite für die Bundesliga wurde noch nicht
getestet; das passiert beim ersten `probe` bzw. `update` auf dem Pi.

Aufbau:

```text
xgelo/
  config.py       Konstanten (ClubElo) und Projektentscheidungen
  model.py        Elo-Mathematik, Histogramm, Tilt, Wahrscheinlichkeiten
  engine.py       Durchrechnung der Historie, Auf-/Abstieg, Speicherung
  scheduler.py    `run`: Aktualisierung nach Zeitplan ohne systemd
  promotions.py   Zuordnung Aufsteiger ↔ Absteiger
  teams.py        einheitliche Vereinsnamen
  db.py           SQLite-Schema
  manual.py       `xg`: xG von Hand eintragen
  sources/        Understat, Webarchiv, OpenLigaDB, xgscore.io, CSV, HTTP-Client
  web/            Server, Seiten, SVG-Diagramme, CSS/JS
data/promotions.json   kuratierte Auf-/Absteiger 2015–2025
deploy/                systemd-Units und install.sh
```
