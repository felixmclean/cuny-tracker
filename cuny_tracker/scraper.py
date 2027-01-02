from __future__ import annotations

import asyncio
import logging
from time import monotonic

import httpx
from bs4 import BeautifulSoup

from .constants import (
    DEFAULT_INSTITUTION,
    DEFAULT_INSTITUTION_CODE,
    GLOBAL_SEARCH_URL,
    HEADERS,
    INSTITUTION_NAMES,
)
from .models import (
    CourseAvailabilities,
    CourseDetails,
    CourseParams,
    get_current_term_and_year,
    get_global_search_term_value,
)
from .processor import ParseError, process
from .timings import LookupTiming

log = logging.getLogger("cuny_tracker.scraper")

_ALL_INSTITUTION_NAMES = frozenset().union(*INSTITUTION_NAMES.values())


def _matches_institution(expected: str, details: CourseDetails) -> bool:
    allowed = INSTITUTION_NAMES[expected]
    if " - " in details.location:
        loc_name = details.location.split(" - ", 1)[1].strip()
        if loc_name in allowed:
            return True
        if loc_name in _ALL_INSTITUTION_NAMES:
            return False
    if details.campus:
        return details.campus in allowed
    return True


class ScrapeError(RuntimeError):
    pass


class MismatchError(ScrapeError):
    pass


class Scraper:
    def __init__(self, timeout_seconds: float = 20.0) -> None:
        self._timeout = httpx.Timeout(timeout_seconds)
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._retry_after = 0.0
        self._seen_classes: set[str] = set()

    async def _bootstrap(self, timing: LookupTiming) -> httpx.AsyncClient:
        year, term = get_current_term_and_year()
        term_code = get_global_search_term_value(year, term)
        payload = {
            "selectedInstName": f"{DEFAULT_INSTITUTION} |",
            "inst_selection": DEFAULT_INSTITUTION_CODE,
            "selectedTermName": f"{year} {term}",
            "term_value": str(term_code),
            "next_btn": "Next",
        }
        client = httpx.AsyncClient(headers=HEADERS, timeout=self._timeout, follow_redirects=True)
        try:
            await timing.request(client, "POST", GLOBAL_SEARCH_URL, data=payload)
        except (Exception, asyncio.CancelledError):
            await client.aclose()
            raise
        log.info("Scraper session established.")
        return client

    async def _drop_client(self) -> None:
        self._seen_classes.clear()
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass

    async def close(self) -> None:
        async with self._lock:
            await self._drop_client()

    async def lookup(
        self, params: CourseParams, *, poll_position: int | None = None
    ) -> tuple[CourseDetails, CourseAvailabilities]:
        queued = monotonic()
        async with self._lock:
            timing = LookupTiming(poll_position, round((monotonic() - queued) * 1000, 2))
            try:
                return await self._lookup(params, timing)
            except asyncio.CancelledError:
                await self._drop_client()
                raise

    async def _lookup(
        self, params: CourseParams, timing: LookupTiming
    ) -> tuple[CourseDetails, CourseAvailabilities]:
        # CUNY may reuse the previous result for the same number in another term.
        refreshed = params.class_number in self._seen_classes
        if refreshed:
            await self._drop_client()
        while True:
            try:
                if self._client is None:
                    self._client = await self._bootstrap(timing)
                response = await timing.request(
                    self._client, "GET", GLOBAL_SEARCH_URL, params=params.encoded_params()
                )
                details, availability = process(BeautifulSoup(response.text, "lxml"))
                if details.course_number != params.class_number:
                    raise ParseError("Class number mismatch")
                self._seen_classes.add(details.course_number)
                if details.session and details.session != params.session:
                    raise MismatchError("Session mismatch")
                if not _matches_institution(params.institution, details):
                    raise MismatchError("Institution mismatch")
                return details, availability
            except MismatchError:
                raise
            except (httpx.HTTPError, ParseError, RuntimeError) as exc:
                if refreshed or monotonic() < self._retry_after:
                    raise ScrapeError("Could not verify class details") from exc
                refreshed = True
                timing.attempt += 1
                self._retry_after = monotonic() + 60
                await self._drop_client()
                log.warning("Retrying lookup with a fresh session (%s).", type(exc).__name__)
