from __future__ import annotations

HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    )
}

GLOBAL_SEARCH_URL = "https://globalsearch.cuny.edu/CFGlobalSearchTool/CFSearchToolController"

DEFAULT_INSTITUTION = "Queens College"
DEFAULT_INSTITUTION_CODE = "QNS01"

TERM_OFFSETS = {"Spring Term": 2, "Summer Term": 6, "Fall Term": 9}
TERMS = list(TERM_OFFSETS)

SESSION_CODES = {
    "Regular Academic Session": "1",
    "Second Session": "2",
    "10 Week": "10W",
    "Eleven Week": "11W",
    "Twelve Week": "12W",
    "Nine Week - First": "9W1",
    "Nine Week - Second": "9W2",
    "Eight Week - First": "8W1",
    "Eight Week - Second": "8W2",
    "Seven Week - First": "7W1",
    "Seven Week - Second": "7W2",
    "Six Week - First": "6W1",
    "Six Week - Second": "6W2",
    "Five Week - First": "5W1",
    "Five Week - Second": "5W2",
    "Five Week - Third": "5W3",
    "Four Week - First": "4W1",
    "Four Week - Second": "4W2",
    "Four Week - Third": "4W3",
    "Three Week - First": "3W1",
    "Three Week - Second": "3W2",
    "Three Week - Third": "3W3",
    "Less Than 3 Week": "LT3",
    "Winter": "WIN",
}
SESSIONS = ["Regular Academic Session"] + sorted(
    s for s in SESSION_CODES if s != "Regular Academic Session"
)

INSTITUTION_NAMES: dict[str, set[str]] = {
    "Baruch College": {"Baruch College"},
    "Borough of Manhattan CC": {"Borough of Manhattan CC"},
    "Bronx CC": {"Bronx CC", "Bronx Community College"},
    "Brooklyn College": {"Brooklyn College"},
    "City College": {"City College"},
    "College of Staten Island": {"College of Staten Island", "College of Staten Islnd"},
    "Graduate Center": {"Graduate Center", "The Graduate Center"},
    "Guttman CC": {"Guttman CC", "Guttman Community College"},
    "Hostos CC": {"Hostos CC", "Hostos College", "Hostos Community College"},
    "Hunter College": {"Hunter College"},
    "John Jay College": {"John Jay College"},
    "Kingsborough CC": {"Kingsborough CC", "Kingborough CC"},
    "LaGuardia CC": {"LaGuardia CC", "LaGuardia Community College"},
    "Lehman College": {"Lehman College"},
    "Macaulay Honors College": {"Macaulay Honors College"},
    "Medgar Evers College": {"Medgar Evers College"},
    "NYC College of Technology": {"NYC College of Technology", "NYC College of Technlgy"},
    "Queens College": {"Queens College"},
    "Queensborough CC": {"Queensborough CC"},
    "School of Journalism": {"School of Journalism", "Graduate School of Journalism"},
    "School of Labor&Urban Studies": {"School of Labor&Urban Studies", "Sch. of Labor & Urban Studies"},
    "School of Law": {"School of Law", "Law School", "CUNY Law School"},
    "School of Medicine": {"School of Medicine", "CUNY School of Medicine"},
    "School of Professional Studies": {"School of Professional Studies"},
    "School of Public Health": {
        "School of Public Health",
        "CUNY School of Public Health",
        "CUNY Schoool of Public Health",
    },
    "York College": {"York College"},
}
INSTITUTIONS = sorted(INSTITUTION_NAMES)
