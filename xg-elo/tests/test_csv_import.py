"""CSV import from other tools' layouts, and one match from two sources counted once."""

import contextlib
import io
import os
import tempfile
import unittest

from xgelo import __main__ as cli, db, engine
from xgelo.sources import MatchRow, csvsource, store_matches
from tests import synthetic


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
