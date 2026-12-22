# Strategien im Kicktipp-Vergleich, 2021/22 bis 2025/26

Stand 22.12.2026. 1530 Spiele, Regel 4/3/2, gewertet mit den echten Toren. Nachrechnen (rund fünf Minuten auf dem Pi,
braucht numpy, liest die Datenbank nur):

    python3 research/backtest.py --db ../data/xgelo.sqlite

Jedes Spiel wird nur mit Wissen von vorher getippt. Einstellungen (Halbwertszeiten, K, Gewichte) wurden auf 2016/17 bis
2020/21 nach der Wahrscheinlichkeit der echten Ergebnisse gewählt, nicht nach Punkten und nicht auf den Testsaisons. Ohne
anderen Hinweis gilt: Tipp mit den meisten erwarteten Punkten, Remis erlaubt.

"heute" meint den Tipp der Webseite bis 22.12.2026 (Remis erlaubt); seitdem tippt sie ohne Remis (Zeile "xG-Elo
(Webseite), ohne Remis-Tipps"). "gegen heute" ist der Abstand je Saison zu diesem alten Tipp, dahinter der 95-%-Bereich (ganze Spieltagswochen
neu gezogen). RPS: Güte der 1-X-2-Vorhersage, kleiner ist besser.

| Strategie | Punkte je Saison | gegen heute | 95-%-Bereich | RPS | exakt | Remis-Tipps | 21/22 | 22/23 | 23/24 | 24/25 | 25/26 |
|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|
| Quoten zum Anpfiff | 418,0 | +15,4 | -3 bis +34 | 0,1964 | 8,0 % | 0 % | 393 | 402 | 442 | 413 | 440 |
| Ähnliche Quoten-Spiele | 413,0 | +10,4 | -10 bis +28 | 0,1985 | 8,7 % | 0 % | 394 | 393 | 427 | 403 | 448 |
| Quotenfavorit immer 2:1 | 412,4 | +9,8 | -9 bis +27 | – | 8,8 % | 0 % | 398 | 412 | 420 | 403 | 429 |
| Quoten vorab + eigene Modelle | 412,0 | +9,4 | -10 bis +28 | 0,1976 | 8,5 % | 0 % | 386 | 411 | 438 | 395 | 430 |
| Quoten vorab, auf Tore geeicht | 411,2 | +8,6 | -10 bis +27 | 0,1973 | 8,6 % | 0 % | 392 | 413 | 433 | 391 | 427 |
| Mischung Quoten + eigene Modelle | 411,2 | +8,6 | -10 bis +27 | 0,1977 | 8,4 % | 0 % | 400 | 417 | 420 | 398 | 421 |
| xG-Elo (Webseite), ohne Remis-Tipps | 411,0 | +8,4 | -10 bis +26 | – | 9,0 % | 0 % | 399 | 419 | 406 | 400 | 431 |
| Quoten vorab | 408,2 | +5,6 | -13 bis +24 | 0,1970 | 7,9 % | 0 % | 385 | 408 | 418 | 413 | 417 |
| Quoten vorab, Power-Marge | 406,4 | +3,8 | -15 bis +22 | 0,1970 | 7,7 % | 0 % | 385 | 403 | 413 | 416 | 415 |
| xG-Elo, auf echte Tore geeicht | 405,4 | +2,8 | -15 bis +21 | 0,2001 | 7,8 % | 0 % | 392 | 411 | 405 | 395 | 424 |
| Elo mit echten Toren (ClubElo) | 405,4 | +2,8 | -17 bis +23 | 0,2020 | 8,3 % | 0 % | 386 | 419 | 396 | 401 | 425 |
| Angriff/Abwehr, nur xG | 404,8 | +2,2 | -15 bis +19 | 0,2006 | 8,7 % | 0 % | 385 | 412 | 411 | 389 | 427 |
| Alle eigenen Modelle kombiniert | 403,4 | +0,8 | -18 bis +19 | 0,2000 | 8,4 % | 0 % | 380 | 416 | 406 | 393 | 422 |
| Angriff/Abwehr, Tore + xG | 403,2 | +0,6 | -16 bis +18 | 0,2005 | 8,5 % | 0 % | 379 | 411 | 418 | 379 | 429 |
| xG-Elo (Webseite heute) | 402,6 | – | – | 0,2015 | 10,6 % | 19 % | 396 | 414 | 390 | 376 | 437 |
| Form der letzten Spiele | 401,6 | -1,0 | -19 bis +17 | 0,2016 | 9,0 % | 0 % | 374 | 414 | 413 | 389 | 418 |
| Elo mit ungerundeten xG | 399,6 | -3,0 | -21 bis +14 | 0,2003 | 8,3 % | 0 % | 373 | 407 | 392 | 394 | 432 |
| Pi-Rating | 399,4 | -3,2 | -22 bis +14 | 0,2003 | 8,4 % | 0 % | 380 | 416 | 392 | 382 | 427 |
| Angriff/Abwehr, nur Tore | 398,8 | -3,8 | -23 bis +15 | 0,2028 | 8,3 % | 0 % | 378 | 413 | 403 | 375 | 425 |
| Immer 2:1 | 347,2 | -55,4 | -78 bis -33 | – | 7,8 % | 0 % | 379 | 368 | 338 | 299 | 352 |
| Immer 1:0 | 341,8 | -60,8 | -84 bis -38 | – | 6,1 % | 0 % | 373 | 359 | 329 | 300 | 348 |
| Quoten: wahrscheinlichstes Ergebnis | 334,8 | -67,8 | -97 bis -38 | – | 11,9 % | 70 % | 365 | 288 | 403 | 294 | 324 |
| Immer 1:1 | 225,2 | -177,4 | -211 bis -144 | – | 11,8 % | 100 % | 228 | 226 | 244 | 210 | 218 |

## Was daraus folgt

* Keine Strategie ist auf fünf Saisons nachweisbar besser als der heutige Tipp: Alle Bereiche der vorderen Plätze
  schließen die Null ein. Bei über 20 verglichenen Strategien liegt immer eine zufällig vorn.
* Nachweisbar schlechter sind nur die festen Tipps und das wahrscheinlichste Ergebnis.
* Die Quoten sagen den Ausgang am besten voraus (kleinster RPS). Die eigenen Modelle fügen ihnen nichts Messbares hinzu.
  Schlussquoten gibt es erst kurz vor dem Anpfiff.
* Kein auf echte Tore geeichtes Modell tippt in den Testsaisons ein Remis. Der heutige Tipp tut es in 19 % der Spiele,
  weil gerundete xG öfter unentschieden enden als echte Spiele.
* xG-Elo ohne Remis-Tipps gegen den heutigen Tipp, je Saison: 2016/17–2020/21 +33,6 ± 19,6; 2021/22–2025/26 +8,4 ± 16,4;
  alle 3186 Spiele seit 2016/17 +20,6 ± 12,3. Über den langen Zeitraum ist das der einzige belegte Gewinn.

## bundesliga-prognose.de

Die Seite rechnet aus alten Ergebnissen mit Heim- und Auswärtsstärke und zeigt zu jedem vergangenen Spiel ihren Tipp neben
dem Ergebnis. Dieselben 1530 Spiele, Regel 4/3/2 (`research/bundesliga_prognose.py`):

| Tipp | Punkte je Saison | gegen xG-Elo | 95-%-Bereich | exakt | Tendenz richtig | Remis-Tipps | 21/22 | 22/23 | 23/24 | 24/25 | 25/26 |
|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|
| Mehrheit aus xG-Elo, Quoten und bundesliga-prognose.de, als 2:1 | 413,4 | +2,4 | -4 bis +9 | 8,9 % | 52,9 % | 0 % | 402 | 419 | 413 | 400 | 433 |
| Quotenfavorit immer 2:1 | 412,4 | +1,4 | -10 bis +13 | 8,8 % | 52,9 % | 0 % | 398 | 412 | 420 | 403 | 429 |
| xG-Elo (Webseite), ohne Remis-Tipps | 411,0 | – | – | 9,0 % | 52,4 % | 0 % | 399 | 419 | 406 | 400 | 431 |
| Quoten vorab | 408,2 | -2,8 | -16 bis +9 | 7,9 % | 52,9 % | 0 % | 385 | 408 | 418 | 413 | 417 |
| ihre Tendenz, als 2:1 getippt, ihre Remis durch xG-Elo ersetzt | 399,2 | -11,8 | -27 bis +4 | 8,8 % | 50,7 % | 0 % | 396 | 395 | 397 | 387 | 421 |
| bundesliga-prognose.de | 358,0 | -53,0 | -77 bis -30 | 7,7 % | 46,7 % | 18 % | 348 | 359 | 378 | 342 | 363 |
| Immer 2:1 | 347,2 | -63,8 | -86 bis -42 | 7,8 % | 44,1 % | 0 % | 379 | 368 | 338 | 299 | 352 |

Laufende Saison, 126 Spiele: bundesliga-prognose.de 138 Punkte, xG-Elo 189. Dass die Seite alte Tipps
nachträglich ändert, ist unwahrscheinlich: ProfNet zählte 2021/22 während der Saison 221 Punkte (Regel 3/2/1,
Pressemitteilung vom 04.08.2022), aus dem Archiv ergeben sich 213, oder 220, wenn ein Remis-Tipp bei einem anderen
Remis als richtige Tordifferenz zählt.

## Lassen sich die Parameter von xG-Elo verfeinern?

Stand 22.12.2026, `research/tuning.py` (rund 15 Minuten auf dem Pi mit zwei Prozessen, liest die Datenbank nur). 1351
Einstellungen von K, Tordifferenz-Exponent, Sommer-Rückkehr zum Mittel, K zu Saisonbeginn, Aufsteiger-Zuschlag,
Heimvorteil-Rate, Anteil echter Tore, Anteil ungerundeter xG und Histogramm-Glättung; der Tilt nur einzeln. Gewählt auf
2016/17–2020/21, geprüft auf 2021/22–2025/26, Tippregel wie auf der Webseite. Abstand zu den heutigen Werten:

| Gewählt nach | Punkte je Saison | 95-%-Bereich | erwartete Punkte* | 95-%-Bereich |
|---|--:|--:|--:|--:|
| Log-Loss der echten Ergebnisse | +1,6 | -8 bis +11 | -0,0 | -1,2 bis +1,1 |
| Nähe zu den Schlussquoten | +0,2 | -9 bis +9 | +0,5 | -0,5 bis +1,5 |
| Punkten | -2,6 | -15 bis +10 | -2,6 | -4,2 bis -1,0 |
| erwarteten Punkten* | -4,2 | -13 bis +4 | -1,5 | -2,7 bis -0,4 |
| Log-Loss, vor jeder Saison neu | +0,6 | -10 bis +10 | -0,6 | -1,9 bis +0,6 |
| nur K = 28 statt 20 | +1,0 | -6 bis +7 | +0,0 | -0,6 bis +0,7 |
| zum Vergleich: Schlussquoten statt xG-Elo | +6,6 | -7 bis +19 | +9,0 | +7,9 bis +10,1 |

\* Punkte, die der Tipp im Mittel brächte, wenn die Schlussquoten die wahren Chancen wären: fast ohne Ergebnisglück. Dieses
Maß kam nach einem Probelauf mit 91 Einstellungen dazu; es bevorzugt Tipps nahe am Markt.

* Kein Gewinn durch andere Parameter. Die heutigen Werte bleiben.
* Punkte aus alten Saisons taugen nicht zur Auswahl: Zwischen beiden Zeiträumen hängen sie über alle Einstellungen nicht
  zusammen (r = -0,14). Die in der Rückschau beste Einstellung hätte im Test +9,6 Punkte je Saison gebracht, auf den Jahren
  davor aber -1,8.
* Die Wahrscheinlichkeiten lassen sich leicht an die Schlussquoten annähern (mehr K am Saisonanfang, etwa 40 % echte Tore,
  Aufsteiger höher). Der Abstand schrumpft um 0,95 von 12,6 Tausendsteln, der Log-Loss der echten Ergebnisse wird dabei nicht besser.
* Der Tilt ändert die 1-X-2-Chancen gar nicht und die Punkte kaum.
* Tippregeln (Favorit immer 2:1, ab einer Siegchance 3:1 oder 2:0, Histogramm der echten Ergebnisse): keine liegt im Test vor
  der heutigen; nach erwarteten Punkten sind es höchstens rund 1 Punkt je Saison.
* Nach oben ist wenig Platz: erwartet 414,8 heute gegen 423,8 mit den Schlussquoten. Dieser Rest steckt in Wissen, das xG-Elo
  nicht hat (Aufstellungen, Verletzte, Transfers), nicht in seinen Parametern.
