"""Preview the tracker locally. Use --open for a standalone gallery or --port to serve it."""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import tempfile
import webbrowser
from contextlib import asynccontextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader

from cuny_tracker import emailer, main
from cuny_tracker.constants import INSTITUTIONS, SESSIONS, TERMS
from cuny_tracker.models import CourseParams, course_summary
from cuny_tracker.processor import process

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "cuny_tracker"
FIXTURE = ROOT / "tests" / "fixtures" / "mth3020_detail.html"
GALLERY = Path.home() / ".local/share/cuny-tracker/preview.html"
env = Environment(loader=FileSystemLoader([APP / "templates", ROOT / "tools"]), autoescape=True)

GROUPS = {
    "Homepage": {"home": "Empty form", "institution-search": "Institution search",
                 "session-search": "Session search", "no-matches": "No matches"},
    "Check Status": {"status": "Closed", "open": "Open", "wait": "Waitlist available",
                     "wait-full": "Waitlist full",
                     "unknown": "Unknown status", "incomplete": "Missing details",
                     "checking": "Checking", "lookup-error": "Invalid class number",
                     "offline": "Network error"},
    "Track": {"track": "Success", "after-check": "After checking status",
              "track-open": "Already open", "track-wait": "Waitlist spot available",
              "already": "Already tracking", "already-full": "Already tracking with a full waitlist",
              "tracking": "Tracking",
              "no-email": "Confirmation failed", "track-error": "Invalid class number",
              "server-error": "Server error", "track-offline": "Network error"},
    "Validation": {"missing-number": "Missing class number", "bad-number": "Invalid class number",
                   "missing-school": "Missing institution", "missing-email": "Missing email address",
                   "bad-email": "Invalid email address"},
    "Email": {"confirmed": "Tracking confirmed", "confirmed-full": "Tracking with a full waitlist",
              "available": "Available seat", "waitlist": "Waitlist spot available"},
    "Unsubscribe": {"unsubscribe": "Success", "unnamed": "Success without course name",
                    "invalid": "Invalid or used link"},
    "Other": {"404": "Page not found"},
}

ALIASES = {
    "home.html": "home", "lookup.html": "status", "unsubscribed.html": "unsubscribe",
    "unsubscribe-invalid.html": "invalid", "email-now.html": "confirmed",
    "email-available.html": "available",
}


def inline_page(name: str, **context) -> str:
    soup = BeautifulSoup(env.get_template(name).render(**context), "html.parser")
    for link in soup.find_all("link"):
        link.decompose()
    for anchor in soup.select("a[href]"):
        anchor["target"] = "_blank"
        anchor["rel"] = "noopener noreferrer"
    style = soup.new_tag("style")
    style.string = (APP / "static/style.css").read_text()
    soup.head.append(style)
    if soup.script:
        soup.script.decompose()
    return str(soup)


@asynccontextmanager
async def sample_connection():
    yield MagicMock()


async def samples():
    details, availability = process(BeautifulSoup(FIXTURE.read_text(), "lxml"))
    availability.status = "Closed"
    params = CourseParams(details.course_number, main.DEFAULT_TERM, main.DEFAULT_YEAR,
                          "Regular Academic Session", "Baruch College")
    result = course_summary(params, details, availability)
    payload = main.SubscribeRequest(**result, email="student@example.org")
    scraper = SimpleNamespace(lookup=AsyncMock(return_value=(details, availability)))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(scraper=scraper)))
    settings = SimpleNamespace(db_configured=True, base_url="https://example.invalid")
    responses = {}
    with (
        patch.object(main, "get_settings", return_value=settings),
        patch.object(main, "db", get_conn=sample_connection, ensure_course=AsyncMock(return_value=1),
                     insert_subscription=AsyncMock(side_effect=[1, None, 2, None]), record_subscription=AsyncMock()),
        patch.object(main, "send_confirmation", side_effect=[True, False]),
    ):
        for key in ("track", "already", "no-email", "server-error"):
            settings.db_configured = key != "server-error"
            reply = await main.subscribe(request, payload)
            responses[key] = reply if isinstance(reply, dict) else json.loads(reply.body)
        settings.db_configured = True
        availability.status = "Open"
        responses["track-open"] = await main.subscribe(request, payload)
        availability.status = "Wait List"
        availability.waitlist_capacity, availability.currently_waitlisted = "5", "4"
        responses["track-wait"] = await main.subscribe(request, payload)
        availability.currently_waitlisted = "5"
        responses["wait-full"] = {**responses["track"], **course_summary(params, details, availability)}
        responses["already-full"] = await main.subscribe(request, payload)

    messages = {}
    with patch.object(emailer, "send_email") as capture:
        for key, send, course in [
            ("confirmed", emailer.send_confirmation, result),
            ("confirmed-full", emailer.send_confirmation, dict(result, has_waitlist=True)),
            ("available", emailer.send_open_notification, dict(result, status="Open")),
            ("waitlist", emailer.send_waitlist_notification, dict(result, status="Wait List")),
        ]:
            await send(course, payload.email, "#unsubscribe")
            _, subject, text, html, _ = capture.await_args.args
            messages[key] = {"subject": subject, "text": text, "html": html}
    return dict(result=result, responses=responses, messages=messages, invalid=main.INVALID_CLASS)


def render() -> str:
    sample = asyncio.run(samples())
    home = inline_page("index.html", institutions=INSTITUTIONS, terms=TERMS, sessions=SESSIONS,
                       default_term=main.DEFAULT_TERM, default_year=main.DEFAULT_YEAR,
                       year_options=[main.DEFAULT_YEAR, main.DEFAULT_YEAR + 1])
    return env.get_template("gallery.html").render(
        groups=GROUPS, sample=sample, home=home,
        pages={"unsubscribe": inline_page("unsubscribe.html", removed=sample["result"]),
               "unnamed": inline_page("unsubscribe.html", removed={"class_number": sample["result"]["class_number"]}),
               "invalid": inline_page("unsubscribe.html", removed=None)},
        script=(APP / "static/app.js").read_text(),
        icon=base64.b64encode((APP / "static/favicon.ico").read_bytes()).decode(),
    )


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", type=int, default=8001)
    mode.add_argument("--export", type=Path, nargs="?", const=GALLERY, metavar="FILE",
                      help="Write a standalone HTML file and exit")
    mode.add_argument("--open", action="store_true", help="Refresh and open the saved gallery")
    args = parser.parse_args()
    gallery = render()
    if args.open or args.export:
        path = (args.export or GALLERY).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(gallery)
        print(path.as_uri())
        if args.open:
            webbrowser.open(path.as_uri())
        return

    with tempfile.TemporaryDirectory(prefix="cuny-tracker-preview-") as directory:
        out = Path(directory)
        (out / "index.html").write_text(gallery)
        for name, key in ALIASES.items():
            (out / name).write_text(f'<meta http-equiv="refresh" content="0;url=./#{key}">')
        handler = partial(SimpleHTTPRequestHandler, directory=directory)
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
            print(f"Preview at http://127.0.0.1:{server.server_port}/ (Ctrl+C to stop)")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    cli()
