"""Integrity of the curated promotions file: every entry must chain from the real
2014/15 line-up to the real line-ups of later seasons."""

import json
import unittest

from xgelo import teams

from .synthetic import ROOT, SEASON_2014

LINEUP_2025 = {
    "bayern-muenchen", "bayer-leverkusen", "eintracht-frankfurt", "borussia-dortmund",
    "sc-freiburg", "mainz-05", "rb-leipzig", "werder-bremen", "vfb-stuttgart",
    "borussia-moenchengladbach", "vfl-wolfsburg", "fc-augsburg", "union-berlin", "st-pauli",
    "tsg-hoffenheim", "fc-heidenheim", "fc-koeln", "hamburger-sv"}
LINEUP_2026 = (LINEUP_2025 - {"vfl-wolfsburg", "fc-heidenheim", "st-pauli"}
               | {"schalke-04", "sv-elversberg", "sc-paderborn"})


def load() -> dict[int, dict]:
    raw = json.loads((ROOT / "data/promotions.json").read_text(encoding="utf-8"))
    return {int(k): v for k, v in raw.items() if not k.startswith("_")}


class PromotionsFileTest(unittest.TestCase):
    def test_entries_are_well_formed(self):
        for season, entry in load().items():
            with self.subTest(season=season):
                rel, prom = entry["relegated"], entry["promoted"]
                for key, _pos in rel + prom:
                    self.assertIn(key, teams.CLUBS)
                # 2 direct relegations, a third club when the 16th loses the play-off
                self.assertIn(len(rel), (2, 3))
                self.assertEqual(len(rel), len(prom))
                self.assertEqual(sorted(p for _, p in rel), list(range(19 - len(rel), 19)))
                self.assertEqual(sorted(p for _, p in prom), list(range(1, len(prom) + 1)))

    def test_chain_reproduces_real_lineups(self):
        members = set(SEASON_2014)
        self.assertEqual(len(members), 18)
        lineups = {}
        for season, entry in sorted(load().items()):
            down = {k for k, _ in entry["relegated"]}
            up = {k for k, _ in entry["promoted"]}
            with self.subTest(season=season):
                self.assertLessEqual(down, members, "relegated club was not in the league")
                self.assertFalse(up & members, "promoted club was already in the league")
            members = (members - down) | up
            self.assertEqual(len(members), 18)
            lineups[season] = set(members)
        self.assertEqual(lineups[2025], LINEUP_2025)
        self.assertEqual(lineups[2026], LINEUP_2026)


if __name__ == "__main__":
    unittest.main()
