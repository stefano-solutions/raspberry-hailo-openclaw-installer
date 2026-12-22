# Strategien im Kicktipp-Vergleich, 2021/22 bis 2025/26

Stand 22.12.2026. 1530 Spiele, Regel 4/3/2, gewertet mit den echten Toren. Nachrechnen (rund fünf Minuten auf dem Pi,
braucht numpy, liest die Datenbank nur):

    python3 research/backtest.py --db ../data/xgelo.sqlite

Jedes Spiel wird nur mit Wissen von vorher getippt. Einstellungen (Halbwertszeiten, K, Gewichte) wurden auf 2016/17 bis
2020/21 nach der Wahrscheinlichkeit der echten Ergebnisse gewählt, nicht nach Punkten und nicht auf den Testsaisons. Ohne
anderen Hinweis gilt: Tipp mit den meisten erwarteten Punkten, Remis erlaubt.

"gegen heute" ist der Abstand je Saison zum heutigen Tipp der Webseite, dahinter der 95-%-Bereich (ganze Spieltagswochen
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

