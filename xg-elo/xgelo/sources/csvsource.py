"""CSV import for any other xG source (FBref/Opta, FotMob, own tables).

Required columns: date (or kickoff), home, away, xg_home, xg_away.
Optional: season, goals_home, goals_away, id, is_result, source. Delimiter ',' or
';', decimal comma accepted. Example:
    date,home,away,xg_home,xg_away
    2020-09-18,Bayern Munich,Schalke 04,4.17,0.47
An id that already carries a source prefix ("us:14090", as written by
`xgelo export`) is kept as it is, so an exported file imports onto the same rows.
"""

import csv
import hashlib
import io

from . import MatchRow, season_of


def _float(v):
    v = (v or "").strip().replace(",", ".")
    return float(v) if v else None


def _int(v):
    v = (v or "").strip()
    return int(float(v)) if v else None


def parse_csv(text: str, source: str = "csv") -> list[MatchRow]:
    sample = text[:2048]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    rows = []
    for rec in reader:
        rec = {k.strip().lower(): (v or "").strip() for k, v in rec.items() if k}
        kickoff = rec.get("kickoff") or rec.get("date") or ""
        if len(kickoff) == 10:
            kickoff += " 15:30:00"
        if len(kickoff) < 10 or not rec.get("home") or not rec.get("away"):
            continue
        xg_h, xg_a = _float(rec.get("xg_home")), _float(rec.get("xg_away"))
        season = _int(rec.get("season")) or season_of(kickoff)
        ident = rec.get("id") or hashlib.sha1(
            f"{kickoff[:10]}|{rec['home']}|{rec['away']}".encode()).hexdigest()[:16]
        flag = rec.get("is_result", "").lower()
        rows.append(MatchRow(
            id=ident if ":" in ident else f"{source}:{ident}", season=season, kickoff=kickoff[:19],
            home_name=rec["home"], away_name=rec["away"],
            is_result=xg_h is not None and xg_a is not None and flag not in ("0", "false", "nein", "no"),
            xg_home=xg_h, xg_away=xg_a,
            goals_home=_int(rec.get("goals_home")), goals_away=_int(rec.get("goals_away")),
            source=rec.get("source") or source,
        ))
    return rows
