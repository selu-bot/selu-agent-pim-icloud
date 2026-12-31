"""A small IMAP server that lives inside the test process.

It speaks just enough IMAP for the mail tools: LOGIN, AUTHENTICATE PLAIN,
STARTTLS, LIST, EXAMINE, SEARCH, FETCH (headers and whole mails), APPEND,
IDLE, NOOP and LOGOUT, over a plain local socket or an encrypted one.  A mail keeps its UID for good; its sequence number is its place in
the folder and moves up when a mail before it is removed.  An account can
have several folders; each counts its own UIDs.  The
tests point the capability at it, so the real imaplib code runs and no
real mailbox is ever touched.
"""

import base64
import email
import email.header
import email.utils
import select
import re
import socket
import threading
from datetime import datetime, timezone
from typing import Callable, Optional


def header(
    subject: str,
    sender: str = "Anna Roofer <anna@roofer.example>",
    message_id: Optional[str] = "<m1@roofer.example>",
    date: str = "Thu, 17 Dec 2026 10:00:00 +0100",
    extra: str = "",
) -> bytes:
    # Words that are not plain ASCII travel in a header in a form of their
    # own (RFC 2047), as every mail program writes them.
    name, address = email.utils.parseaddr(sender)
    if not sender.isascii():
        sender = email.utils.formataddr((name, address), charset="utf-8")
    if not subject.isascii():
        subject = email.header.Header(subject, "utf-8").encode()
    lines = [f"From: {sender}", "To: me@icloud.example", f"Subject: {subject}", f"Date: {date}"]
    if message_id:
        lines.append(f"Message-ID: {message_id}")
    if extra:
        lines.append(extra)
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")


class Mailbox:
    """One folder and what is in it."""

    def __init__(self, uid_validity: int = 77) -> None:
        self.uid_validity = uid_validity
        self.messages: list[dict] = []
        self.next_uid = 1
        self.lock = threading.Lock()
        self.listeners: list[Callable[[], None]] = []

    def add(
        self,
        subject: str,
        received: datetime = datetime(2026, 12, 17, 9, 0, 0, tzinfo=timezone.utc),
        seen: bool = False,
        **fields,
    ) -> int:
        """Deliver a mail.  Connections that are idling are told."""
        with self.lock:
            uid = self.next_uid
            self.next_uid += 1
            fields.setdefault("message_id", f"<m{uid}@roofer.example>")
            body = fields.pop("body", f"Text of {subject}")
            self.messages.append({
                "uid": uid,
                "received": received,
                "flags": {"\\Seen"} if seen else set(),
                "header": header(subject, **fields),
                "body": (body + "\r\n").encode("utf-8"),
            })
            listeners = list(self.listeners)
        for tell in listeners:
            tell()
        return uid

    def add_raw(
        self,
        raw: bytes,
        received: datetime = datetime(2026, 12, 17, 9, 0, 0, tzinfo=timezone.utc),
    ) -> int:
        """Deliver a whole mail as it came over the wire: its headers, an
        empty line, and whatever follows (MIME parts, attachments)."""
        head, _, body = raw.partition(b"\r\n\r\n")
        with self.lock:
            uid = self.next_uid
            self.next_uid += 1
            self.messages.append({
                "uid": uid,
                "received": received,
                "flags": set(),
                "header": head + b"\r\n\r\n",
                "body": body,
            })
        return uid

    def remove(self, uid: int) -> None:
        """Delete a mail for good.  The ones after it move up one place:
        their sequence numbers change, their UIDs do not."""
        with self.lock:
            self.messages = [message for message in self.messages if message["uid"] != uid]


class FakeImapServer:
    def __init__(
        self,
        mailbox: Mailbox,
        idle: bool = True,
        send_uidnext: bool = True,
        flags_after_literal: bool = False,
        tls=None,
    ) -> None:
        # An ssl.SSLContext: connections are encrypted, as the real ones are.
        self.tls = tls
        # The inbox - and, unless `folders` says otherwise, any folder asked for.
        self.mailbox = mailbox
        # Further folders by name, each with its own mails and UIDs.
        self.mailboxes: dict[str, Mailbox] = {}
        self.idle = idle
        self.send_uidnext = send_uidnext
        self.flags_after_literal = flags_after_literal
        self.refuse_login = False
        # What the server says when it refuses a sign-in, as providers word
        # it ("IMAP access is disabled", ...).
        self.refusal = "[AUTHENTICATIONFAILED] wrong password"
        # The password that is let in.  None: any.
        self.password: Optional[str] = None
        # Every sign-in as (how, user, password).
        self.sign_ins: list[tuple[str, str, str]] = []
        # An ssl.SSLContext: the connection starts unencrypted and is
        # upgraded when the client asks for it (STARTTLS, port 143).
        self.starttls = None
        # Whether each sign-in came over an encrypted connection.
        self.signed_in_encrypted: list[bool] = []
        # The lines LIST answers with, as a server writes them.  None: one
        # plain line per folder.
        self.listing: Optional[list[str]] = None
        # Mails a client stored (APPEND), as (folder, mail).
        self.appended: list[tuple[str, bytes]] = []
        # Folders that take no mail.
        self.no_append: set[str] = set()
        # Whether a search may name a charset (CHARSET UTF-8).
        self.searches_utf8 = True
        # Every search as its words.
        self.searches: list[list] = []
        # Ways a server can answer a FETCH that the capability must cope with:
        # a whole mail asked for by UID comes back without its text,
        self.unreadable_uid_bodies = False
        # the UID stands after the mail instead of before it,
        self.uid_after_literal = False
        # the UID is not in the answer at all,
        self.omit_uid = False
        # or the answer is about another mail (the one with this UID).
        self.answer_with_uid: Optional[int] = None
        # The server does not hand out the beginning of a mail (a partial
        # fetch, `BODY.PEEK[]<0.n>`).
        self.refuse_partial = False
        # Every FETCH as it was asked.
        self.fetches: list[str] = []
        # The folders the account has.  None: whatever is asked for exists.
        self.folders: Optional[list[str]] = None
        # Folders that are there and still cannot be opened.
        self.broken_folders: set[str] = set()
        # Called once, the moment a connection starts to idle, before the
        # server answers: lets a test deliver a mail right in that gap.
        self.on_idle_start: Optional[Callable[[], None]] = None
        self.commands: list[str] = []
        self.logins = 0
        self.logouts = 0
        self.idling = threading.Event()
        self._connections: list[socket.socket] = []
        self._closed = False
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    # ── for the tests ────────────────────────────────────────────────────

    def add_folder(self, name: str, mailbox: Mailbox) -> Mailbox:
        """Give the account another folder.  From then on only the folders
        it was given exist."""
        if self.folders is None:
            self.folders = ["INBOX"]
        self.folders.append(name)
        self.mailboxes[name] = mailbox
        return mailbox

    def drop_connections(self) -> None:
        """Cut every open connection, as a network or the server would."""
        for connection in list(self._connections):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        self._connections.clear()

    def open_connections(self) -> int:
        return len(self._connections)

    def close(self) -> None:
        self._closed = True
        self.drop_connections()
        try:
            # Wakes the thread that waits for connections.
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()

    # ── the server ───────────────────────────────────────────────────────

    def _accept(self) -> None:
        while not self._closed:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            if self._closed:
                connection.close()
                return
            if self.tls is not None:
                try:
                    connection = self.tls.wrap_socket(connection, server_side=True)
                except OSError:
                    connection.close()
                    continue
            self._connections.append(connection)
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        reader = connection.makefile("rb")
        send = connection.sendall
        selected = self.mailbox
        encrypted = self.tls is not None
        try:
            send(b"* OK fake IMAP ready\r\n")
            while True:
                line = reader.readline()
                if not line:
                    return
                # What a client sends as bytes of their own (a literal): it
                # is told to go on, and the bytes take the literal's place.
                literals: list[bytes] = []
                text = line.decode("utf-8").rstrip("\r\n")
                while True:
                    announced = re.search(r"\{(\d+)\}$", text)
                    if not announced:
                        break
                    send(b"+ go on\r\n")
                    literals.append(reader.read(int(announced.group(1))))
                    text = text[:announced.start()] + f"\x00{len(literals) - 1}\x00" \
                        + reader.readline().decode("utf-8").rstrip("\r\n")
                tag, _, rest = text.strip().partition(" ")
                command, _, arguments = rest.partition(" ")
                command = command.upper()
                by_uid = command == "UID"
                if by_uid:
                    command, _, arguments = arguments.partition(" ")
                    command = command.upper()
                self.commands.append(("UID " if by_uid else "") + command)

                if command == "CAPABILITY":
                    offers = " IDLE" if self.idle else ""
                    if self.starttls is not None and not encrypted:
                        offers += " STARTTLS"
                    send(f"* CAPABILITY IMAP4rev1 AUTH=PLAIN{offers}\r\n".encode())
                elif command == "STARTTLS":
                    if self.starttls is None or encrypted:
                        send(f"{tag} BAD no STARTTLS here\r\n".encode())
                        continue
                    send(f"{tag} OK begin\r\n".encode())
                    plain = connection
                    connection = self.starttls.wrap_socket(plain, server_side=True)
                    if plain in self._connections:
                        self._connections[self._connections.index(plain)] = connection
                    reader = connection.makefile("rb")
                    send = connection.sendall
                    encrypted = True
                    continue
                elif command in ("LOGIN", "AUTHENTICATE"):
                    if command == "LOGIN":
                        user, password = (self._word(word, literals) for word in self._words(arguments)[:2])
                    else:
                        send(b"+ \r\n")
                        given = base64.b64decode(reader.readline().strip()).split(b"\0")
                        user, password = given[1].decode("utf-8"), given[2].decode("utf-8")
                    self.sign_ins.append((command, user, password))
                    self.signed_in_encrypted.append(encrypted)
                    if self.refuse_login or (self.password is not None and password != self.password):
                        send(f"{tag} NO {self.refusal}\r\n".encode())
                        continue
                    self.logins += 1
                elif command == "LIST":
                    if self.listing is not None:
                        for entry in self.listing:
                            send(f"* LIST {entry}\r\n".encode())
                    else:
                        for name in self.folders or ["INBOX"]:
                            send(f'* LIST (\\HasNoChildren) "/" "{name}"\r\n'.encode())
                elif command == "APPEND":
                    words = self._words(arguments)
                    folder = self._word(words[0], literals)
                    if folder in self.no_append or not literals:
                        send(f"{tag} NO [TRYCREATE] no such folder\r\n".encode())
                        continue
                    self.appended.append((folder, literals[-1]))
                elif command in ("EXAMINE", "SELECT"):
                    folder = arguments.strip()
                    if folder.startswith('"') and folder.endswith('"'):
                        folder = folder[1:-1].replace('\\"', '"').replace("\\\\", "\\")
                    if folder in self.broken_folders or (
                        self.folders is not None and folder not in self.folders
                    ):
                        send(f"{tag} NO [NONEXISTENT] server detail about {folder}\r\n".encode())
                        continue
                    selected = self.mailboxes.get(folder, self.mailbox)
                    with selected.lock:
                        count, next_uid = len(selected.messages), selected.next_uid
                    send(f"* FLAGS (\\Seen)\r\n* {count} EXISTS\r\n* 0 RECENT\r\n".encode())
                    send(f"* OK [UIDVALIDITY {selected.uid_validity}] valid\r\n".encode())
                    if self.send_uidnext:
                        send(f"* OK [UIDNEXT {next_uid}] next\r\n".encode())
                elif command == "SEARCH":
                    words = [self._word(word, literals) for word in self._words(arguments)]
                    self.searches.append(words)
                    if "CHARSET" in words and not self.searches_utf8:
                        send(f"{tag} NO [BADCHARSET (US-ASCII)] charset not supported\r\n".encode())
                        continue
                    found = self._search(selected, words, by_uid)
                    send(("* SEARCH" + "".join(f" {number}" for number in found) + "\r\n").encode())
                elif command == "FETCH":
                    if not self._fetch(selected, send, arguments, by_uid):
                        send(f"{tag} NO nothing to fetch\r\n".encode())
                        continue
                elif command == "IDLE":
                    if not self.idle:
                        send(f"{tag} BAD IDLE is not supported\r\n".encode())
                        continue
                    self._idle(selected, connection, reader)
                elif command == "LOGOUT":
                    self.logouts += 1
                    send(f"* BYE bye\r\n{tag} OK done\r\n".encode())
                    return
                send(f"{tag} OK done\r\n".encode())
        except OSError:
            return
        finally:
            if connection in self._connections:
                self._connections.remove(connection)
            try:
                connection.close()
            except OSError:
                pass

    @staticmethod
    def _words(arguments: str) -> list[str]:
        """The words of a command: quoted strings stay whole."""
        return re.findall(r'"(?:\\.|[^"\\])*"|\S+', arguments)

    @staticmethod
    def _word(word: str, literals: list[bytes]) -> str:
        """A word as it was meant: without its quotes, or the bytes that
        were sent in its place."""
        placed = re.fullmatch(r"\x00(\d+)\x00", word)
        if placed:
            return literals[int(placed.group(1))].decode("utf-8")
        if word.startswith('"') and word.endswith('"') and len(word) > 1:
            return re.sub(r"\\(.)", r"\1", word[1:-1])
        return word

    def _search(self, mailbox: Mailbox, words: list[str], by_uid: bool) -> list[int]:
        unseen = "UNSEEN" in words
        since = before = None
        if "SINCE" in words:
            since = datetime.strptime(words[words.index("SINCE") + 1], "%d-%b-%Y").date()
        if "BEFORE" in words:
            before = datetime.strptime(words[words.index("BEFORE") + 1], "%d-%b-%Y").date()

        def holds(message: dict) -> bool:
            parsed = email.message_from_bytes(message["header"])

            def said(name: str) -> str:
                return str(email.header.make_header(email.header.decode_header(parsed.get(name, ""))))

            for key, where in (
                ("TEXT", said("From") + " " + said("Subject") + " " + message["body"].decode("utf-8", "replace")),
                ("FROM", said("From")),
                ("SUBJECT", said("Subject")),
            ):
                if key in words and words[words.index(key) + 1].casefold() not in where.casefold():
                    return False
            return True
        above = exactly = None
        if "UID" in words:
            wanted = words[words.index("UID") + 1]
            if ":" in wanted:
                above = int(wanted.split(":")[0])
            else:
                exactly = int(wanted)
        with mailbox.lock:
            messages = list(mailbox.messages)
        found = []
        for seq, message in enumerate(messages, start=1):
            if unseen and "\\Seen" in message["flags"]:
                continue
            if since and message["received"].date() < since:
                continue
            if before and message["received"].date() >= before:
                continue
            if not holds(message):
                continue
            if above is not None and message["uid"] < above and message is not messages[-1]:
                # `n:*` reaches the highest message even when it is below n.
                continue
            if exactly is not None and message["uid"] != exactly:
                continue
            found.append(message["uid"] if by_uid else seq)
        return found

    def _fetch(self, mailbox: Mailbox, send, arguments: str, by_uid: bool) -> bool:
        wanted, _, items = arguments.partition(" ")
        with mailbox.lock:
            messages = list(mailbox.messages)
        if not messages:
            return False
        if wanted == "*":
            numbers = {messages[-1]["uid"] if by_uid else len(messages)}
        else:
            numbers = {int(number) for number in wanted.split(",")}
        self.fetches.append(items)
        # The beginning of a mail: sent like its headers, only longer.
        partial = re.search(r"BODY\.PEEK\[\]<0\.(\d+)>", items)
        if partial and self.refuse_partial:
            return False
        with_header = "RFC822.HEADER" in items or bool(partial)
        with_body = not with_header and ("RFC822" in items or "BODY" in items)
        for seq, message in enumerate(messages, start=1):
            if (message["uid"] if by_uid else seq) not in numbers:
                continue
            if self.answer_with_uid is not None and (with_header or with_body):
                seq, message = next(
                    (place, other) for place, other in enumerate(messages, start=1)
                    if other["uid"] == self.answer_with_uid
                )
            received = message["received"].strftime("%d-%b-%Y %H:%M:%S %z")
            flags = "FLAGS (" + " ".join(sorted(message["flags"])) + ")"
            uid = "" if self.omit_uid or (self.uid_after_literal and (with_header or with_body)) \
                else f'UID {message["uid"]} '
            uid_after = f' UID {message["uid"]}' if self.uid_after_literal and not self.omit_uid else ""
            line = f'* {seq} FETCH ({uid}INTERNALDATE "{received}"'
            if with_body:
                if by_uid and self.unreadable_uid_bodies:
                    send((line + ")\r\n").encode())
                    continue
                whole = message["header"] + message["body"]
                name = "BODY[]" if "BODY" in items else "RFC822"
                send((line + f" {name} " + "{%d}\r\n" % len(whole)).encode())
                send(whole + f"{uid_after})\r\n".encode())
            elif not with_header:
                send((line + ")\r\n").encode())
            else:
                if partial:
                    name = "BODY[]<0>"
                    literal = (message["header"] + message["body"])[:int(partial.group(1))]
                else:
                    name, literal = "RFC822.HEADER", message["header"]
                if self.flags_after_literal:
                    send((line + f" {name} " + "{%d}\r\n" % len(literal)).encode())
                    send(literal + f" {flags}{uid_after})\r\n".encode())
                else:
                    send((line + f" {flags} {name} " + "{%d}\r\n" % len(literal)).encode())
                    send(literal + f"{uid_after})\r\n".encode())
        return True

    def _idle(self, mailbox: Mailbox, connection: socket.socket, reader) -> None:
        told = threading.Event()
        with mailbox.lock:
            mailbox.listeners.append(told.set)
        try:
            if self.on_idle_start is not None:
                # A mail that arrives in this very moment is announced in
                # the same breath as the answer to IDLE.
                hook, self.on_idle_start = self.on_idle_start, None
                hook()
                told.clear()
                connection.sendall(
                    f"+ idling\r\n* {len(mailbox.messages)} EXISTS\r\n".encode()
                )
            else:
                connection.sendall(b"+ idling\r\n")
            self.idling.set()
            while True:
                if told.is_set():
                    told.clear()
                    connection.sendall(f"* {len(mailbox.messages)} EXISTS\r\n".encode())
                pending = getattr(connection, "pending", lambda: 0)()
                readable, _, _ = select.select([connection], [], [], 0 if pending else 0.01)
                if readable or pending:
                    line = reader.readline()
                    if not line:
                        raise OSError("closed")
                    if line.strip().upper() == b"DONE":
                        return
        finally:
            self.idling.clear()
            with mailbox.lock:
                mailbox.listeners.remove(told.set)
