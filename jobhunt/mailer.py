"""Email summary delivery is disabled. Alerts run exclusively via Dashboard & Telegram."""
from __future__ import annotations


def send(subject: str, html_body: str) -> None:
    """Block all SMTP email summary dispatches."""
    raise RuntimeError("Email summary delivery has been disabled; use Dashboard or Telegram instead.")
