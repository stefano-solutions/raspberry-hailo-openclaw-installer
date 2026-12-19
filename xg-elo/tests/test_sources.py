import json
import unittest

from xgelo import teams
from xgelo.sources import csvsource, season_of, understat

# Same record shape as Understat's getLeagueData "dates" list (values invented).
RAW = [
    {"id": "14001", "isResult": True,
     "h": {"id": "117", "title": "Bayern Munich", "short_title": "BAY"},
     "a": {"id": "129", "title": "Schalke 04", "short_title": "S04"},
     "goals": {"h": "8", "a": "0"}, "xG": {"h": "4.17083", "a": "0.474843"},
     "datetime": "2020-09-18 18:30:00", "forecast": {"w": "0.9612", "d": "0.0301", "l": "0.0087"}},
    {"id": "14002", "isResult": False,
     "h": {"id": "130", "title": "FC Cologne", "short_title": "FCK"},
     "a": {"id": "131", "title": "Hoffenheim", "short_title": "HOF"},
     "goals": {"h": None, "a": None}, "xG": {"h": None, "a": None},
     "datetime": "2020-09-19 13:30:00"},
]


class UnderstatTest(unittest.TestCase):
    def test_parse_matches(self):
        rows = understat.parse_matches(RAW, 2020)
        self.assertEqual(len(rows), 2)
        a, b = rows
        self.assertEqual((a.id, a.season, a.kickoff), ("us:14001", 2020, "2020-09-18 18:30:00"))
        self.assertTrue(a.is_result)
        self.assertAlmostEqual(a.xg_home, 4.17083)
        self.assertEqual((a.goals_home, a.goals_away), (8, 0))
        self.assertFalse(b.is_result)
        self.assertIsNone(b.xg_home)
        self.assertIsNone(b.goals_home)

    def test_result_without_xg_is_not_a_result(self):
        raw = [dict(RAW[0], xG={"h": None, "a": "1.2"})]
        self.assertFalse(understat.parse_matches(raw, 2020)[0].is_result)

    def test_embedded_page_fallback(self):
        text = json.dumps(RAW)
        escaped = "".join(c if c.isalnum() else f"\\x{ord(c):02X}" for c in text)
        page = f"<script>var datesData = JSON.parse('{escaped}');</script>"
        self.assertEqual(understat.parse_embedded_dates(page), RAW)

    def test_missing_data_raises(self):
        with self.assertRaises(RuntimeError):
            understat.parse_embedded_dates("<html>nothing here</html>")

    def test_unexpected_shape_raises_runtime_error(self):
        # RuntimeError: the update logs the season as failed, probe ends without a traceback
        for raw in ({"dates": RAW}, ["14001"], None):
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                understat.parse_matches(raw, 2020)


class ProbeCommandTest(unittest.TestCase):
    def run_probe(self, raw):
        import contextlib
        import io
        from unittest import mock
        from xgelo import __main__ as cli
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(understat, "fetch_season", return_value=raw), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["probe", "--season", "2020"])
        return code, out.getvalue(), err.getvalue()

    def test_probe_ok(self):
        code, out, _ = self.run_probe(RAW)
        self.assertEqual(code, 0)
        self.assertIn("2 Spiele, 1 mit xG, 1 offen, 4 Vereine", out)
        self.assertIn("FC Cologne", out)

    def test_probe_reports_unknown_names(self):
        raw = [dict(RAW[0], h={"id": "1", "title": "Phantasie FC", "short_title": "PHA"})]
        code, out, err = self.run_probe(raw)
        self.assertEqual(code, 1)
        self.assertIn("UNBEKANNT", out)
        self.assertIn("Phantasie FC", err)

    def test_probe_empty_season(self):
        code, _, err = self.run_probe([])
        self.assertEqual(code, 2)
        self.assertIn("keine Spiele", err)


class CsvTest(unittest.TestCase):
    def test_semicolon_and_decimal_comma(self):
        text = ("date;home;away;xg_home;xg_away;goals_home;goals_away\n"
                "2021-02-20;Bayern Munich;Eintracht Frankfurt;2,10;1,05;1;2\n"
                "2021-02-21;FC Köln;Hertha BSC;;;;\n")
        rows = csvsource.parse_csv(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].season, 2020)
        self.assertAlmostEqual(rows[0].xg_home, 2.10)
        self.assertEqual(rows[0].goals_away, 2)
        self.assertTrue(rows[0].is_result)
        self.assertFalse(rows[1].is_result)
        self.assertNotEqual(rows[0].id, rows[1].id)

    def test_comma_separated_with_id(self):
        rows = csvsource.parse_csv("kickoff,home,away,xg_home,xg_away,id\n"
                                   "2024-08-23 20:30:00,Gladbach,Leverkusen,0.9,1.7,abc\n", source="fbref")
        self.assertEqual(rows[0].id, "fbref:abc")
        self.assertEqual(rows[0].kickoff, "2024-08-23 20:30:00")
        self.assertEqual(rows[0].source, "fbref")

    def test_exported_ids_sources_and_fixtures_are_kept(self):
        rows = csvsource.parse_csv("id,kickoff,home,away,is_result,xg_home,xg_away,source\n"
                                   "us:14001,2020-09-18 18:30:00,Bayern Munich,Schalke 04,1,4.17083,0.474843,understat\n"
                                   "us:14002,2020-09-19 13:30:00,FC Köln,Hoffenheim,0,0.5,0.7,understat\n")
        self.assertEqual([r.id for r in rows], ["us:14001", "us:14002"])   # no "csv:" in front
        self.assertEqual({r.source for r in rows}, {"understat"})
        self.assertEqual([r.is_result for r in rows], [True, False])


class SeasonTest(unittest.TestCase):
    def test_season_of(self):
        self.assertEqual(season_of("2021-03-01 15:30:00"), 2020)
        self.assertEqual(season_of("2021-07-01"), 2021)
        self.assertEqual(season_of("2020-06-30"), 2019)


class TeamNameTest(unittest.TestCase):
    UNDERSTAT = {
        "Bayern Munich": "bayern-muenchen", "Borussia Dortmund": "borussia-dortmund",
        "RasenBallsport Leipzig": "rb-leipzig", "Bayer Leverkusen": "bayer-leverkusen",
        "Borussia M.Gladbach": "borussia-moenchengladbach", "Wolfsburg": "vfl-wolfsburg",
        "Eintracht Frankfurt": "eintracht-frankfurt", "Hertha Berlin": "hertha-bsc",
        "Werder Bremen": "werder-bremen", "Schalke 04": "schalke-04", "FC Cologne": "fc-koeln",
        "Hoffenheim": "tsg-hoffenheim", "Mainz 05": "mainz-05", "Freiburg": "sc-freiburg",
        "Augsburg": "fc-augsburg", "Union Berlin": "union-berlin", "Arminia Bielefeld": "arminia-bielefeld",
        "VfB Stuttgart": "vfb-stuttgart", "Fortuna Duesseldorf": "fortuna-duesseldorf",
        "Paderborn": "sc-paderborn", "Bochum": "vfl-bochum", "Greuther Fuerth": "greuther-fuerth",
        "Darmstadt": "darmstadt-98", "FC Heidenheim": "fc-heidenheim", "St. Pauli": "st-pauli",
        "Holstein Kiel": "holstein-kiel", "Hamburger SV": "hamburger-sv", "Hannover 96": "hannover-96",
        "Nuernberg": "fc-nuernberg", "Ingolstadt": "fc-ingolstadt",
    }
    GERMAN = {"1. FC Köln": "fc-koeln", "Borussia Mönchengladbach": "borussia-moenchengladbach",
              "FC Bayern München": "bayern-muenchen", "1. FC Union Berlin": "union-berlin",
              "SpVgg Greuther Fürth": "greuther-fuerth", "SV 07 Elversberg": "sv-elversberg",
              "1. FC Nürnberg": "fc-nuernberg", "TSG 1899 Hoffenheim": "tsg-hoffenheim",
              "Fortuna Düsseldorf": "fortuna-duesseldorf", "SC Preußen Münster": "preussen-muenster"}

    def test_understat_names(self):
        for name, key in self.UNDERSTAT.items():
            got = teams.resolve(name)
            self.assertEqual(got[0], key, name)
            self.assertTrue(got[3], name)

    def test_german_names(self):
        for name, key in self.GERMAN.items():
            self.assertEqual(teams.resolve(name)[0], key, name)

    def test_unknown_name_falls_back_to_slug(self):
        key, display, _short, known = teams.resolve("Tus Unbekannt 09")
        self.assertFalse(known)
        self.assertEqual(display, "Tus Unbekannt 09")
        self.assertRegex(key, r"^[a-z0-9-]+$")


if __name__ == "__main__":
    unittest.main()
