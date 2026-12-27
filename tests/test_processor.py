from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from cuny_tracker.processor import process

DETAIL = (Path(__file__).parent / "fixtures/mth3020_detail.html").read_text()


def test_mth3020_detail_page():
    details, avail = process(BeautifulSoup(DETAIL, "lxml"))

    assert details.course_number == "39314"
    assert details.course_name == "MTH 3020"
    assert details.course_title == "Calculus III"
    assert details.instructor == "Guy Moshkovitz"
    assert details.days_and_times == "Tuesday/Thursday 2:55PM-4:35PM"
    assert details.room == "B - Vert 4-216"
    assert details.meeting_dates == "08/28/2026-12/21/2026"

    assert avail.status == "Open"
    assert avail.course_capacity == "30"
    assert avail.waitlist_capacity == "0"
    assert avail.currently_enrolled == "15"
    assert avail.currently_waitlisted == "0"
    assert avail.available_seats == "15"


@pytest.mark.parametrize("times, expected", [
    ("TBA", "TBA"),
    ("Fr 12:50PM - 2:05PM<br>Fr 10:45AM - 12:00PM<br>MoWe 12:50PM - 2:05PM",
     "Friday 12:50PM - 2:05PM, Friday 10:45AM - 12:00PM, Monday/Wednesday 12:50PM - 2:05PM"),
], ids=["tba", "multiple meetings"])
def test_meeting_times(times, expected):
    html = DETAIL.replace("TuTh 2:55PM-4:35PM", times)
    details, _ = process(BeautifulSoup(html, "lxml"))
    assert details.days_and_times == expected
