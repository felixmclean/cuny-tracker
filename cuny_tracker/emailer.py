from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage
from email.utils import formataddr

from jinja2 import Environment, PackageLoader

from .config import Settings, get_settings

log = logging.getLogger("cuny_tracker.emailer")


def _send_sync(settings: Settings, msg: EmailMessage) -> None:
    if settings.smtp_use_ssl:
        server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=30)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
    with server:
        server.ehlo()
        if settings.smtp_starttls and not settings.smtp_use_ssl:
            server.starttls()
            server.ehlo()
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password or "")
        server.send_message(msg)


async def send_email(
    to_email: str, subject: str, text_body: str, html_body: str | None, unsubscribe_url: str
) -> bool:
    settings = get_settings()
    if not settings.smtp_host or not settings.smtp_from_email:
        log.warning("Email not configured (SMTP_HOST / SMTP_FROM_EMAIL); skipping send to %s.", to_email)
        return False

    msg = EmailMessage()
    msg["From"] = formataddr((settings.smtp_from_name, settings.smtp_from_email))
    msg["To"] = to_email
    msg["Subject"] = subject
    msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    try:
        await asyncio.to_thread(_send_sync, settings, msg)
        log.info("Sent '%s' to %s.", subject, to_email)
        return True
    except Exception as exc:
        log.error("Failed to send email to %s: %s", to_email, exc)
        return False


_template = Environment(loader=PackageLoader("cuny_tracker"), autoescape=True).get_template("email.html")
_STATUS_COLORS = {"Closed": "#88221d", "Open": "#28714a", "Wait List": "#925909"}


def _render(
    heading: str,
    intro: str,
    action: str,
    course: dict,
    unsubscribe_url: str,
    status: str | None = None,
) -> tuple[str, str]:
    name = course.get("course_name") or "your class"
    title = course.get("course_title") or ""
    course_label = f"{name} {title}".strip() + f" - {course['class_number']}"
    details = [
        ("Current Status", status),
        ("Instructor", course.get("instructor")),
        ("Room", course.get("room")),
        ("Meets", course.get("days_and_times")),
        ("Term", f"{course['term']} {course['year']}"),
    ]
    details = [(label, value) for label, value in details if value]
    detail_text = "".join(f"{label}: {value}\n" for label, value in details)
    text = (
        f"{heading}\n\n"
        f"{intro} {course_label} at {course['institution']}. {action}\n\n"
        f"{detail_text}\n"
        f"No longer want to track this class? Unsubscribe\n{unsubscribe_url}\n"
    )
    html_body = _template.render(
        heading=heading,
        intro=intro,
        action=action,
        course_label=course_label,
        institution=course["institution"],
        details=details,
        status_color=_STATUS_COLORS.get(status, "#5e5971"),
        unsubscribe_url=unsubscribe_url,
    )
    return text, html_body


def alert_description(has_waitlist: bool) -> str:
    if has_waitlist:
        return "You will receive an email when a spot becomes available on the waitlist."
    return "You will receive an email when a seat opens."


async def send_confirmation(course: dict, email: str, unsubscribe_url: str) -> bool:
    description = alert_description(course.get("has_waitlist", False))
    text, html_body = _render(
        "Tracking confirmed",
        "You're now tracking",
        description,
        course,
        unsubscribe_url,
        status=course.get("status") or "Unknown",
    )
    name = course.get("course_name") or "your class"
    subject = f"Tracking {name} - {course['class_number']}"
    return await send_email(email, subject, text, html_body, unsubscribe_url)


async def send_open_notification(course: dict, email: str, unsubscribe_url: str) -> bool:
    text, html_body = _render(
        "Available seat",
        "There's an available seat in",
        "Enroll on CUNYfirst before it fills up.",
        course,
        unsubscribe_url,
    )
    name = course.get("course_name") or "your class"
    subject = f"Available Seat {name} - {course['class_number']}"
    return await send_email(email, subject, text, html_body, unsubscribe_url)


async def send_waitlist_notification(course: dict, email: str, unsubscribe_url: str) -> bool:
    text, html_body = _render(
        "Waitlist spot available",
        "A spot is available on the waitlist for",
        "Join the waitlist on CUNYfirst.",
        course,
        unsubscribe_url,
    )
    name = course.get("course_name") or "your class"
    subject = f"Waitlist spot available for {name} - {course['class_number']}"
    return await send_email(email, subject, text, html_body, unsubscribe_url)
