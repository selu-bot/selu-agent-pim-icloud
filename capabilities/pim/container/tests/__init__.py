"""Tests of the PIM capability.  They never talk to a real account: mail
goes to an IMAP and an SMTP server inside the test process, the calendar to
stand-in objects or a stand-in server, and what would be Selu's proxy is a
stand-in too.  A connection that would leave the machine is refused before
it is made."""

import imaplib
import logging
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import net  # noqa: E402
import server  # noqa: E402

# The capability logs every call; the tests' own output is what matters here.
logging.disable(logging.CRITICAL)

CONFIG = {"EMAIL_ADDRESS": "me@icloud.example", "APP_PASSWORD": "app-password"}

# The capability's own way to a server, kept for the tests that try it.
REAL_OPEN_IMAP = net.open_imap
REAL_OPEN_SMTP = net.open_smtp


def point_at(fake) -> list:
    """Send every IMAP connection of the capability to the fake server.
    Returns the list of what was asked for: (host, port, security)."""
    asked: list = []

    def open_imap(host, port, security=net.TLS, timeout=net.IMAP_TIMEOUT_SECONDS):
        asked.append((host, port, security))
        return imaplib.IMAP4("127.0.0.1", fake.port, timeout=10)

    net.open_imap = open_imap
    return asked


# ── Nothing leaves the machine ───────────────────────────────────────────────

LOCAL = ("127.0.0.1", "::1", "localhost")
# Every attempt to reach something that is not this machine.
LEFT_THE_MACHINE: list = []

_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_getaddrinfo = socket.getaddrinfo


class LeftTheMachine(AssertionError):
    """A test tried to reach a server that is not inside the test process."""


def _refuse(host) -> None:
    LEFT_THE_MACHINE.append(host)
    raise LeftTheMachine(f"a test tried to reach {host!r}: tests only talk to stand-ins on this machine")


def _guarded_connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in LOCAL:
        _refuse(address[0])
    return _connect(self, address)


def _guarded_connect_ex(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in LOCAL:
        _refuse(address[0])
    return _connect_ex(self, address)


def _guarded_getaddrinfo(host, *args, **kwargs):
    if host is not None and (host.decode() if isinstance(host, bytes) else host) not in LOCAL:
        _refuse(host)
    return _getaddrinfo(host, *args, **kwargs)


socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex
socket.getaddrinfo = _guarded_getaddrinfo
