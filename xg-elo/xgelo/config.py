"""Model constants and runtime settings.

The rating constants follow the published ClubElo system (clubelo.com/System):
  - expected result     E = 1 / (10^(-dr/400) + 1), dr = Elo difference incl. HFA
  - rating change       dElo_1X2 = (R - E) * k, k = 20
  - margin of victory   dElo = dElo_1goal * sqrt(margin), dElo_1goal normalised so
                        that the expected exchange equals dElo_1X2
  - home field adv.     HFA += sum(dElo) * 0.075, once per day
  - tilt                new = 0.98 * old + 0.02 * goals / opp_tilt / exp_goals
  - match odds          result histogram for the Elo difference

Everything that is NOT published by ClubElo (start values, smoothing of the
histogram, the closed-league promotion rule) is marked as a project decision.
"""

import os
from pathlib import Path

# --- ClubElo constants -------------------------------------------------------
K_FACTOR = 20.0
ELO_SCALE = 400.0
HFA_UPDATE_RATE = 0.075
TILT_START = 1.0
TILT_KEEP = 0.98
TILT_LEARN = 0.02

# --- Project decisions (documented on /system) -------------------------------
# Closed league: every club of the first season starts here. Only differences
# matter for predictions; 1700 keeps the numbers on a familiar ClubElo-like scale.
START_ELO = float(os.environ.get("XGELO_START_ELO", "1700"))
# ClubElo's current Bundesliga HFA sits in the 40s; the daily update takes over.
HFA_START = float(os.environ.get("XGELO_HFA_START", "50"))

# Understat covers the Bundesliga from 2014/15. The seasons before 2020 act as
# burn-in so that ratings are already settled when the period of interest starts.
FIRST_SEASON = int(os.environ.get("XGELO_FIRST_SEASON", "2014"))
UNDERSTAT_FIRST_SEASON = 2014   # nothing earlier is fetched or expected
DISPLAY_FROM_SEASON = int(os.environ.get("XGELO_DISPLAY_FROM", "2016"))
# Start values of the first season from the real table of the season before
# (data/start_tables.json, see startvalues.py); 0 = every club starts at START_ELO.
START_FROM_TABLE = os.environ.get("XGELO_START_TABLE", "1") != "0"
START_PER_GOAL = float(os.environ.get("XGELO_START_PER_GOAL", "150"))

# Kicktipp rule (exact result, right goal difference, right tendency) for /kicktipp.
KICKTIPP_POINTS = tuple(int(x) for x in os.environ.get("XGELO_KICKTIPP", "4,3,2").split(","))[:3]

# Rounded xG goals above this value are folded into it for the histogram.
GOAL_CAP = 6
# Display buckets: 0, 1, 2, 3 and "X" (= 4 or more) per team: the 5x5 grid.
BUCKET_LABELS = ("0", "1", "2", "3", "X")
BUCKET_TOP = len(BUCKET_LABELS) - 1      # goals at or above this fall into "X"

# Result histogram over the Elo difference (local-linear Gaussian kernel, adaptive width).
HIST_GRID_MIN = -1000
HIST_GRID_MAX = 1000
HIST_GRID_STEP = 10
HIST_BANDWIDTH = 50.0
HIST_MIN_EFFECTIVE_N = 300.0
HIST_PRIOR_WEIGHT = 5.0
# Elo differences whose plain kernel window (HIST_BANDWIDTH) holds fewer games than this
# are outside the data: the histogram at the edge of the supported range is used there.
HIST_SUPPORT_N = 50.0

# Ratings and histogram depend on each other; iterate until stable.
FIT_MAX_ITER = 6
FIT_TOLERANCE = 0.25

# How promoted clubs inherit ratings: "best_to_best" pairs the best-placed
# promoted club with the best-placed relegated club, and so on.
INHERIT_ORDER = os.environ.get("XGELO_INHERIT_ORDER", "best_to_best")

# --- Runtime -----------------------------------------------------------------
DATA_DIR = Path(os.environ.get("XGELO_DATA_DIR", Path.home() / ".local/share/xgelo"))
DB_PATH = Path(os.environ.get("XGELO_DB", DATA_DIR / "xgelo.sqlite"))
PACKAGE_DATA = Path(__file__).resolve().parent.parent / "data"
PROMOTIONS_FILE = PACKAGE_DATA / "promotions.json"
START_TABLES_FILE = PACKAGE_DATA / "start_tables.json"
PROMOTIONS_LOCAL_FILE = DATA_DIR / "promotions.local.json"
BACKUP_DIR = Path(os.environ.get("XGELO_BACKUP_DIR", DATA_DIR / "backups"))
BACKUP_KEEP = int(os.environ.get("XGELO_BACKUP_KEEP", "14"))   # daily snapshots

# Freshness check: a match counts as overdue when it kicked off this long ago and
# still has no xG; updates count as stuck when such matches exist and the last
# successful import is older than STALE_IMPORT_HOURS (the timer runs twice a day).
OVERDUE_HOURS = 36
STALE_IMPORT_HOURS = 36

HOST = os.environ.get("XGELO_HOST", "0.0.0.0")
PORT = int(os.environ.get("XGELO_PORT", "8780"))

USER_AGENT = "Mozilla/5.0 (compatible; xgelo/1.0)"
HTTP_TIMEOUT = 30

# Free fallbacks while understat.com does not answer: archived copies of Understat in
# the Internet Archive (web.archive.org), and the Bundesliga fixture list with real
# results from OpenLigaDB for the running season. "0" switches either off.
USE_WAYBACK = os.environ.get("XGELO_WAYBACK", "1") != "0"
USE_OPENLIGADB_FIXTURES = os.environ.get("XGELO_OPENLIGADB", "1") != "0"
USE_XGSCORE = os.environ.get("XGELO_XGSCORE", "1") != "0"
USE_XGTABLES = os.environ.get("XGELO_XGTABLES", "1") != "0"
# bookmaker odds for /kicktipp (sources/odds.py); a free key of the-odds-api.com adds a second source
USE_ODDS = os.environ.get("XGELO_ODDS", "1") != "0"
ODDS_API_KEY = os.environ.get("XGELO_ODDS_API_KEY", "").strip()
# the reading used for the market tip: closest to this many hours before kickoff, 0 = the latest
ODDS_HOURS_BEFORE = float(os.environ.get("XGELO_ODDS_HOURS_BEFORE", "0"))
# `xgelo quoten` (every 5 minutes) reads the odds once, this many minutes before every kickoff
ODDS_LEAD_MINUTES = float(os.environ.get("XGELO_ODDS_LEAD", "60"))
ODDS_MIN_CREDITS = 50          # no such extra readings below this rest of the monthly credits
