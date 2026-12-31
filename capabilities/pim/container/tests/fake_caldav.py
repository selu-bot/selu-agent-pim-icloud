"""A small CalDAV server inside the test process.

It answers what the `caldav` library asks an account for: who the user is,
where the calendars are, which there are, the events of one, and one event
by its address (GET), and it takes an event (PUT) and removes one (DELETE)
the way calendar servers do: with ETags, `If-Match` and `If-None-Match`.  The capability talks to it
over HTTP with the real library; nothing leaves the machine.

Calendar servers differ in where they say these things.  `discovery` makes
the stand-in one of them:

  root        any address says who the user is and where the calendars are
  well-known  only the address `/.well-known/caldav` sends a program on to
  folder      nothing says who the user is; the calendars are in a folder
              that has to be asked for by its address (`home`)
  calendar    only a calendar itself answers, at its own address
"""

import base64
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

NS = 'xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"'


class Calendar:
    def __init__(self, slug: str, name: str, components=("VEVENT",), read_only=False) -> None:
        self.slug = slug
        self.name = name
        self.components = list(components)
        self.read_only = read_only
        # File name -> [text, version]
        self.events: dict[str, list] = {}

    def put(self, filename: str, text: str) -> None:
        version = self.events[filename][1] + 1 if filename in self.events else 1
        self.events[filename] = [text, version]

    def text(self, filename: str) -> str:
        return self.events[filename][0]

    def etag(self, filename: str) -> str:
        return f'"{self.slug}-{filename}-{self.events[filename][1]}"'


class FakeCalDavServer:
    def __init__(self, *calendars: Calendar, tls=None, discovery: str = "root", home: str = "/cal/") -> None:
        self.calendars = {calendar.slug: calendar for calendar in calendars}
        self.discovery = discovery
        # The folder the calendars are in.
        self.home = home
        # The password that is let in.  None: any.
        self.password = None
        # What the server answers a wrong password with.
        self.refusal_status = 401
        # Every sign-in a request carried, as (user, password).
        self.sign_ins: list[tuple[str, str]] = []
        # Where `/.well-known/caldav` sends a program on to.
        self.well_known_target = "/dav/"
        # Every request as (method, path, headers), for the tests to look at.
        self.requests: list[tuple[str, str, dict]] = []
        # Some servers do not answer a search for a UID reliably.
        self.uid_search_works = False
        # Called once before the next PUT is looked at: a change from elsewhere.
        self.before_put = None
        # The same before the next DELETE.
        self.before_delete = None
        # What the server answers a method with instead of doing it: a
        # status by method ({"DELETE": 500}), for a server that refuses.
        self.answers_with: dict[str, int] = {}
        # How long the server takes before it answers anything, in seconds.
        self.slow = 0.0
        # Calendars (by slug) whose events the server fails to list.
        self.unreadable: set[str] = set()
        # Methods the server sends on to the same address instead of doing
        # them (302), as one does that moved or wants another host name.
        self.sends_on: set[str] = set()
        # A server that gives an event no version (no ETag).
        self.versions = True
        # Called with (method, path) for every request before it is
        # answered: for a change from elsewhere at an exact moment.
        self.on_request = None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def answer(self, status: int, body: str = "", content_type: str = "", headers=None):
                data = body.encode("utf-8")
                self.send_response(status)
                if content_type:
                    self.send_header("Content-Type", content_type)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def multistatus(self, responses: list[str]):
                self.answer(
                    207,
                    f'<?xml version="1.0" encoding="utf-8"?><D:multistatus {NS}>'
                    + "".join(responses) + "</D:multistatus>",
                    'text/xml; charset="utf-8"',
                )

            def body(self) -> str:
                length = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(length).decode("utf-8") if length else ""

            def handle_one(self):
                """Read the request.  None: it was refused and answered."""
                body = self.body()
                self.path = urllib.parse.unquote(self.path)
                fake.requests.append((self.command, self.path, dict(self.headers)))
                if fake.on_request is not None:
                    fake.on_request(self.command, self.path)
                if fake.slow:
                    time.sleep(fake.slow)
                given = self.headers.get("Authorization", "")
                if given.lower().startswith("basic "):
                    user, _, password = base64.b64decode(given[6:]).decode("utf-8").partition(":")
                    fake.sign_ins.append((user, password))
                    if fake.password is None or password == fake.password:
                        return body
                elif fake.password is None:
                    return body
                self.answer(
                    fake.refusal_status, "who are you", "text/plain",
                    {"WWW-Authenticate": 'Basic realm="stand-in"'} if fake.refusal_status == 401 else None,
                )
                return None

            def where(self):
                """(calendar, file name) of the path; either may be None."""
                if not self.path.startswith(fake.home):
                    return None, None
                found = re.match(r"^([^/]+)/([^/]*)$", self.path[len(fake.home):])
                if not found:
                    return None, None
                return fake.calendars.get(found.group(1)), found.group(2) or None

            def do_PROPFIND(self):
                if self.handle_one() is None:
                    return
                depth = self.headers.get("Depth", "0")

                def response(href: str, props: str) -> str:
                    return (
                        f"<D:response><D:href>{href}</D:href><D:propstat><D:prop>{props}</D:prop>"
                        "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
                    )

                account = (
                    "<D:current-user-principal><D:href>/principal/</D:href></D:current-user-principal>"
                    f"<C:calendar-home-set><D:href>{fake.home}</D:href></C:calendar-home-set>"
                ) if fake.discovery in ("root", "well-known") else ""
                # Which addresses say who the user is.
                if fake.discovery == "root":
                    says_who = True
                elif fake.discovery == "well-known":
                    says_who = self.path in (fake.well_known_target, "/principal/")
                else:
                    says_who = False

                def calendar_props(calendar: Calendar) -> str:
                    components = "".join(f'<C:comp name="{name}"/>' for name in calendar.components)
                    return (
                        "<D:resourcetype><D:collection/><C:calendar/></D:resourcetype>"
                        f"<D:displayname>{escape(calendar.name)}</D:displayname>"
                        f"<C:supported-calendar-component-set>{components}"
                        "</C:supported-calendar-component-set>"
                    )

                calendar, filename = self.where()
                if calendar is not None and filename is None:
                    self.multistatus([response(self.path, calendar_props(calendar))])
                elif self.path == fake.home and fake.discovery != "calendar":
                    responses = [response(
                        fake.home, "<D:resourcetype><D:collection/></D:resourcetype>" + account
                    )]
                    if depth != "0":
                        responses += [
                            response(f"{fake.home}{c.slug}/", calendar_props(c))
                            for c in fake.calendars.values()
                        ]
                    self.multistatus(responses)
                elif says_who:
                    self.multistatus([response(
                        self.path, "<D:resourcetype><D:collection/></D:resourcetype>" + account
                    )])
                else:
                    self.answer(404, "not found", "text/plain")

            def do_REPORT(self):
                body = self.handle_one()
                if body is None:
                    return
                calendar, filename = self.where()
                if calendar is None or filename is not None:
                    return self.answer(404)
                if calendar.slug in fake.unreadable:
                    return self.answer(500, "internal error", "text/plain")
                if "prop-filter" in body and not fake.uid_search_works:
                    return self.multistatus([])
                self.multistatus([
                    f"<D:response><D:href>{fake.home}{calendar.slug}/{name}</D:href><D:propstat><D:prop>"
                    f"<D:getetag>{escape(calendar.etag(name))}</D:getetag>"
                    f"<C:calendar-data>{escape(calendar.text(name))}</C:calendar-data>"
                    "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
                    for name in calendar.events
                ])

            def do_GET(self):
                if self.path == "/.well-known/caldav" and fake.discovery == "well-known":
                    # Asked before anyone has signed in: it only says where to go.
                    fake.requests.append((self.command, self.path, dict(self.headers)))
                    return self.answer(301, headers={"Location": fake.well_known_target})
                if self.handle_one() is None:
                    return
                calendar, filename = self.where()
                if calendar is None or filename not in calendar.events:
                    return self.answer(404, "not found", "text/plain")
                self.answer(
                    200, calendar.text(filename), "text/calendar; charset=utf-8",
                    {"ETag": calendar.etag(filename)} if fake.versions else None,
                )

            def do_PUT(self):
                body = self.handle_one()
                if body is None:
                    return
                if fake.before_put is not None:
                    change, fake.before_put = fake.before_put, None
                    change()
                calendar, filename = self.where()
                if calendar is None or filename is None:
                    return self.answer(404)
                if calendar.read_only:
                    return self.answer(403, "forbidden", "text/plain")
                if "PUT" in fake.answers_with:
                    return self.answer(fake.answers_with["PUT"], "not now", "text/plain")
                if "PUT" in fake.sends_on:
                    return self.answer(302, headers={"Location": urllib.parse.quote(self.path)})
                expected = self.headers.get("If-Match")
                exists = filename in calendar.events
                if expected and (not exists or expected != calendar.etag(filename)):
                    return self.answer(412)
                if self.headers.get("If-None-Match") == "*" and exists:
                    return self.answer(412)
                calendar.put(filename, body)
                self.answer(204 if exists else 201, headers={"ETag": calendar.etag(filename)})

            def do_DELETE(self):
                if self.handle_one() is None:
                    return
                if fake.before_delete is not None:
                    change, fake.before_delete = fake.before_delete, None
                    change()
                calendar, filename = self.where()
                if calendar is None or filename not in calendar.events:
                    return self.answer(404, "not found", "text/plain")
                if calendar.read_only:
                    return self.answer(403, "forbidden", "text/plain")
                if "DELETE" in fake.answers_with:
                    return self.answer(fake.answers_with["DELETE"], "not now", "text/plain")
                if "DELETE" in fake.sends_on:
                    return self.answer(302, headers={"Location": urllib.parse.quote(self.path)})
                expected = self.headers.get("If-Match")
                if expected and expected != calendar.etag(filename):
                    return self.answer(412)
                del calendar.events[filename]
                self.answer(204)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        # A client that stopped waiting and hung up is nothing to report.
        self.server.handle_error = lambda request, client_address: None
        self.port = self.server.server_address[1]
        if tls is not None:
            # Encrypted, as a provider's calendar is: reached through the
            # proxy under the provider's name.
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.url = f"http://127.0.0.1:{self.port}/"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def puts(self) -> list[tuple[str, str, dict]]:
        return [request for request in self.requests if request[0] == "PUT"]

    def deletes(self) -> list[tuple[str, str, dict]]:
        return [request for request in self.requests if request[0] == "DELETE"]

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
