from __future__ import annotations

import asyncio
import logging
from time import monotonic

import httpx
from bs4 import BeautifulSoup

from .constants import (
    COLLEGE_CODES,
    DEFAULT_INSTITUTION,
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

    async def _bootstrap(self) -> httpx.AsyncClient:
        year, term = get_current_term_and_year()
        term_code = get_global_search_term_value(year, term)
        payload = {
            "selectedInstName": f"{DEFAULT_INSTITUTION} |",
            "inst_selection": COLLEGE_CODES[DEFAULT_INSTITUTION],
            "selectedTermName": f"{year} {term}",
            "term_value": str(term_code),
            "next_btn": "Next",
        }
        client = httpx.AsyncClient(headers=HEADERS, timeout=self._timeout, follow_redirects=True)
        try:
            response = await client.post(GLOBAL_SEARCH_URL, data=payload)
            response.raise_for_status()
        except Exception:
            await client.aclose()
            raise
        log.info("Scraper session established.")
        return client

    async def _ensure_client(self, class_number: str | None = None) -> tuple[httpx.AsyncClient, bool]:
        async with self._lock:
            refreshed = False
            # Refresh if this class number was already loaded so a missed search cannot reuse its cached page.
            if self._client is not None and class_number and class_number in self._seen_classes:
                await self._drop_client()
                refreshed = True
            if self._client is None:
                self._client = await self._bootstrap()
            return self._client, refreshed

    async def _drop_client(self) -> None:
        self._seen_classes.clear()
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None

    async def close(self) -> None:
        async with self._lock:
            await self._drop_client()

    async def lookup(self, params: CourseParams) -> tuple[CourseDetails, CourseAvailabilities]:
        retried = False
        while True:
            client = None
            try:
                client, refreshed = await self._ensure_client(params.class_number)
                if refreshed:
                    retried = True
                response = await client.get(GLOBAL_SEARCH_URL, params=params.encoded_params())
                response.raise_for_status()
                details, availability = process(BeautifulSoup(response.text, "lxml"))
                # CUNY can return the previous class when a search misses.
                if details.course_number != params.class_number:
                    raise ParseError("Class number mismatch")
                async with self._lock:
                    if client is self._client:
                        self._seen_classes.add(details.course_number)
                if details.session and details.session != params.session:
                    raise MismatchError("Session mismatch")
                if not _matches_institution(params.institution, details):
                    raise MismatchError("Institution mismatch")
                return details, availability
            except MismatchError:
                raise
            except (httpx.HTTPError, ParseError, RuntimeError) as exc:
                async with self._lock:
                    if retried or monotonic() < self._retry_after:
                        raise ScrapeError("Could not verify class details") from exc
                    retried = True
                    if client is self._client:
                        self._retry_after = monotonic() + 60
                        await self._drop_client()
                        log.warning("Retrying lookup with a fresh session (%s).", type(exc).__name__)
