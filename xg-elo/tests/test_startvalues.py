"""Start ratings of the first season from the real table of the season before."""

import unittest
from unittest import mock

from xgelo import config, startvalues

TABLES = {"2013": {
    "bl1": [[1, "FC Bayern München", 94, 23, 34], [2, "Borussia Dortmund", 80, 38, 34],
            [3, "Hamburger SV", 51, 75, 34], [4, "1. FC Nürnberg", 37, 70, 34]],
    "bl2": [[1, "1. FC Köln", 53, 20, 34], [2, "SC Paderborn 07", 63, 48, 34]],
}}
CLUBS = {"bayern-muenchen", "borussia-dortmund", "hamburger-sv", "fc-koeln"}


class StartValuesTest(unittest.TestCase):
    def test_goal_difference_per_game_sets_the_start(self):
        start, notes = startvalues.start_ratings(2014, CLUBS, TABLES)
        self.assertEqual(set(start), CLUBS)
        self.assertAlmostEqual(sum(start.values()) / len(start), config.START_ELO)      # centred on 1700
        self.assertAlmostEqual(start["bayern-muenchen"] - start["borussia-dortmund"],
                               config.START_PER_GOAL * (71 - 42) / 34)
        self.assertIn("Platz 1, Tordifferenz +71", notes["bayern-muenchen"])

    def test_promoted_club_takes_the_relegated_value(self):
        start, notes = startvalues.start_ratings(2014, CLUBS, TABLES)
        # Nürnberg went down, Köln came up: Köln starts where Nürnberg would have
        others = {k: v for k, v in start.items() if k != "fc-koeln"}
        self.assertLess(start["fc-koeln"], min(others.values()))
        self.assertIn("1. FC Nürnberg", notes["fc-koeln"])

    def test_without_a_table_everybody_starts_level(self):
        self.assertEqual(startvalues.start_ratings(2015, CLUBS, TABLES), ({}, {}))
        with mock.patch.object(config, "START_FROM_TABLE", False):
            self.assertEqual(startvalues.start_ratings(2014, CLUBS, TABLES), ({}, {}))

    def test_bundled_table(self):
        tables = startvalues.load()
        self.assertEqual(len(tables["2013"]["bl1"]), 18)
        self.assertEqual(tables["2013"]["bl1"][0][1], "FC Bayern München")


if __name__ == "__main__":
    unittest.main()
