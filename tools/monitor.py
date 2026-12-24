import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from urllib.request import urlopen


def healthy(url):
    try:
        with urlopen(url, timeout=10) as response:
            return json.load(response).get("status") in ("ok", "degraded")
    except (OSError, ValueError, AttributeError):
        return False


def send_alert(url, recovered):
    message = EmailMessage()
    message["From"] = os.environ["SMTP_FROM_EMAIL"]
    message["To"] = os.environ["MONITOR_EMAIL"]
    message["Subject"] = "CUNY Tracker recovered" if recovered else "CUNY Tracker outage"
    summary = (
        "The service is responding and class polling is working again."
        if recovered else
        "Two consecutive service checks failed. Check the web app and the latest class poll."
    )
    message.set_content(f"{summary}\n\nHealth check: {url}\n")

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


def check(url, state):
    previous = state.read_text().strip() if state.exists() else "ok"
    if healthy(url):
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
        temp = state.with_suffix(".tmp")
        temp.write_text(current)
        temp.replace(state)


if __name__ == "__main__":
    check(os.environ["BASE_URL"].rstrip("/") + "/health", Path(os.environ["STATE_DIRECTORY"]) / "status")
