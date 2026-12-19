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
| `xgelo-update.service` | Sicherung der Datenbank, dann xG von Understat holen und alles neu berechnen |
| `xgelo-update.timer` | startet das Update täglich um 07:20 und 23:40 |

Weitere Optionen: `--no-import` (ohne ersten Import), `--check` (vorher Tests laufen
lassen), `--print` (Units nur anzeigen) und `--uninstall` (Daten bleiben erhalten).
Die Datenbank liegt in `~/.local/share/xgelo/xgelo.sqlite`, die täglichen Sicherungen in
`~/.local/share/xgelo/backups/` (siehe [Datensicherung](#datensicherung)).

**Neue Version einspielen:** im Verzeichnis `xg-elo` `git pull` und danach noch einmal
`./deploy/install.sh`. Das schreibt die Units neu, holt die aktuellen Daten, rechnet alles
neu und startet die Webseite neu. Datenbank, Sicherungen und `xgelo.env` bleiben erhalten.

Hängt die Aktualisierung (Understat nicht erreichbar oder Format geändert), zeigt jede
Seite einen Hinweis „Daten nicht aktuell“. Das passiert, sobald Spiele seit über 36 Stunden
ohne xG-Werte sind und der letzte erfolgreiche Abruf älter als 36 Stunden ist. Verlegte
Spiele allein lösen ihn nicht aus. Die Ursache steht im Journal:
`journalctl -u xgelo-update -n 30`.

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

## Seiten

| Pfad | Inhalt |
|---|---|
| `/` | Rangliste mit Elo, letzter Änderung, Tilt und Verlauf. Mit `?datum=JJJJ-MM-TT` an jedem Tag seit 2014. Rechts die nächsten Spiele. |
| `/spiele` | Alle Spiele einer Saison nach Spieltagen. Je Spiel: xG, xG-Ergebnis, Elo vorher, 1-X-2 und das **4×4-Raster der xG-Ergebnisse** (0, 1, 2, X für beide Teams, X = 3+). Filter nach Saison und Verein. |
| `/spiel/<id>` | Einzelnes Spiel: großes Wahrscheinlichkeitsraster, die komplette Rechnung (E, ΔElo, Normierung, HFA, Tilt) und der Elo-Verlauf beider Teams in dieser Saison. |
| `/verein/<verein>` | Elo-Graph des Vereins mit Auf- und Abstiegen, Saisonbilanz und Spielliste. |
| `/vorschau` | Offene Partien mit 1-X-2 und allen 16 xG-Ergebnis-Wahrscheinlichkeiten. |
| `/duell` | **Jeder gegen jeden:** für jede Paarung der aktuellen 18 Bundesligisten das 4×4-Raster und 1-X-2 mit den Ratings von heute (`?heim=…&gast=…`), die bisherigen Duelle der beiden seit 2019/20 mit Bilanz nach xG-Ergebnis und die Matrix aller 306 Paarungen mit der Heimsieg-Wahrscheinlichkeit. |
| `/tabelle` | Die Tabelle, wenn jedes Spiel mit seinem gerundeten xG-Ergebnis geendet hätte. |
| `/aufstieg` | Welcher Aufsteiger welche Elo übernommen hat. |
| `/system` | Methodik, aktuelle Parameter, Ergebnis-Histogramm, HFA-Verlauf und Prognosegüte ohne Blick in die Zukunft (Trefferquote, RPS und Kalibrierung gegenüber einer Prognose ohne Elo, je Saison; das Histogramm wird dafür zu Beginn jeder Saison nur aus den Spielen davor geschätzt). |
| `/api` | CSV-Schnittstellen im Stil der ClubElo-API (siehe unten). |

Understat liefert keine Spieltagsnummern. Die Spieltage werden deshalb aus der Reihenfolge der Spiele abgeleitet, und Nachholspiele erscheinen beim Spieltag ihres Termins.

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
| `/api/status.json` | Zeitpunkt von Berechnung und letztem Abruf, HFA, Hinweise, `stale`/`overdue_matches` (Aktualität), `missing_seasons` (noch nicht geladene Saisons) |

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
* **Geschlossene Liga, Einschwingphase.** Understat hat Bundesliga-xG ab 2014/15. Alle
  Teams starten dort mit 1700 Elo, HFA startet bei 50. Die Saisons 2014/15 bis 2018/19
  dienen nur dazu, dass die Werte ab 2019/20 eingeschwungen sind. Angezeigt wird
  standardmäßig ab 2019/20, damit das ganze Kalenderjahr 2020 enthalten ist. Die
  Einschwingphase ist einblendbar.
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
* **Anzeige im 4×4-Raster** 0, 1, 2, X für beide Teams (X = 3 oder mehr). Prozent und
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
  und es gibt keine Aussage, ob die Seite zurückkommt. Bis dahin kommen die Daten über
  den CSV-Import: die alten Saisons aus einer Kopie des Understat-Archivs, die laufende
  Saison aus einer anderen Quelle.
* **OpenLigaDB** (api.openligadb.de) liefert nur die 2.-Liga-Abschlusstabelle für
  Saisonwechsel, die nicht kuratiert sind.
* **CSV-Import** ist für jede andere xG-Quelle gedacht:
  `python3 -m xgelo import-csv datei.csv`. Spalten: `date` (oder `kickoff`), `home`,
  `away`, `xg_home`, `xg_away`, optional `goals_home`, `goals_away`, `id`, `is_result`,
  `source`. Die üblichen Schreibweisen anderer Werkzeuge werden ebenfalls erkannt:
  `home_team`/`away_team` und `home_xg`/`away_xg` (soccerdata, worldfootballR),
  `h.title`/`xG.h` (Understat-JSON, mit pandas abgeflacht), `HomeTeam`/`FTHG`, die alte
  FBref-Spielliste mit zwei `xG`-Spalten (`Home, xG, Score, xG, Away`) und deutsche
  Kopfzeilen wie `Datum;Uhrzeit;Heim;Gast;xG Heim;xG Gast`. Trenner `,` oder `;`,
  Dezimalkomma, UTF-8 oder Windows-1252 (Excel). Datumsangaben als `2020-09-18`,
  `2020-09-18 18:30`, ISO 8601 mit Zeitzone (wird wie bei Understat in UTC gespeichert),
  `18.09.2020` oder `18/09/2020`, auch mit eigener Uhrzeit-Spalte. Die Saison ergibt sich
  aus dem Datum (Wechsel am 1. Juli). Zeilen ohne lesbares Datum oder Verein werden mit
  Zeilennummer gemeldet. Eine `id` mit Quellen-Präfix (`us:14090`, wie sie `export`
  schreibt) wird unverändert übernommen.
  Jede Paarung gibt es in einer Saison genau einmal. Bringt ein Import ein Spiel, das
  schon unter einer anderen Kennung in der Datenbank steht (gleiche Saison, gleiche
  Heim- und Gastmannschaft), übernimmt er dessen neue Werte, statt es ein zweites Mal
  anzulegen. Was die neue Quelle nicht hat, bleibt erhalten: Ein offenes Spiel löscht
  kein Ergebnis, und fehlende echte Tore lassen die vorhandenen stehen. Stehen trotzdem
  Paarungen doppelt in der Datenbank, warnt die Berechnung.
  Verschiedene Anbieter rechnen xG mit verschiedenen Modellen. Wer Quellen mischt,
  sollte deshalb eine Saison aus beiden Quellen vergleichen, bevor er sie kombiniert.

Vereinsnamen aller Quellen werden auf einheitliche deutsche Namen abgebildet
(`xgelo/teams.py`). Unbekannte Namen erscheinen 1:1 und werden beim Import gemeldet.

## Befehle

```text
python3 -m xgelo [--db DATEI] init          Datenbank anlegen
python3 -m xgelo update [--seasons 2020-2025 | --all]
                                             Understat holen, 2.-Liga-Tabellen ergänzen, neu rechnen
python3 -m xgelo import-csv DATEI [--source NAME] [--no-compute]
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
nächste Lauf holt sie nach), bei 2 kam gar nichts an, und die Datenbank bleibt dann
unverändert.

## Datensicherung

Unersetzlich sind nur die xG-Werte der Spiele, denn eine Quelle kann sich ändern oder
verschwinden. Alles andere rechnet `compute` jederzeit neu aus.

* **Automatisch:** Vor jedem Update sichert `xgelo-update.service` die Datenbank nach
  `~/.local/share/xgelo/backups/xgelo-JJJJ-MM-TT.sqlite`. Pro Tag gibt es eine Datei, die
  letzten 14 Tage bleiben erhalten. Die Sicherung nutzt die Online-Backup-Funktion von
  SQLite und ist deshalb auch bei laufender Webseite konsistent. Eine fehlgeschlagene
  Sicherung hält das Update nicht auf.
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
| `XGELO_FIRST_SEASON` | `2014` | erste geladene Saison (Startjahr) |
| `XGELO_DISPLAY_FROM` | `2019` | ab hier standardmäßig angezeigt |
| `XGELO_START_ELO` / `XGELO_HFA_START` | `1700` / `50` | Startwerte |
| `XGELO_INHERIT_ORDER` | `best_to_best` | oder `best_to_worst` |
| `XGELO_BACKUP_DIR` | `$XGELO_DATA_DIR/backups` | Ziel der täglichen Sicherungen |
| `XGELO_BACKUP_KEEP` | `14` | so viele Tage aufheben |

## Entwicklung

```bash
python3 -m unittest discover -s tests -t .     # 134 Tests, wenige Sekunden
```

Die Tests nutzen **synthetische** Saisons (`tests/synthetic.py`). Die Vereine je Saison
sind echt, die xG-Werte zufällig. Damit sind geprüft:

* Rundung, Elo-Formeln und die Normierung der Tordifferenz (erwarteter Austausch bleibt
  erhalten).
* Symmetrie und Monotonie des Histogramms, Tilt und das 4×4-Raster.
* Nullsumme je Spiel, HFA-Tagesupdate und Elo-Übernahme bei Auf- und Abstieg (kuratiert,
  OpenLigaDB-Reihenfolge, unbestätigt).
* Alle Seiten und CSV-Schnittstellen, gzip und eine leere Datenbank.
* Der Abruf gegen einen lokalen Testserver: Wiederholungen, `Retry-After`, defekte
  Antworten, kein Ausweichen auf die Seite, solange Understat bremst, und ein `update`,
  dessen erster Import abbricht und beim nächsten Lauf vollständig wird.
* Der CSV-Import in den Formaten anderer Werkzeuge, und dass ein Spiel aus zwei Quellen
  nur einmal zählt.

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
  sources/        Understat, OpenLigaDB, CSV, HTTP-Client
  web/            Server, Seiten, SVG-Diagramme, CSS/JS
data/promotions.json   kuratierte Auf-/Absteiger 2015–2025
deploy/                systemd-Units und install.sh
```
