# CUNY Tracker

Tracks CUNY class availability and emails students when a closed class opens up.

Check a class at [cunytracker.com](https://cunytracker.com).

**102+ lifetime users** as of December 24, 2026, counted by distinct email addresses across current subscriptions and retained email records.

<img src="screenshot.png" alt="CUNY Tracker showing a tracked class and its current availability" width="70%">

<img src="emails.png" alt="The tracking confirmation email and the open-seat notification email" width="100%">

## How it works

You can check a class's current availability and subscribe to get an email when it opens. The scheduler currently checks each tracked class every 15 minutes, even if several students are tracking it. When a class goes from closed or waitlisted to open, the app emails each subscriber. Subscriptions and the latest scraped data are stored in Postgres. The scraper, scheduler, and web server all run in a single process.

```mermaid
flowchart TD
    U[User] -->|check status| API[Web server]
    U -->|subscribe + email| API
    API -->|live scrape| GS[CUNY Global Search]
    API -->|store subscription| PG[(Postgres)]

    SCH[Scheduler] -->|recheck tracked classes| GS
    SCH -->|update cache| PG
    SCH -->|closed/waitlisted to open| MAIL[Email subscriber]
    MAIL -->|one-click unsubscribe link| PG
```

## Design decisions

- Single async process. FastAPI, httpx, and an AsyncIO scheduler share one event loop so scraping, polling, and serving all run together without a message broker or separate worker.
- No connection pool. Each poll shares one psycopg connection across all tracked classes and closes it when the poll finishes. This lets Neon suspend compute between polls.
- Failure isolation. The scraper retries a failed lookup with a fresh session. If it still cannot verify a class, the scheduler keeps the last verified details and continues checking the other classes.
- Status only updates after a successful send. The app marks a subscription as open after the mail server accepts the alert. If sending fails, the scheduler retries on the next poll while the class remains open.
- One-click unsubscribe (RFC 8058). Each subscription email includes a unique unsubscribe link and headers for mail clients that support one-click unsubscribe.

## Stack

- Python, FastAPI, Uvicorn
- PostgreSQL (Neon) via async psycopg
- APScheduler
- httpx, BeautifulSoup
- Jinja2, vanilla CSS and JS
- Resend (SMTP) for email delivery
- Nginx and Let's Encrypt on Oracle Cloud

## Testing

- Parser regression tests run against an offline copy of a CUNY Global Search detail page with known edge cases, so a change to the parsing code shows up as a failing test instead of a silent break.
- A local preview of the homepage, a completed lookup, both unsubscribe states, and both emails runs on localhost through the real parser, templates, and email code to avoid drift from production.
- Simulated outages and email failures test session recovery, service health, and notification retries without sending mail to students. A PostgreSQL integration test verifies that lifetime counts survive unsubscribes.

## Limitations

- The scraper depends on CUNY Global Search's HTML so changes to that markup may break parsing.
- A seat can open and fill again between polls. The app cannot detect those brief openings.

## Credit

Endpoint and HTML-parsing logic adapted from [cuny-global-search-bot](https://github.com/mkbhuiyan96/cuny-global-search-bot). The web app, persistence, scheduling, email, and deployment are original.
