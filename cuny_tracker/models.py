from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass
from datetime import datetime

from .constants import DEFAULT_INSTITUTION, INSTITUTION_NAMES, SESSION_CODES, TERM_OFFSETS

STATUS_OPEN = "Open"


def encode_b64(s: str) -> str:
    return b64encode(s.encode()).decode()


def get_current_term_and_year() -> tuple[int, str]:
    now = datetime.now()
    if now.month <= 5:
        term = "Spring Term"
    elif now.month <= 8:
        term = "Summer Term"
    else:
        term = "Fall Term"
    return now.year, term


def get_global_search_term_value(year: int, term: str) -> int:
    return (year - 1900) * 10 + TERM_OFFSETS[term]


def opened_up(previous: str | None, current: str | None) -> bool:
    if not current or current.strip() != STATUS_OPEN:
        return False
    if previous is None:
        return False
    return previous.strip() != STATUS_OPEN


def waitlist_state(status: str | None, capacity: str | None, used: str | None) -> str | None:
    try:
        limit, enrolled = int(capacity), int(used)
    except (TypeError, ValueError):
        return None
    if limit == 0:
        return "inactive"
    if limit < 0 or enrolled < 0 or status not in ("Closed", "Wait List"):
        return None
    if enrolled >= limit:
        return "full"
    return "available" if status == "Wait List" else None


class ParamError(ValueError):
    pass


class CourseParams:
    def __init__(
        self,
        class_number: int | str,
        term: str | None = None,
        year: int | None = None,
        session: str | None = None,
        institution: str | None = None,
    ) -> None:
        self.class_number = str(class_number).strip()

        current_year, current_term = get_current_term_and_year()
        self.year = int(year) if year else current_year
        self.term = (term or current_term).strip()
        self.session = (session or "Regular Academic Session").strip()
        self.institution = (institution or DEFAULT_INSTITUTION).strip()

        if self.term not in TERM_OFFSETS:
            raise ParamError(f"Unknown term: {self.term!r}")
        if self.institution not in INSTITUTION_NAMES:
            raise ParamError(f"Unknown institution: {self.institution!r}")
        if self.session not in SESSION_CODES:
            raise ParamError(f"Unknown session: {self.session!r}")
        if not self.class_number.isdigit():
            raise ParamError("Class number must be numeric")

        self.term_code = str(get_global_search_term_value(self.year, self.term))

    def encoded_params(self) -> dict[str, str]:
        return {
            "class_number_searched": encode_b64(self.class_number),
            "session_searched": encode_b64(SESSION_CODES[self.session]),
            "term_searched": encode_b64(self.term_code),
            "inst_searched": encode_b64(self.institution),
        }


@dataclass
class CourseDetails:
    course_number: str
    course_name: str
    course_title: str
    days_and_times: str
    room: str
    instructor: str
    meeting_dates: str
    session: str = ""
    location: str = ""
    campus: str = ""


@dataclass
class CourseAvailabilities:
    status: str
    course_capacity: str
    waitlist_capacity: str
    currently_enrolled: str
    currently_waitlisted: str
    available_seats: str

    @property
    def has_waitlist(self) -> bool:
        return self.status == "Wait List" or any(
            value and value.strip().isdecimal() and int(value) > 0
            for value in (self.waitlist_capacity, self.currently_waitlisted)
        )

    @property
    def waitlist(self) -> str | None:
        return waitlist_state(self.status, self.waitlist_capacity, self.currently_waitlisted)


def course_summary(params: CourseParams, details: CourseDetails, avail: CourseAvailabilities) -> dict:
    status = avail.status
    if status == "Wait List":
        status = {"available": "Waitlist", "full": "Closed"}.get(avail.waitlist, "Unknown")

    return {
        "class_number": params.class_number,
        "institution": params.institution,
        "term": params.term,
        "year": params.year,
        "session": params.session,
        "course_name": details.course_name,
        "course_title": details.course_title,
        "course_number": details.course_number,
        "instructor": details.instructor,
        "days_and_times": details.days_and_times,
        "room": details.room,
        "status": status,
    }
