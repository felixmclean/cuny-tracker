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


class ScrapeError(RuntimeError):
    pass


class Scraper:

    def __init__(self, timeout_seconds: float = 20.0) -> None:
        self._timeout = httpx.Timeout(timeout_seconds)
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._retry_after = 0.0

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

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    self._client = await self._bootstrap()
        return self._client

    async def _drop_client(self) -> None:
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
                client = await self._ensure_client()
                response = await client.get(GLOBAL_SEARCH_URL, params=params.encoded_params())
                response.raise_for_status()
                details, availability = process(BeautifulSoup(response.text, "lxml"))
                # CUNY can return the previous class when a search misses.
                if details.course_number != params.class_number:
                    raise ParseError("Class number mismatch")
                return details, availability
            except (httpx.HTTPError, ParseError, RuntimeError) as exc:
                async with self._lock:
                    if retried or monotonic() < self._retry_after:
                        raise ScrapeError("Could not verify class details") from exc
                    retried = True
                    if client is self._client:
                        self._retry_after = monotonic() + 60
                        await self._drop_client()
                        log.warning("Retrying lookup with a fresh session (%s).", type(exc).__name__)
