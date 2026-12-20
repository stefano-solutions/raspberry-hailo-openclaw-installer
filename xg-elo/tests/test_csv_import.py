"""CSV import from other tools' layouts, and one match from two sources counted once."""

import contextlib
import http.server
import io
import os
import random
import tempfile
import threading
import unittest
from unittest import mock

from xgelo import __main__ as cli, db, engine
from xgelo.sources import MatchRow, csvsource, http as xhttp, store_matches
from tests import synthetic
from tests.test_http import direct_client

ARCHIVE = ("fixture_id,understat_id,season,date,home_team,away_team,home_goals,away_goals,home_xg,away_xg\n"
           "900001,14090,2020/21,2020-09-18 18:30:00,Bayern Munich,Schalke 04,8,0,4.17,0.47\n"
           "900002,14091,2020/21,2020-09-19 13:30:00,Eintracht Frankfurt,Arminia Bielefeld,1,1,1.12,0.95\n")


class _Files(http.server.BaseHTTPRequestHandler):
    pages = {"/bundesliga_2020_fixtures.csv": ("text/csv", ARCHIVE.encode()),
             "/understat-data/": ("text/html", b"<!doctype html><html><body>Downloads</body></html>")}

    def do_GET(self):
        kind, body = self.pages.get(self.path, ("text/plain", b""))
        self.send_response(200 if self.path in self.pages else 404)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def setUpModule():
    global SERVER, BASE
    SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Files)
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()


class LayoutTest(unittest.TestCase):
    def test_soccerdata_and_worldfootballr_names(self):
        rows = csvsource.parse_csv(
            "game_id,datetime,home_team,away_team,home_goals,away_goals,home_xG,away_xG,isResult\n"
            "14090,2020-09-18 18:30:00,Bayern Munich,Schalke 04,8,0,4.17,0.47,True\n")
        r = rows[0]
        self.assertEqual((r.id, r.kickoff, r.home_name, r.away_name), (
            "csv:14090", "2020-09-18 18:30:00", "Bayern Munich", "Schalke 04"))
        self.assertEqual((r.xg_home, r.xg_away, r.goals_home, r.goals_away), (4.17, 0.47, 8, 0))
        self.assertTrue(r.is_result)

    def test_understat_json_flattened_by_pandas(self):
        rows = csvsource.parse_csv("id,isResult,h.title,a.title,goals.h,goals.a,xG.h,xG.a,datetime\n"
                                   "14090,True,Bayern Munich,Schalke 04,8,0,4.17,0.47,2020-09-18 18:30:00\n")
        self.assertEqual((rows[0].home_name, rows[0].xg_away, rows[0].goals_home), ("Bayern Munich", 0.47, 8))

    def test_old_fbref_fixture_list_with_two_xg_columns(self):
        rows = csvsource.parse_csv(
            "Wk,Day,Date,Time,Home,xG,Score,xG,Away,Attendance,Venue\n"
            "1,Fri,2020-09-18,20:30,Bayern Munich,4.2,8–0,0.5,Schalke 04,0,Allianz Arena\n"
            "34,Sat,2021-05-22,15:30,Hertha BSC,,,,Hoffenheim,,Olympiastadion\n", source="fbref")
        self.assertEqual((rows[0].xg_home, rows[0].xg_away), (4.2, 0.5))
        self.assertEqual((rows[0].goals_home, rows[0].goals_away), (8, 0))
        self.assertEqual(rows[0].kickoff, "2020-09-18 20:30:00")
        self.assertFalse(rows[1].is_result)

    def test_pandas_names_the_second_xg_column_xg_1(self):
        rows = csvsource.parse_csv("Date,Home,xG,Score,xG.1,Away\n2020-09-18,Bayern Munich,4.2,8-0,0.5,Schalke 04\n")
        self.assertEqual((rows[0].xg_home, rows[0].xg_away), (4.2, 0.5))

    def test_german_spreadsheet(self):
        rows = csvsource.parse_csv("Datum;Uhrzeit;Heim;Gast;xG Heim;xG Gast;Ergebnis\n"
                                   "18.09.2020;20:30;Bayern München;Schalke 04;4,2;0,5;8:0\n")
        r = rows[0]
        self.assertEqual((r.kickoff, r.home_name, r.xg_home, r.goals_home), (
            "2020-09-18 20:30:00", "Bayern München", 4.2, 8))
        self.assertEqual(r.season, 2020)

    def test_dates(self):
        k = csvsource.kickoff_of
        self.assertEqual(k("2020-09-18"), "2020-09-18 15:30:00")
        self.assertEqual(k("2020-09-18T18:30:00+02:00"), "2020-09-18 16:30:00")   # into UTC
        self.assertEqual(k("2020-09-18T18:30:00Z"), "2020-09-18 18:30:00")
        self.assertEqual(k("1600453800"), "2020-09-18 18:30:00")
        self.assertEqual(k("18/09/2020"), "2020-09-18 15:30:00")
        self.assertEqual(k("18.09.2020 20:30"), "2020-09-18 20:30:00")
        self.assertEqual(k("Sep 18 2020 - 6:30pm"), "2020-09-18 18:30:00")
        self.assertEqual(k("2020-09-18", "20:30"), "2020-09-18 20:30:00")
        for bad in ("", "Spieltag 1", "31.02.2021", "2021-13-01"):
            self.assertIsNone(k(bad), bad)

    def test_season_comes_from_the_date_whatever_the_season_column_says(self):
        rows = csvsource.parse_csv("season,date,home,away,xg_home,xg_away\n"
                                   "2020/21,2021-03-01,Bayern Munich,Schalke 04,1,1\n"
                                   "2021,2020-09-18,Bayern Munich,Werder Bremen,1,1\n")
        self.assertEqual([r.season for r in rows], [2020, 2020])

    def test_unreadable_numbers_leave_the_match_open(self):
        rows = csvsource.parse_csv("date,home,away,xg_home,xg_away,goals_home\n"
                                   "2020-09-18,A,B,NaN,0.5,x\n2020-09-19,C,D,-,n/a,\n"
                                   "2020-09-20,E,F,inf,-1,\n")
        self.assertEqual([r.is_result for r in rows], [False, False, False])
        self.assertIsNone(rows[0].goals_home)

    def test_lines_without_date_or_club_are_reported(self):
        skipped = []
        rows = csvsource.parse_csv("date,home,away,xg_home,xg_away\n"
                                   "2020-09-18,A,B,1,1\nunbekannt,C,D,1,1\n\n2020-09-19,,E,1,1\n",
                                   skipped=skipped)
        self.assertEqual(len(rows), 1)
        self.assertEqual(skipped, [3, 5])

    def test_missing_columns_are_named(self):
        with self.assertRaises(RuntimeError) as cm:
            csvsource.parse_csv("Spieltag,Heim,Gast,Tore\n1,A,B,2:1\n")
        self.assertIn("Datum", str(cm.exception))
        self.assertIn("xG Heim", str(cm.exception))
        self.assertIn("Spieltag", str(cm.exception))

    def test_windows_1252_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "excel.csv")
            with open(path, "wb") as fh:
                fh.write("date;home;away;xg_home;xg_away\n2021-02-21;1. FC Köln;Hertha BSC;1,0;1,2\n"
                         .encode("cp1252"))
            rows = csvsource.parse_csv(csvsource.read_text(path))
        self.assertEqual(rows[0].home_name, "1. FC Köln")
        with self.assertRaises(RuntimeError):
            csvsource.read_text(os.path.join(tmp, "fehlt.csv"))


class ArchiveTest(unittest.TestCase):
    """xGTables' free Understat archive: one CSV per season, also straight from a link."""

    def test_understat_id_gives_the_ids_of_the_live_import(self):
        rows = csvsource.parse_csv(ARCHIVE)
        self.assertEqual([r.id for r in rows], ["us:14090", "us:14091"])
        self.assertEqual([r.season for r in rows], [2020, 2020])
        conn = db.connect(":memory:")
        try:
            db.init(conn)
            live = MatchRow(id="us:14090", season=2020, kickoff="2020-09-18 18:30:00", home_name="Bayern Munich",
                            away_name="Schalke 04", is_result=True, xg_home=4.17, xg_away=0.47, goals_home=8,
                            goals_away=0, source="understat")
            store_matches(conn, [live])
            stats = store_matches(conn, rows)
            self.assertEqual((stats["inserted"], stats["same_match"]), (1, 0))   # matched by id
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0], 2)
        finally:
            conn.close()

    def test_link(self):
        text = csvsource.read_text(BASE + "/bundesliga_2020_fixtures.csv", direct_client(sleep=lambda s: None))
        self.assertEqual(len(csvsource.parse_csv(text)), 2)

    def test_link_to_the_download_page_instead_of_the_file(self):
        with self.assertRaises(RuntimeError) as cm:
            csvsource.read_text(BASE + "/understat-data/", direct_client(sleep=lambda s: None))
        self.assertIn("Webseite statt einer CSV-Datei", str(cm.exception))

    def test_columns_named_by_hand(self):
        mapping = csvsource.parse_mapping("kickoff=Anpfiff, home=Gastgeber, away=Gäste, "
                                          "xg_home=xG (Gastgeber), xg_away=xG (Gäste)")
        rows = csvsource.parse_csv("Anpfiff;Gastgeber;Gäste;xG (Gastgeber);xG (Gäste)\n"
                                   "20.12.2026 15:30;Bayern München;Borussia Dortmund;2,1;0,9\n", mapping=mapping)
        self.assertEqual((rows[0].home_name, rows[0].xg_home, rows[0].xg_away), ("Bayern München", 2.1, 0.9))
        for bad in ("xg_home", "tore=Tore", "xg_home="):
            with self.assertRaises(RuntimeError):
                csvsource.parse_mapping(bad)
        with self.assertRaises(RuntimeError) as cm:
            csvsource.parse_csv("a,b\n1,2\n", mapping={"xg_home": "Heim xG"})
        self.assertIn("Heim xG", str(cm.exception))


# Test data in the layouts of two free archives. The numbers are invented.
# Understat's team history, as in understat_per_game.csv: one row per club and game,
# six leagues in one file, no opponent column.
PER_GAME = (
    "league,year,h_a,xG,xGA,npxG,npxGA,deep,deep_allowed,scored,missed,xpts,result,date,wins,draws,loses,"
    "pts,npxGD,team,xG_diff,xGA_diff,xpts_diff\n"
    "Bundesliga,2014,h,2.4135,0.6612,2.4,0.66,11,3,,,2.4,w,2014-08-22 18:30:00,1,0,0,3,1.7,Bayern Munich,0.4,0.6,0.6\n"
    "Bundesliga,2014,a,0.66,2.41,0.66,2.4,3,11,0,2,0.3,l,2014-08-22 18:30:00,0,0,1,0,-1.7,Wolfsburg,0.6,-0.4,0.3\n"
    "Bundesliga,2014,h,1.1021,1.3087,1.1,1.3,6,7,1,1,1.2,d,2014-08-23 13:30:00,0,1,0,1,-0.2,Hertha Berlin,0.1,0.3,0.2\n"
    "Bundesliga,2014,h,1.7254,0.8093,1.7,0.8,9,4,2,2,1.9,d,2014-08-23 13:30:00,0,1,0,1,0.9,Hoffenheim,0.3,0.2,0.9\n"
    "Bundesliga,2014,a,1.3087,1.1021,1.3,1.1,7,6,1,1,1.4,d,2014-08-23 13:30:00,0,1,0,1,0.2,Werder Bremen,0.3,0.1,0.4\n"
    "Bundesliga,2014,a,0.8093,1.7254,0.8,1.7,4,9,2,2,0.6,d,2014-08-23 13:30:00,0,1,0,1,-0.9,Augsburg,0.2,0.3,0.4\n"
    "EPL,2014,h,1.5,0.5,1.5,0.5,8,2,2,1,2.1,w,2014-08-23 13:30:00,1,0,0,3,1.0,Arsenal,0.5,0.5,0.9\n"
    "EPL,2014,a,0.5,1.5,0.5,1.5,2,8,1,2,0.5,l,2014-08-23 13:30:00,0,0,1,0,-1.0,Crystal Palace,0.5,0.5,0.5\n"
    "Bundesliga,2014,h,0.9,0.9,0.9,0.9,5,5,1,0,1.3,w,2014-08-24 15:30:00,1,0,0,3,0,Freiburg,0,0,0\n"
)
# A club's match log as FBref and worldfootballR export it: opponent column, all
# competitions, two clubs' logs in one file.
MATCH_LOG = (
    "Team,Date,Time,Comp,Round,Day,Venue,Result,GF,GA,Opponent,xG,xGA,Poss\n"
    "Schalke 04,2020-09-18,20:30,Bundesliga,Matchweek 1,Fri,Away,L,0,8,Bayern Munich,0.52,4.18,31\n"
    "Bayern Munich,2020-09-18,20:30,Bundesliga,Matchweek 1,Fri,Home,W,8,0,Schalke 04,4.2,0.5,69\n"
    "Bayern Munich,2020-09-24,21:00,UEFA Super Cup,Final,Thu,Neutral,W,2,1,Sevilla,1.9,1.1,58\n"
    "Bayern Munich,2020-09-27,15:30,Bundesliga,Matchweek 2,Sun,Away,L,1,4,Hoffenheim,1.8,2.6,63\n"
    "Bayern Munich,2020-10-15,20:45,DFB-Pokal,First round,Thu,Away,W,3,0,Düren,2.9,0.2,77\n"
    "Bayern Munich,2021-05-22,15:30,Bundesliga,Matchweek 34,Sat,Home,,,,Augsburg,,,\n"
    "Schalke 04,2020-09-26,15:30,Bundesliga,Matchweek 2,Sat,Home,L,1,3,Werder Bremen,0.9,1.7,52\n"
)


class LeagueFilterTest(unittest.TestCase):
    def test_labels(self):
        for label in ("Bundesliga", "GER-Bundesliga", "1. Bundesliga", "D1", "bl1", "Bundesliga 2020/21"):
            self.assertIs(csvsource.league_kind(label), True, label)
        for label in ("2. Bundesliga", "Bundesliga 2", "Frauen-Bundesliga", "Austrian Bundesliga",
                      "AUT-Bundesliga", "Österreichische Bundesliga", "EPL", "La_liga", "DFB-Pokal", "D2"):
            self.assertIs(csvsource.league_kind(label), False, label)
        for label in ("", "82"):       # nothing to go by: the row stays
            self.assertIsNone(csvsource.league_kind(label), label)

    def test_only_bundesliga_rows_of_a_file_with_several_leagues(self):
        report = {}
        rows = csvsource.parse_csv(
            "league,date,home_team,away_team,home_xg,away_xg\n"
            "GER-Bundesliga,2020-09-18,Bayern Munich,Schalke 04,4.17,0.47\n"
            "ENG-Premier League,2020-09-12,Fulham,Arsenal,0.12,1.9\n"
            "GER-Bundesliga,2020-09-19,Werder Bremen,Hertha BSC,0.81,1.62\n", report=report)
        self.assertEqual([r.home_name for r in rows], ["Bayern Munich", "Werder Bremen"])
        self.assertEqual(report["other_leagues"], {"ENG-Premier League": 1})

    def test_no_bundesliga_row_is_an_error_that_names_the_way_out(self):
        text = "Div,Date,HomeTeam,AwayTeam,xG_home,xG_away\nE0,12/09/2020,Fulham,Arsenal,0.12,1.9\n"
        with self.assertRaises(RuntimeError) as cm:
            csvsource.parse_csv(text)
        self.assertIn("Spalte „Div“: E0", str(cm.exception))
        self.assertIn("--map league=-", str(cm.exception))
        rows = csvsource.parse_csv(text, mapping=csvsource.parse_mapping("league=-"))
        self.assertEqual(len(rows), 1)

    def test_the_competition_of_the_game_beats_the_league_of_the_season(self):
        col = csvsource.columns(["League", "Date", "Comp", "Home", "Away", "xG_home", "xG_away"])
        self.assertEqual(col["league"], 2)


class PerTeamTest(unittest.TestCase):
    def test_understat_team_history_is_paired_into_games(self):
        report = {}
        rows = csvsource.parse_csv(PER_GAME, source="understat-team", report=report)
        got = {(r.kickoff, r.home_name, r.away_name, r.xg_home, r.xg_away, r.goals_home, r.goals_away)
               for r in rows}
        self.assertEqual(got, {
            ("2014-08-22 18:30:00", "Bayern Munich", "Wolfsburg", 2.4135, 0.66, 2, 0),   # goals from Wolfsburg's row
            ("2014-08-23 13:30:00", "Hertha Berlin", "Werder Bremen", 1.1021, 1.3087, 1, 1),
            ("2014-08-23 13:30:00", "Hoffenheim", "Augsburg", 1.7254, 0.8093, 2, 2),
        })
        self.assertTrue(all(r.is_result and r.season == 2014 and r.id.startswith("understat-team:")
                            for r in rows))
        self.assertEqual(report, {"layout": "team", "other_leagues": {"EPL": 2}, "unpaired": 1})

    def test_mirrored_values_decide_only_together_with_the_goals(self):
        # Games at the same time with the same xG: only the goals tell them apart, at
        # 13:30 the home side's goals, at 15:30 the away side's.
        text = ("h_a,xG,xGA,scored,missed,date,team\n"
                "h,1.0,1.0,2,1,2015-09-12 13:30:00,Mainz 05\n"
                "h,1.0,1.0,1,1,2015-09-12 13:30:00,Hamburger SV\n"
                "a,1.0,1.0,1,1,2015-09-12 13:30:00,Köln\n"
                "a,1.0,1.0,1,2,2015-09-12 13:30:00,Hannover 96\n"
                "h,0.8,0.8,1,2,2015-09-12 15:30:00,Schalke 04\n"
                "h,0.8,0.8,1,1,2015-09-12 15:30:00,Augsburg\n"
                "a,0.8,0.8,1,1,2015-09-12 15:30:00,Ingolstadt\n"
                "a,0.8,0.8,2,1,2015-09-12 15:30:00,Darmstadt\n")
        rows = csvsource.parse_csv(text)
        self.assertEqual({(r.home_name, r.away_name, r.goals_home, r.goals_away) for r in rows}, {
            ("Mainz 05", "Hannover 96", 2, 1), ("Hamburger SV", "Köln", 1, 1),
            ("Schalke 04", "Darmstadt", 1, 2), ("Augsburg", "Ingolstadt", 1, 1)})
        report = {}     # without goals nothing can be told apart: no guessing
        rows = csvsource.parse_csv("\n".join(",".join(line.split(",")[:3] + line.split(",")[5:])
                                             for line in text.splitlines()), report=report)
        self.assertEqual((rows, report["unpaired"]), ([], 8))
        report = {}     # a lone home row that also fits the away row of another game
        rows = csvsource.parse_csv("h_a,xG,xGA,date,team\n"
                                   "h,1.2,0.4,2015-09-12 13:30:00,Mainz 05\n"
                                   "h,1.2,0.4,2015-09-12 13:30:00,Hamburger SV\n"
                                   "a,0.4,1.2,2015-09-12 13:30:00,Köln\n", report=report)
        self.assertEqual((rows, report["unpaired"]), ([], 3))

    def test_a_full_season_survives_the_trip_through_per_club_rows(self):
        clubs = synthetic.memberships(2014)[2014]
        games = synthetic.season_rows(2014, clubs, random.Random(11))
        lines = []
        for g in games:
            lines.append(f"h,{g.xg_home},{g.xg_away},{g.goals_home},{g.goals_away},{g.kickoff},{g.home_name}")
            lines.append(f"a,{g.xg_away},{g.xg_home},{g.goals_away},{g.goals_home},{g.kickoff},{g.away_name}")
        lines += lines[:7]                       # rows that are in the file twice
        random.Random(5).shuffle(lines)
        report = {}
        rows = csvsource.parse_csv("h_a,xG,xGA,scored,missed,date,team\n" + "\n".join(lines), report=report)
        key = lambda r: (r.kickoff, r.home_name, r.away_name, r.xg_home, r.xg_away, r.goals_home, r.goals_away)
        self.assertNotIn("unpaired", report)
        self.assertEqual(sorted(map(key, rows)), sorted(map(key, games)))

    def test_match_log_with_opponents(self):
        report = {}
        rows = csvsource.parse_csv(MATCH_LOG, report=report)
        got = sorted((r.kickoff, r.home_name, r.away_name, r.xg_home, r.xg_away, r.goals_home, r.goals_away)
                     for r in rows)
        self.assertEqual(got, [
            ("2020-09-18 20:30:00", "Bayern Munich", "Schalke 04", 4.2, 0.5, 8, 0),   # both logs: Bayern's row
            ("2020-09-26 15:30:00", "Schalke 04", "Werder Bremen", 0.9, 1.7, 1, 3),
            ("2020-09-27 15:30:00", "Hoffenheim", "Bayern Munich", 2.6, 1.8, 4, 1),
        ])
        self.assertEqual(report["other_leagues"], {"UEFA Super Cup": 1, "DFB-Pokal": 1})
        self.assertEqual(report["no_xg"], 1)          # the game still to come

    def test_missing_per_club_columns_are_named_too(self):
        with self.assertRaises(RuntimeError) as cm:
            csvsource.parse_csv("date,team,xG\n2020-09-18,Bayern Munich,4.2\n")
        self.assertIn("h_a (oder Venue), xG und xGA", str(cm.exception))


class SameMatchTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)

    def tearDown(self):
        self.conn.close()

    def row(self, ident, xg_home, kickoff="2020-09-18 18:30:00", source="understat"):
        return MatchRow(id=ident, season=2020, kickoff=kickoff, home_name="Bayern Munich",
                        away_name="Schalke 04", is_result=True, xg_home=xg_home, xg_away=0.47,
                        goals_home=8, goals_away=0, source=source)

    def test_other_source_replaces_the_row_instead_of_adding_one(self):
        store_matches(self.conn, [self.row("us:14090", 4.17)])
        stats = store_matches(self.conn, [self.row("csv:1a2b", 3.9, "2020-09-18 20:30:00", "csv")])
        self.assertEqual((stats["inserted"], stats["updated"], stats["same_match"]), (0, 1, 1))
        rows = self.conn.execute("SELECT id, xg_home, source FROM matches").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("us:14090", 3.9, "csv")])

    def test_same_values_from_another_source_change_nothing(self):
        store_matches(self.conn, [self.row("us:14090", 4.17)])
        stats = store_matches(self.conn, [self.row("csv:1a2b", 4.17)])
        self.assertEqual((stats["unchanged"], stats["same_match"]), (1, 1))

    def test_what_the_other_source_lacks_is_kept(self):
        store_matches(self.conn, [self.row("us:14090", 4.17)])
        fixture = MatchRow(id="csv:f", season=2020, kickoff="2020-09-20 15:30:00", home_name="Bayern Munich",
                           away_name="Schalke 04", is_result=False, xg_home=None, xg_away=None,
                           goals_home=None, goals_away=None, source="csv")
        self.assertEqual(store_matches(self.conn, [fixture])["unchanged"], 1)
        no_goals = MatchRow(**{**fixture.__dict__, "is_result": True, "xg_home": 3.9, "xg_away": 0.6})
        store_matches(self.conn, [no_goals])
        row = self.conn.execute("SELECT is_result, xg_home, xg_away, goals_home, goals_away FROM matches").fetchone()
        self.assertEqual(tuple(row), (1, 3.9, 0.6, 8, 0))

    def test_return_match_is_another_match(self):
        store_matches(self.conn, [self.row("us:14090", 4.17)])
        back = MatchRow(id="csv:9", season=2020, kickoff="2021-01-24 15:30:00", home_name="Schalke 04",
                        away_name="Bayern Munich", is_result=True, xg_home=0.8, xg_away=2.5,
                        goals_home=0, goals_away=4, source="csv")
        self.assertEqual(store_matches(self.conn, [back])["inserted"], 1)


class DuplicateWarningTest(unittest.TestCase):
    def test_engine_warns_when_a_pairing_is_stored_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = synthetic.build_db(os.path.join(tmp, "t.sqlite"), last_season=2015, unplayed_last=0)
            try:
                first = conn.execute("SELECT * FROM matches WHERE season = 2015 ORDER BY kickoff, id").fetchone()
                values = dict(first)
                values["id"] = "csv:doppelt"
                conn.execute(f"INSERT INTO matches({', '.join(values)}) VALUES({', '.join('?' * len(values))})",
                             tuple(values.values()))
                conn.commit()
                with contextlib.redirect_stdout(io.StringIO()):
                    result = engine.compute(conn)
            finally:
                conn.close()
        doubled = [w for w in result["warnings"] if "mehrfach" in w]
        self.assertEqual(len(doubled), 1)
        self.assertIn("Saison 2015/16: 1 Paarung(en)", doubled[0])


class ImportCommandTest(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_import_reports_skipped_lines_and_unknown_clubs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, dbfile = os.path.join(tmp, "archiv.csv"), os.path.join(tmp, "x.sqlite")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("date,home_team,away_team,home_xg,away_xg\n"
                         "2020-09-18,Bayern Munich,Schalke 04,4.17,0.47\n"
                         "??,Bayern Munich,Werder Bremen,1,1\n"
                         "2020-09-19,FC Phantasia,Schalke 04,1,1\n")
            code, out, err = self.run_cli("--db", dbfile, "import-csv", path, "--no-compute")
            self.assertEqual(code, 0)
            self.assertIn("CSV-Import: 2 neu", out)
            self.assertIn("FC Phantasia", out)
            self.assertIn("1 Zeile(n) ohne lesbares Datum oder Verein übersprungen (Zeile 3)", err)

            code, out, err = self.run_cli("--db", dbfile, "import-csv", path, "--no-compute")
            self.assertIn("2 unverändert", out)

    def test_several_files_and_a_link_in_one_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, dbfile = os.path.join(tmp, "eigene.csv"), os.path.join(tmp, "x.sqlite")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("Datum;Heim;Gast;xG Heim;xG Gast\n03.10.2020;Werder Bremen;Arminia Bielefeld;1,4;0,8\n")
            with mock.patch.object(xhttp, "Client", lambda: direct_client(sleep=lambda s: None)):
                code, out, err = self.run_cli("--db", dbfile, "import-csv", path,
                                              BASE + "/bundesliga_2020_fixtures.csv", "--no-compute")
            self.assertEqual(code, 0, err)
            self.assertIn("eigene.csv: 1 Spiel, 1 mit xG", out)
            self.assertIn("bundesliga_2020_fixtures.csv: 2 Spiele, 2 mit xG", out)
            self.assertIn("CSV-Import: 3 neu", out)

    def test_per_club_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, dbfile = os.path.join(tmp, "understat_per_game.csv"), os.path.join(tmp, "x.sqlite")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(PER_GAME)
            code, out, err = self.run_cli("--db", dbfile, "import-csv", path, "--no-compute")
            self.assertEqual(code, 0, err)
            self.assertIn("understat_per_game.csv: eine Zeile je Verein und Spiel – 3 Spiele daraus gebildet", out)
            self.assertIn("CSV-Import: 3 neu", out)
            self.assertIn("2 Zeile(n) anderer Wettbewerbe übersprungen (EPL)", err)
            self.assertIn("1 Zeile(n) ohne eindeutige Gegenseite übersprungen", err)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(MATCH_LOG)
            code, out, err = self.run_cli("--db", dbfile, "import-csv", path, "--no-compute")
            self.assertEqual(code, 0, err)
            self.assertIn("1 Zeile(n) ohne xG übersprungen", err)
            self.assertIn("CSV-Import: 3 neu", out)

    def test_wrong_or_empty_file_is_an_error_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            dbfile = os.path.join(tmp, "x.sqlite")
            empty = os.path.join(tmp, "leer.csv")
            with open(empty, "w", encoding="utf-8") as fh:
                fh.write("date,home,away,xg_home,xg_away\n")
            for path, text in ((empty, "Keine Spiele"), (os.path.join(tmp, "fehlt.csv"), "nicht lesbar")):
                code, _, err = self.run_cli("--db", dbfile, "import-csv", path)
                self.assertEqual(code, 2)
                self.assertIn(text, err)
                self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
