"""How the container reaches a mail server: IMAP and SMTP.

Selu gives a container no route of its own to the internet.  Everything
goes through its proxy (HTTPS_PROXY), which lets through the hosts the
manifest names and the ones an administrator added for the skill.  HTTPS
(the calendar) finds the proxy by itself; IMAP and SMTP are opened here
through the same proxy, with CONNECT, and TLS is spoken inside the tunnel
with the mail server's certificate checked as always.

Without a proxy in the environment the connection is made directly.  With
one, the proxy is the only way out: when it says "not allowed", or cannot
be used, nothing is tried around it.

Nothing is ever sent unencrypted: a connection is TLS from its first byte
(`tls`) or is upgraded before anything else is said (`starttls`), and a
server that offers neither is not talked to.
"""

import base64
import imaplib
import os
import smtplib
import socket
import ssl
import urllib.parse
from typing import Optional

# IMAP calls get longer than SMTP: a large folder can take a while to answer.
IMAP_TIMEOUT_SECONDS = 60
SMTP_TIMEOUT_SECONDS = 15
# Reaching a server, and agreeing on encryption with it, gets this long.
CONNECT_TIMEOUT_SECONDS = 15

TLS = "tls"
STARTTLS = "starttls"


class NotAllowed(OSError):
    """Selu's proxy answered that this skill may not reach the host."""

    def __init__(self, host: str, port: int) -> None:
        super().__init__(f"the proxy does not allow {host}:{port}")
        self.host = host
        self.port = port


class NoEncryption(OSError):
    """The server does not offer the encryption that was asked for."""


def proxy_from_env() -> Optional[tuple[str, int, Optional[str]]]:
    """(host, port, Proxy-Authorization value) of Selu's proxy, if any."""
    raw = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    if not raw.strip():
        return None
    parsed = urllib.parse.urlsplit(raw if "://" in raw else "http://" + raw)
    if not parsed.hostname:
        return None
    authorization = None
    if parsed.username is not None:
        pair = f"{urllib.parse.unquote(parsed.username)}:{urllib.parse.unquote(parsed.password or '')}"
        authorization = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
    return parsed.hostname, parsed.port or 8080, authorization


def tls_context() -> ssl.SSLContext:
    """Certificates are checked against the system's authorities, and the
    name in the certificate against the server that was asked for."""
    return ssl.create_default_context()


def _through_proxy(proxy: tuple[str, int, Optional[str]], host: str, port: int, timeout: float) -> socket.socket:
    proxy_host, proxy_port, authorization = proxy
    sock = socket.create_connection((proxy_host, proxy_port), timeout)
    try:
        request = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
        if authorization:
            request += f"Proxy-Authorization: {authorization}\r\n"
        sock.sendall((request + "\r\n").encode("ascii"))
        # Byte by byte up to the empty line: nothing of what the far side
        # says first may be swallowed here.
        head = bytearray()
        while not head.endswith(b"\r\n\r\n"):
            byte = sock.recv(1)
            if not byte:
                raise OSError("the proxy closed the connection")
            head += byte
            if len(head) > 8192:
                raise OSError("the proxy's answer is too long")
        status = head.split(b"\r\n", 1)[0].split(b" ")
        code = status[1].decode("ascii", "replace") if len(status) > 1 else "?"
        if code == "403":
            raise NotAllowed(host, port)
        if code != "200":
            raise OSError(f"the proxy answered {code}")
        return sock
    except BaseException:
        sock.close()
        raise


def open_tcp(host: str, port: int, timeout: float = CONNECT_TIMEOUT_SECONDS) -> socket.socket:
    """A connection to host:port, through Selu's proxy when there is one."""
    proxy = proxy_from_env()
    if proxy is None:
        return socket.create_connection((host, port), timeout)
    return _through_proxy(proxy, host, port, timeout)


def _encrypted(sock: socket.socket, host: str, context: ssl.SSLContext) -> ssl.SSLSocket:
    try:
        return context.wrap_socket(sock, server_hostname=host)
    except BaseException:
        sock.close()
        raise


class _TlsIMAP4(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        sock = _encrypted(open_tcp(self.host, self.port), self.host, self.ssl_context)
        sock.settimeout(timeout)
        return sock


class _StartTlsIMAP4(imaplib.IMAP4):
    def _create_socket(self, timeout):
        sock = open_tcp(self.host, self.port)
        sock.settimeout(timeout)
        return sock


def open_imap(host: str, port: int, security: str = TLS, timeout: float = IMAP_TIMEOUT_SECONDS) -> imaplib.IMAP4:
    """An encrypted connection to an IMAP server, not logged in yet."""
    if security == TLS:
        return _TlsIMAP4(host, port, ssl_context=tls_context(), timeout=timeout)
    conn = _StartTlsIMAP4(host, port, timeout=timeout)
    try:
        if "STARTTLS" not in conn.capabilities:
            raise NoEncryption(f"{host}:{port} does not offer STARTTLS")
        conn.starttls(ssl_context=tls_context())
    except BaseException:
        try:
            conn.shutdown()
        except Exception:
            pass
        raise
    return conn


class _SMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        sock = open_tcp(host, port, min(timeout, CONNECT_TIMEOUT_SECONDS))
        sock.settimeout(timeout)
        return sock


class _TlsSMTP(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        sock = _encrypted(open_tcp(host, port, min(timeout, CONNECT_TIMEOUT_SECONDS)), self._host, self.context)
        sock.settimeout(timeout)
        return sock


def open_smtp(host: str, port: int, security: str = STARTTLS, timeout: float = SMTP_TIMEOUT_SECONDS) -> smtplib.SMTP:
    """An encrypted connection to an SMTP server that has been greeted and
    is ready for the login."""
    if security == TLS:
        server = _TlsSMTP(host, port, timeout=timeout, context=tls_context())
        try:
            server.ehlo()
        except BaseException:
            server.close()
            raise
        return server
    server = _SMTP(host, port, timeout=timeout)
    try:
        server.ehlo()
        if not server.has_extn("starttls"):
            raise NoEncryption(f"{host}:{port} does not offer STARTTLS")
        server.starttls(context=tls_context())
        server.ehlo()
    except BaseException:
        server.close()
        raise
    return server


def smtp_login(server: smtplib.SMTP, user: str, password: str) -> None:
    """Sign in.  smtplib only takes ASCII; a password with an umlaut is
    sent as the UTF-8 it is (AUTH PLAIN)."""
    if user.isascii() and password.isascii():
        server.login(user, password)
        return
    token = base64.b64encode(b"\0" + user.encode("utf-8") + b"\0" + password.encode("utf-8")).decode("ascii")
    code, answer = server.docmd("AUTH", "PLAIN " + token)
    if code not in (235, 503):
        raise smtplib.SMTPAuthenticationError(code, answer)


def imap_login(conn: imaplib.IMAP4, user: str, password: str) -> None:
    """Sign in.  imaplib's LOGIN only takes ASCII; a password with an
    umlaut is sent as the UTF-8 it is (AUTHENTICATE PLAIN)."""
    if user.isascii() and password.isascii():
        conn.login(user, password)
        return
    token = b"\0" + user.encode("utf-8") + b"\0" + password.encode("utf-8")
    conn.authenticate("PLAIN", lambda _challenge: token)
