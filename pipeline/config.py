"""Firebase and NFL team configuration for FantasyNicknames pipeline."""
from __future__ import annotations

import os
from pathlib import Path
from dataclasses import dataclass
from typing import Dict, Optional

import firebase_admin
from firebase_admin import credentials, firestore

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
PIPELINE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PIPELINE_DIR.parent
SERVICE_ACCOUNT_KEY = PIPELINE_DIR / ".secrets" / "serviceAccountKey.json"
BACKUPS_DIR = PIPELINE_DIR / ".backups"
CACHE_DIR = PIPELINE_DIR / ".cache"

RTDB_URL = "https://fantasy-nicknames-default-rtdb.firebaseio.com"

# Ensure dirs exist
BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Firebase initialisation (singleton)
# ---------------------------------------------------------------------------
_app: Optional[firebase_admin.App] = None


def get_firebase_app() -> firebase_admin.App:
    """Return the default Firebase app, initialising it on first call."""
    global _app
    if _app is None:
        cred = credentials.Certificate(str(SERVICE_ACCOUNT_KEY))
        _app = firebase_admin.initialize_app(cred, {
            "databaseURL": RTDB_URL,
        })
    return _app


def get_firestore_client() -> firestore.firestore.Client:
    """Return a Firestore client, initialising the app if needed."""
    get_firebase_app()
    return firestore.client()


# ---------------------------------------------------------------------------
# NFL team canonical lookup
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TeamInfo:
    city: str
    name: str
    logo_key: str    # for /logos/{logoKey}-min.webp
    css_class: str   # for SCSS team-color classes


# fmt: off
NFL_TEAMS: Dict[str, TeamInfo] = {
    # AFC North
    "BAL": TeamInfo("Baltimore",    "Ravens",      "ravens",       "ravens"),
    "CIN": TeamInfo("Cincinnati",   "Bengals",     "bengals",      "bengals"),
    "CLE": TeamInfo("Cleveland",    "Browns",      "browns",       "browns"),
    "PIT": TeamInfo("Pittsburgh",   "Steelers",    "steelers",     "steelers"),
    # AFC East
    "BUF": TeamInfo("Buffalo",      "Bills",       "bills",        "bills"),
    "MIA": TeamInfo("Miami",        "Dolphins",    "dolphins",     "dolphins"),
    "NE":  TeamInfo("New England",  "Patriots",    "patriots",     "patriots"),
    "NYJ": TeamInfo("New York",     "Jets",        "jets",         "jets"),
    # AFC South
    "HOU": TeamInfo("Houston",      "Texans",      "texans",       "texans"),
    "IND": TeamInfo("Indianapolis", "Colts",       "colts",        "colts"),
    "JAX": TeamInfo("Jacksonville", "Jaguars",     "jaguars",      "jaguars"),
    "TEN": TeamInfo("Tennessee",    "Titans",      "titans",       "titans"),
    # AFC West
    "DEN": TeamInfo("Denver",       "Broncos",     "broncos",      "broncos"),
    "KC":  TeamInfo("Kansas City",  "Chiefs",      "chiefs",       "chiefs"),
    "LV":  TeamInfo("Las Vegas",    "Raiders",     "raiders",      "raiders"),
    "LAC": TeamInfo("Los Angeles",  "Chargers",    "chargers",     "chargers"),
    # NFC North
    "CHI": TeamInfo("Chicago",      "Bears",       "bears",        "bears"),
    "DET": TeamInfo("Detroit",      "Lions",       "lions",        "lions"),
    "GB":  TeamInfo("Green Bay",    "Packers",     "packers",      "packers"),
    "MIN": TeamInfo("Minnesota",    "Vikings",     "vikings",      "vikings"),
    # NFC East
    "DAL": TeamInfo("Dallas",       "Cowboys",     "cowboys",      "cowboys"),
    "NYG": TeamInfo("New York",     "Giants",      "giants",       "giants"),
    "PHI": TeamInfo("Philadelphia", "Eagles",      "eagles",       "eagles"),
    "WAS": TeamInfo("Washington",   "Commanders",  "commanders",   "commanders"),
    # NFC South
    "ATL": TeamInfo("Atlanta",      "Falcons",     "falcons",      "falcons"),
    "CAR": TeamInfo("Carolina",     "Panthers",    "panthers",     "panthers"),
    "NO":  TeamInfo("New Orleans",  "Saints",      "saints",       "saints"),
    "TB":  TeamInfo("Tampa Bay",    "Buccaneers",  "buccaneers",   "buccaneers"),
    # NFC West
    "ARI": TeamInfo("Arizona",      "Cardinals",   "cardinals",    "cardinals"),
    "LAR": TeamInfo("Los Angeles",  "Rams",        "rams",         "rams"),
    "SF":  TeamInfo("San Francisco","49ers",       "49ers",        "fourtyniners"),
    "SEA": TeamInfo("Seattle",      "Seahawks",    "seahawks",     "seahawks"),
}
# fmt: on


def get_team_info(abbr: str) -> Optional[TeamInfo]:
    """Look up team info by abbreviation (case-insensitive)."""
    return NFL_TEAMS.get(abbr.upper())


# Reverse lookup: "City, TeamName" -> abbreviation
# Used to convert legacy RTDB team format to modern abbreviation
_LEGACY_TEAM_TO_ABBR: Dict[str, str] = {}
for _abbr, _info in NFL_TEAMS.items():
    _key = f"{_info.city}, {_info.name}"
    _LEGACY_TEAM_TO_ABBR[_key] = _abbr
# Handle edge case aliases / typos that may appear in legacy data
_LEGACY_TEAM_TO_ABBR["Las Vegas, Raiders"] = "LV"
_LEGACY_TEAM_TO_ABBR["Oakland, Raiders"] = "LV"
_LEGACY_TEAM_TO_ABBR["Detriot, Lions"] = "DET"
_LEGACY_TEAM_TO_ABBR["Washington, Football Team"] = "WAS"
_LEGACY_TEAM_TO_ABBR["Washington, Redskins"] = "WAS"


def legacy_team_to_abbr(legacy_team: str) -> Optional[str]:
    """Convert legacy 'City, TeamName' format to modern abbreviation."""
    return _LEGACY_TEAM_TO_ABBR.get(legacy_team)


# Sleeper uses its own abbreviations; map them to ours
SLEEPER_TEAM_ABBR_MAP: Dict[str, str] = {
    "ARI": "ARI", "ATL": "ATL", "BAL": "BAL", "BUF": "BUF",
    "CAR": "CAR", "CHI": "CHI", "CIN": "CIN", "CLE": "CLE",
    "DAL": "DAL", "DEN": "DEN", "DET": "DET", "GB":  "GB",
    "HOU": "HOU", "IND": "IND", "JAX": "JAX", "KC":  "KC",
    "LAC": "LAC", "LAR": "LAR", "LV":  "LV",  "MIA": "MIA",
    "MIN": "MIN", "NE":  "NE",  "NO":  "NO",  "NYG": "NYG",
    "NYJ": "NYJ", "PHI": "PHI", "PIT": "PIT", "SEA": "SEA",
    "SF":  "SF",  "TB":  "TB",  "TEN": "TEN", "WAS": "WAS",
    # Sleeper sometimes uses these alternate abbrevs
    "GBP": "GB",  "KCC": "KC",  "NEP": "NE",  "NOS": "NO",
    "SFO": "SF",  "TBB": "TB",  "OAK": "LV",
}

ESPN_TEAM_ABBR_MAP: Dict[str, str] = {
    **{abbr: abbr for abbr in NFL_TEAMS},
    "WSH": "WAS",
    "JAC": "JAX",
    "LA":  "LAR",
    "OAK": "LV",
    "SD":  "LAC",
    "STL": "LAR",
}


def normalize_espn_team_abbr(abbr: Optional[str]) -> Optional[str]:
    """Normalize an ESPN team abbreviation (e.g. WSH -> WAS) to canonical NFL_TEAMS abbr."""
    if not abbr or not isinstance(abbr, str):
        return None
    mapped = ESPN_TEAM_ABBR_MAP.get(abbr.strip().upper())
    return mapped if mapped in NFL_TEAMS else None


VALID_POSITIONS = {"QB", "RB", "WR", "TE"}
