import json
import os
import smtplib
import ssl
import time
from email.message import EmailMessage
from pathlib import Path
from urllib.request import urlopen


def healthy(url) -> bool | None:
    try:
        with urlopen(url, timeout=10) as response:
            status = json.load(response).get("status")
            if status == "starting":
                return None
            return status in ("ok", "degraded")
    except (OSError, ValueError, AttributeError):
        return False


def send_message(subject, body):
    message = EmailMessage()
    message["From"] = os.environ["SMTP_FROM_EMAIL"]
    message["To"] = os.environ["MONITOR_EMAIL"]
    message["Subject"] = subject
    message.set_content(body)

    context = ssl.create_default_context()
    address = (os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")))
    if os.getenv("SMTP_USE_SSL", "").lower() in ("true", "1", "yes", "on"):
        server = smtplib.SMTP_SSL(*address, timeout=20, context=context)
    else:
        server = smtplib.SMTP(*address, timeout=20)
        server.starttls(context=context)
    with server:
        server.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
        server.send_message(message)


def send_alert(url, recovered):
    subject = "cunytracker recovered" if recovered else "cunytracker outage"
    summary = (
        "The service is responding and class polling is working again."
        if recovered else
        "Two consecutive service checks failed. Check the web app and the latest class poll."
    )
    send_message(subject, f"{summary}\n\nHealth check: {url}\n")


def save_state(state, value):
    temp = state.with_suffix(".tmp")
    temp.write_text(value)
    temp.replace(state)


def check_classes(path, state):
    if not path.exists():
        return
    with path.open() as source:
        report = json.load(source)
        if time.time() - os.fstat(source.fileno()).st_mtime > 120 * report["interval"]:
            return

    warned = json.loads(state.read_text()) if state.exists() else {}
    active = set(report["active"])
    failures = report["failures"]
    new = {key: row for key, row in failures.items()
           if row["streak"] >= 4 and key not in warned}
    recovered = [label for key, label in warned.items() if key in active and key not in failures]
    remaining = {key: label for key, label in warned.items() if key in failures}

    if new or recovered:
        lines = []
        if new:
            noun = "class" if len(new) == 1 else "classes"
            subject = f"cunytracker warning: {len(new)} {noun} failed four consecutive polls"
            lines.append("Seat alerts may be delayed for the following classes.\n")
            lines.extend(f"{row['label']} - {row['reason']}" for row in new.values())
            count = sum(row["subscriptions"] for row in new.values())
            lines.append(f"\nAffected subscriptions: {count}")
        else:
            subject = "cunytracker: class checks recovered"
        if recovered:
            lines.extend(["\nThese class checks are working again.\n", *recovered])
        lines.extend([
            f"\nSuccessful checks: {len(active) - len(failures)}/{len(active)}",
            f"Polling interval: {report['interval']} minutes",
        ])
        send_message(subject, "\n".join(lines).strip())
        remaining.update({key: row["label"] for key, row in new.items()})

    if remaining != warned:
        save_state(state, json.dumps(remaining))


def check(url, state):
    previous = state.read_text().strip() if state.exists() else "ok"
    result = healthy(url)
    if result is None:
        return
    if result:
        if previous == "down":
            send_alert(url, recovered=True)
        current = "ok"
    elif previous == "ok":
        current = "pending"
    elif previous == "pending":
        send_alert(url, recovered=False)
        current = "down"
    else:
        return

    if previous != current:
        save_state(state, current)


if __name__ == "__main__":
    directory = Path(os.environ["STATE_DIRECTORY"])
    check(os.environ["BASE_URL"].rstrip("/") + "/health", directory / "status")
    if path := os.getenv("POLL_REPORT_PATH"):
        check_classes(Path(path), directory / "classes")
