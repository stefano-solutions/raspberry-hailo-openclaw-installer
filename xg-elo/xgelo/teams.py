"""Canonical club names. Sources spell clubs differently (Understat: 'FC Cologne',
OpenLigaDB: '1. FC Köln'); everything is mapped onto one German key."""

import html
import re
import unicodedata

# key: (display name, short name, aliases)
CLUBS = {
    "bayern-muenchen": ("FC Bayern München", "FCB", ["Bayern Munich", "Bayern München", "FC Bayern", "Bayern"]),
    "borussia-dortmund": ("Borussia Dortmund", "BVB", ["Dortmund", "BVB"]),
    "rb-leipzig": ("RB Leipzig", "RBL", ["RasenBallsport Leipzig", "Red Bull Leipzig", "Leipzig"]),
    "bayer-leverkusen": ("Bayer 04 Leverkusen", "B04", ["Bayer Leverkusen", "Leverkusen", "Bayer"]),
    "borussia-moenchengladbach": ("Borussia Mönchengladbach", "BMG", [
        "Borussia M.Gladbach", "Bor. Mönchengladbach", "Mönchengladbach", "Gladbach", "M'gladbach"]),
    "vfl-wolfsburg": ("VfL Wolfsburg", "WOB", ["Wolfsburg"]),
    "eintracht-frankfurt": ("Eintracht Frankfurt", "SGE", ["Frankfurt", "Eintracht", "Ein Frankfurt"]),   # xgscore.io's short name
    "hertha-bsc": ("Hertha BSC", "BSC", ["Hertha Berlin", "Hertha"]),
    "werder-bremen": ("SV Werder Bremen", "SVW", ["Werder Bremen", "Bremen", "Werder"]),
    "schalke-04": ("FC Schalke 04", "S04", ["Schalke 04", "Schalke"]),
    "fc-koeln": ("1. FC Köln", "KOE", ["FC Cologne", "Cologne", "Köln", "FC Köln"]),
    "tsg-hoffenheim": ("TSG Hoffenheim", "TSG", ["Hoffenheim", "TSG 1899 Hoffenheim", "1899 Hoffenheim"]),
    "mainz-05": ("1. FSV Mainz 05", "M05", ["Mainz 05", "FSV Mainz 05", "Mainz"]),
    "sc-freiburg": ("SC Freiburg", "SCF", ["Freiburg"]),
    "fc-augsburg": ("FC Augsburg", "FCA", ["Augsburg"]),
    "union-berlin": ("1. FC Union Berlin", "FCU", ["Union Berlin", "Union"]),
    "arminia-bielefeld": ("DSC Arminia Bielefeld", "DSC", ["Arminia Bielefeld", "Bielefeld"]),
    "vfb-stuttgart": ("VfB Stuttgart", "VFB", ["Stuttgart"]),
    "fortuna-duesseldorf": ("Fortuna Düsseldorf", "F95", ["Fortuna Duesseldorf", "Düsseldorf"]),
    "sc-paderborn": ("SC Paderborn 07", "SCP", ["Paderborn", "SC Paderborn"]),
    "vfl-bochum": ("VfL Bochum", "BOC", ["Bochum", "VfL Bochum 1848"]),
    "greuther-fuerth": ("SpVgg Greuther Fürth", "SGF", ["Greuther Fuerth", "Greuther Fürth", "Fürth"]),
    "darmstadt-98": ("SV Darmstadt 98", "D98", ["Darmstadt", "Darmstadt 98"]),
    "fc-heidenheim": ("1. FC Heidenheim", "HDH", ["Heidenheim", "1. FC Heidenheim 1846", "FC Heidenheim"]),
    "st-pauli": ("FC St. Pauli", "STP", ["St. Pauli", "St Pauli"]),
    "holstein-kiel": ("Holstein Kiel", "KSV", ["Kiel"]),
    "hamburger-sv": ("Hamburger SV", "HSV", ["Hamburg", "HSV"]),
    "hannover-96": ("Hannover 96", "H96", ["Hannover"]),
    "fc-nuernberg": ("1. FC Nürnberg", "FCN", ["Nuernberg", "Nürnberg", "Nuremberg"]),
    "fc-ingolstadt": ("FC Ingolstadt 04", "FCI", ["Ingolstadt", "FC Ingolstadt"]),
    "fc-kaiserslautern": ("1. FC Kaiserslautern", "FCK", ["Kaiserslautern"]),
    "sv-elversberg": ("SV 07 Elversberg", "SVE", ["Elversberg", "SV Elversberg"]),
    "karlsruher-sc": ("Karlsruher SC", "KSC", ["Karlsruhe"]),
    "fc-magdeburg": ("1. FC Magdeburg", "FCM", ["Magdeburg"]),
    "eintracht-braunschweig": ("Eintracht Braunschweig", "EBS", ["Braunschweig"]),
    "preussen-muenster": ("SC Preußen Münster", "PRM", ["Preußen Münster", "Preussen Muenster", "Münster"]),
    "dynamo-dresden": ("SG Dynamo Dresden", "SGD", ["Dynamo Dresden", "Dresden"]),
    "hansa-rostock": ("F.C. Hansa Rostock", "FCH", ["Hansa Rostock", "Rostock"]),
    "sv-sandhausen": ("SV Sandhausen", "SVS", ["Sandhausen"]),
    "jahn-regensburg": ("SSV Jahn Regensburg", "SSV", ["Jahn Regensburg", "Regensburg"]),
    "ssv-ulm": ("SSV Ulm 1846", "ULM", ["SSV Ulm", "Ulm"]),
    "vfl-osnabrueck": ("VfL Osnabrück", "OSN", ["Osnabrück"]),
    "wehen-wiesbaden": ("SV Wehen Wiesbaden", "SVWW", ["Wehen Wiesbaden", "Wiesbaden"]),
    "erzgebirge-aue": ("FC Erzgebirge Aue", "AUE", ["Erzgebirge Aue", "Aue"]),
    "tsv-1860-muenchen": ("TSV 1860 München", "M60", ["1860 München", "1860 Munich", "TSV 1860"]),
    "energie-cottbus": ("FC Energie Cottbus", "FCE", ["Energie Cottbus", "Cottbus"]),
    "rot-weiss-essen": ("Rot-Weiss Essen", "RWE", ["RW Essen", "Essen"]),
    "wuerzburger-kickers": ("Würzburger Kickers", "FWK", ["Wuerzburger Kickers", "Würzburg"]),
}


def normalize(name: str) -> str:
    """Spelling-insensitive key: 'Düsseldorf', 'Duesseldorf' -> 'dusseldorf'."""
    s = html.unescape(name or "").strip().lower().replace("ß", "ss")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("ue", "u").replace("oe", "o").replace("ae", "a")
    return re.sub(r"[^a-z0-9]", "", s)


def slugify(name: str) -> str:
    s = html.unescape(name or "").strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "unbekannt"


_ALIASES: dict[str, str] = {}
for _key, (_display, _short, _aliases) in CLUBS.items():
    for _alias in [_display, _key, *_aliases]:
        _ALIASES.setdefault(normalize(_alias), _key)


def resolve(name: str) -> tuple[str, str, str, bool]:
    """Return (key, display name, short name, known) for a source club name."""
    norm = normalize(name)
    key = _ALIASES.get(norm)
    if key is None:
        # Second chance: strip common prefixes/suffixes ('1. FC', 'SV', '04' ...).
        stripped = re.sub(r"^(1fc|fc|sv|vfl|vfb|tsg|sc|spvgg|tsv|ssv|fsv)", "", norm)
        stripped = re.sub(r"(fc|sv|04|05|07|96|98|1846|1848|1899)$", "", stripped)
        key = _ALIASES.get(stripped)
    if key is None:
        clean = html.unescape(name or "").strip()
        return slugify(clean), clean, (re.sub(r"[^A-Za-z]", "", clean)[:3] or "???").upper(), False
    display, short, _ = CLUBS[key]
    return key, display, short, True


# everyday names for the tips to copy, where the first alias is not it
_EVERYDAY = {"bayern-muenchen": "Bayern", "borussia-dortmund": "Dortmund", "rb-leipzig": "RB Leipzig",
             "bayer-leverkusen": "Leverkusen", "borussia-moenchengladbach": "Gladbach", "hertha-bsc": "Hertha BSC",
             "schalke-04": "Schalke", "fc-koeln": "Köln", "mainz-05": "Mainz", "fortuna-duesseldorf": "Düsseldorf",
             "arminia-bielefeld": "Bielefeld", "greuther-fuerth": "Fürth", "hamburger-sv": "Hamburger SV",
             "fc-nuernberg": "Nürnberg", "karlsruher-sc": "Karlsruhe"}


def everyday_name(key: str) -> str:
    """'bayern-muenchen' -> 'Bayern'."""
    return _EVERYDAY.get(key) or (CLUBS[key][2][0] if key in CLUBS else key)


def spellings(keys) -> dict[str, str]:
    """{normalized spelling: key} of the given clubs."""
    return {alias: key for alias, key in _ALIASES.items() if key in set(keys)}


def display_name(key: str) -> str:
    return CLUBS[key][0] if key in CLUBS else key
