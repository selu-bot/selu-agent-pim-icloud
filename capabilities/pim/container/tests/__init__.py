"""Tests of the PIM capability.  They never talk to a real account: mail
goes to an IMAP server inside the test process, the calendar to stand-in
objects."""

import imaplib
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

# The capability logs every call; the tests' own output is what matters here.
logging.disable(logging.CRITICAL)

CONFIG = {"EMAIL_ADDRESS": "me@icloud.example", "APP_PASSWORD": "app-password"}


def point_at(fake) -> None:
    """Send every IMAP connection of the capability to the fake server."""
    server.open_imap = lambda host, port: imaplib.IMAP4("127.0.0.1", fake.port, timeout=10)
