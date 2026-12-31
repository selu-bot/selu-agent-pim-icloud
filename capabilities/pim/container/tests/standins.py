"""What stands in for the outside world in the tests: a certificate, Selu's
proxy, and a server for outgoing mail.  All of it lives inside the test
process and listens on this machine only.

The capability's own code for reaching a server runs against them as it
would against iCloud: it asks the proxy for `imap.mail.me.com:993`, the
proxy hands the connection to a stand-in on a local port, and that
stand-in shows a certificate made out to `imap.mail.me.com`, which the
capability checks as it checks a real one.
"""

import base64
import functools
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from typing import Optional
from unittest import mock

import net
import server

HAS_OPENSSL = shutil.which("openssl") is not None
NEEDS_OPENSSL = "needs the openssl command to make a certificate"

# Servers an administrator may have entered instead of iCloud's.
OWN_HOSTS = ("mail.example.org", "smtp.example.org", "dav.example.org")


def preset_hosts() -> list[str]:
    """The servers the skill talks to when nothing else is set."""
    return [
        server.DEFAULT_IMAP_SERVER,
        server.DEFAULT_SMTP_SERVER,
        server.DEFAULT_CALDAV_URL.partition("://")[2],
    ]


@functools.lru_cache(maxsize=None)
def _certificate_files(names: tuple[str, ...]) -> tuple[str, str]:
    folder = tempfile.mkdtemp(prefix="pim-icloud-cert-")
    cert, key = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    alt = ",".join(f"DNS:{name}" for name in names)
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
         "-subj", "/CN=stand-in", "-addext", f"subjectAltName={alt}",
         "-keyout", key, "-out", cert],
        check=True, capture_output=True,
    )
    return cert, key


def certificate(*names: str) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """(what a stand-in server shows, what a client that trusts it checks
    with) for a certificate made out to `names`; without names, to every
    server the skill talks to and the tests' own servers."""
    wanted = tuple(names) or tuple(preset_hosts()) + OWN_HOSTS
    cert, key = _certificate_files(wanted)
    shown = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    shown.load_cert_chain(cert, key)
    # Checked like any certificate: against an authority (here the
    # certificate itself) and against the name that was asked for.
    trusting = ssl.create_default_context(cafile=cert)
    return shown, trusting


@contextmanager
def trusting(context: ssl.SSLContext):
    """The capability trusts the stand-ins' certificate, and only for the
    names it is made out to."""
    with mock.patch.object(net, "tls_context", lambda: context):
        yield


@contextmanager
def proxy_in_environment(proxy: Optional["FakeProxy"]):
    """The environment a container has in Selu: HTTPS_PROXY names the proxy
    with the container's token.  None: no proxy at all."""
    address = f"http://selu:{proxy.token}@127.0.0.1:{proxy.port}" if proxy is not None else ""
    # Selu sets the name in capitals.  The other spelling is set alongside:
    # left empty it would switch the proxy off for the calendar library.
    with mock.patch.dict(os.environ, {"HTTPS_PROXY": address, "https_proxy": address}):
        yield


class FakeProxy:
    """Selu's proxy as a container sees it: CONNECT host:port with the
    container's token.  What is on the list is let through - to a stand-in
    on this machine -, everything else is answered with 403."""

    def __init__(self, token: str = "container-token") -> None:
        self.token = token
        # (host, port) as the capability asks for it -> local port of the
        # stand-in.  A host that is allowed and has no stand-in is one
        # that cannot be reached.
        self.routes: dict[tuple[str, int], int] = {}
        # Hosts the proxy lets through; None: the ones that have a route.
        self.allowed: Optional[set[tuple[str, int]]] = None
        # Every CONNECT as (host, port).
        self.asked: list[tuple[str, int]] = []
        self._closed = False
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def route(self, host: str, port: int, stand_in_port: int) -> None:
        self.routes[(host, port)] = stand_in_port

    def close(self) -> None:
        self._closed = True
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()

    def _accept(self) -> None:
        while not self._closed:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        try:
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                byte = client.recv(1)
                if not byte:
                    return
                head += byte
            lines = head.decode("ascii", "replace").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {
                name.strip().lower(): value.strip()
                for name, _, value in (line.partition(":") for line in lines[1:] if line)
            }
            expected = "Basic " + base64.b64encode(f"selu:{self.token}".encode()).decode()
            if headers.get("proxy-authorization") != expected:
                client.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
                return
            host, _, port = target.rpartition(":")
            wanted = (host, int(port))
            self.asked.append(wanted)
            allowed = self.allowed if self.allowed is not None else set(self.routes)
            if method != "CONNECT" or wanted not in allowed:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            # Like Selu's proxy: the tunnel is confirmed first, and a far
            # side that cannot be reached is said inside it.
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            try:
                if wanted not in self.routes:
                    raise OSError("no stand-in")
                upstream = socket.create_connection(("127.0.0.1", self.routes[wanted]), 5)
            except OSError:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                return
            threading.Thread(target=self._pipe, args=(upstream, client), daemon=True).start()
            self._pipe(client, upstream)
        except (OSError, ValueError):
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass

    @staticmethod
    def _pipe(source: socket.socket, target: socket.socket) -> None:
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    break
                target.sendall(data)
        except OSError:
            pass
        finally:
            for side in (source, target):
                try:
                    side.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class FakeSmtpServer:
    """A server for outgoing mail that speaks real SMTP.

    `implicit`: the connection is encrypted from its first byte (port 465).
    Otherwise it starts unencrypted and offers STARTTLS (port 587), unless
    `offer_starttls` is switched off.
    """

    def __init__(self, tls: Optional[ssl.SSLContext] = None, implicit: bool = False) -> None:
        self.tls = tls
        self.implicit = implicit
        self.offer_starttls = tls is not None and not implicit
        # The password that is let in.  None: any.
        self.password: Optional[str] = None
        # What the server says when it refuses the sign-in.
        self.refusal = "535 5.7.8 Authentication credentials invalid"
        # Recipients the server does not take.
        self.refused_recipients: set[str] = set()
        # Every sign-in as (user, password, encrypted).
        self.sign_ins: list[tuple[str, str, bool]] = []
        # Every mail that was accepted, as (sender, recipients, mail).
        self.messages: list[tuple[str, list[str], bytes]] = []
        # Whether the last connection was encrypted when it ended.
        self.encrypted_sessions: list[bool] = []
        self._closed = False
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self._closed = True
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()

    def _accept(self) -> None:
        while not self._closed:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        encrypted = False
        try:
            if self.implicit:
                connection = self.tls.wrap_socket(connection, server_side=True)
                encrypted = True
            reader = connection.makefile("rb")
            send = connection.sendall
            send(b"220 stand-in ESMTP ready\r\n")
            sender, recipients = "", []
            while True:
                line = reader.readline()
                if not line:
                    return
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                verb, _, rest = text.partition(" ")
                verb = verb.upper()
                if verb in ("EHLO", "HELO"):
                    offers = ["stand-in", "8BITMIME", "SMTPUTF8"]
                    if self.offer_starttls and not encrypted:
                        offers.append("STARTTLS")
                    offers.append("AUTH PLAIN LOGIN")
                    send("".join(
                        f"250{'-' if index < len(offers) - 1 else ' '}{offer}\r\n"
                        for index, offer in enumerate(offers)
                    ).encode())
                elif verb == "STARTTLS":
                    if not self.offer_starttls or encrypted:
                        send(b"502 5.5.1 no STARTTLS here\r\n")
                        continue
                    send(b"220 2.0.0 ready to start TLS\r\n")
                    connection = self.tls.wrap_socket(connection, server_side=True)
                    reader = connection.makefile("rb")
                    send = connection.sendall
                    encrypted = True
                elif verb == "AUTH":
                    how, _, given = rest.partition(" ")
                    if how.upper() == "PLAIN":
                        if not given:
                            send(b"334 \r\n")
                            given = reader.readline().decode().strip()
                        parts = base64.b64decode(given).split(b"\0")
                        user, password = parts[1].decode("utf-8"), parts[2].decode("utf-8")
                    else:
                        send(b"334 " + base64.b64encode(b"Username:") + b"\r\n")
                        user = base64.b64decode(reader.readline().strip()).decode("utf-8")
                        send(b"334 " + base64.b64encode(b"Password:") + b"\r\n")
                        password = base64.b64decode(reader.readline().strip()).decode("utf-8")
                    self.sign_ins.append((user, password, encrypted))
                    if self.password is not None and password != self.password:
                        send((self.refusal + "\r\n").encode())
                    else:
                        send(b"235 2.7.0 Authentication successful\r\n")
                elif verb == "MAIL":
                    sender, recipients = rest.partition(":")[2].split(" ")[0].strip("<>"), []
                    send(b"250 2.1.0 ok\r\n")
                elif verb == "RCPT":
                    recipient = rest.partition(":")[2].strip().strip("<>")
                    if recipient in self.refused_recipients:
                        send(b"550 5.1.1 no such user\r\n")
                    else:
                        recipients.append(recipient)
                        send(b"250 2.1.5 ok\r\n")
                elif verb == "DATA":
                    send(b"354 go on\r\n")
                    mail = b""
                    while True:
                        part = reader.readline()
                        if not part or part == b".\r\n":
                            break
                        mail += part[1:] if part.startswith(b"..") else part
                    self.messages.append((sender, list(recipients), mail))
                    send(b"250 2.0.0 accepted\r\n")
                elif verb == "RSET":
                    send(b"250 2.0.0 ok\r\n")
                elif verb == "QUIT":
                    send(b"221 2.0.0 bye\r\n")
                    return
                else:
                    send(b"502 5.5.1 not here\r\n")
        except (OSError, ValueError):
            return
        finally:
            self.encrypted_sessions.append(encrypted)
            try:
                connection.close()
            except OSError:
                pass


class World:
    """One person's iCloud mailbox as stand-ins: the proxy, a server for
    incoming mail and one for outgoing mail, each where the settings say
    the servers are, encrypted the way iCloud's are (TLS from the first
    byte for incoming mail, STARTTLS for outgoing mail).

    The capability's own connection code runs against it, unchanged.
    """

    def __init__(self, test, config: dict, mailbox=None) -> None:
        from tests import REAL_OPEN_IMAP, REAL_OPEN_SMTP
        from tests.fake_imap import FakeImapServer, Mailbox

        shown, trusted = certificate()
        self.config = config
        self.imap_at = (config.get("IMAP_SERVER") or server.DEFAULT_IMAP_SERVER, server.DEFAULT_IMAP_PORT)
        self.smtp_at = (config.get("SMTP_SERVER") or server.DEFAULT_SMTP_SERVER, server.DEFAULT_SMTP_PORT)
        self.mailbox = mailbox or Mailbox()
        self.imap = FakeImapServer(self.mailbox, tls=shown)
        self.smtp = FakeSmtpServer(shown)
        self.proxy = FakeProxy()
        self.proxy.route(*self.imap_at, self.imap.port)
        self.proxy.route(*self.smtp_at, self.smtp.port)
        test.addCleanup(self.imap.close)
        test.addCleanup(self.smtp.close)
        test.addCleanup(self.proxy.close)
        for name, real in (("open_imap", REAL_OPEN_IMAP), ("open_smtp", REAL_OPEN_SMTP)):
            # Other tests send connections straight to a stand-in; here the
            # capability's own way is the thing that is tried.
            test.addCleanup(setattr, net, name, getattr(net, name))
            setattr(net, name, real)
        for entered in (trusting(trusted), proxy_in_environment(self.proxy)):
            entered.__enter__()
            test.addCleanup(entered.__exit__, None, None, None)


def certificate_file() -> str:
    """The stand-ins' certificate as a file, for a client that reads its
    authorities from one (the calendar library does)."""
    return _certificate_files(tuple(preset_hosts()) + OWN_HOSTS)[0]
