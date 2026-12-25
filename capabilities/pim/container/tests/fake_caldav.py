"""A small CalDAV server inside the test process.

It answers what the `caldav` library asks an account for: who the user is,
where the calendars are, which there are, the events of one, and one event
by its address (GET), and it takes an event (PUT) the way iCloud does: with
ETags, `If-Match` and `If-None-Match`.  The capability talks to it over
HTTP with the real library; nothing leaves the machine.
"""

import re
import threading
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
    def __init__(self, *calendars: Calendar) -> None:
        self.calendars = {calendar.slug: calendar for calendar in calendars}
        # Every request as (method, path, headers), for the tests to look at.
        self.requests: list[tuple[str, str, dict]] = []
        # iCloud does not answer a search for a UID reliably.
        self.uid_search_works = False
        # Called once before the next PUT is looked at: a change from elsewhere.
        self.before_put = None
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
                body = self.body()
                fake.requests.append((self.command, self.path, dict(self.headers)))
                return body

            def where(self):
                """(calendar, file name) of the path; either may be None."""
                found = re.match(r"^/cal/([^/]+)/([^/]*)$", self.path)
                if not found:
                    return None, None
                return fake.calendars.get(found.group(1)), found.group(2) or None

            def do_PROPFIND(self):
                self.handle_one()
                depth = self.headers.get("Depth", "0")

                def response(href: str, props: str) -> str:
                    return (
                        f"<D:response><D:href>{href}</D:href><D:propstat><D:prop>{props}</D:prop>"
                        "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
                    )

                account = (
                    "<D:current-user-principal><D:href>/principal/</D:href></D:current-user-principal>"
                    "<C:calendar-home-set><D:href>/cal/</D:href></C:calendar-home-set>"
                )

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
                elif self.path == "/cal/":
                    responses = [response(
                        "/cal/", "<D:resourcetype><D:collection/></D:resourcetype>" + account
                    )]
                    if depth != "0":
                        responses += [
                            response(f"/cal/{c.slug}/", calendar_props(c))
                            for c in fake.calendars.values()
                        ]
                    self.multistatus(responses)
                else:
                    self.multistatus([response(
                        self.path, "<D:resourcetype><D:collection/></D:resourcetype>" + account
                    )])

            def do_REPORT(self):
                body = self.handle_one()
                calendar, filename = self.where()
                if calendar is None or filename is not None:
                    return self.answer(404)
                if "prop-filter" in body and not fake.uid_search_works:
                    return self.multistatus([])
                self.multistatus([
                    f"<D:response><D:href>/cal/{calendar.slug}/{name}</D:href><D:propstat><D:prop>"
                    f"<D:getetag>{escape(calendar.etag(name))}</D:getetag>"
                    f"<C:calendar-data>{escape(calendar.text(name))}</C:calendar-data>"
                    "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
                    for name in calendar.events
                ])

            def do_GET(self):
                self.handle_one()
                calendar, filename = self.where()
                if calendar is None or filename not in calendar.events:
                    return self.answer(404, "not found", "text/plain")
                self.answer(
                    200, calendar.text(filename), "text/calendar; charset=utf-8",
                    {"ETag": calendar.etag(filename)},
                )

            def do_PUT(self):
                body = self.handle_one()
                if fake.before_put is not None:
                    change, fake.before_put = fake.before_put, None
                    change()
                calendar, filename = self.where()
                if calendar is None or filename is None:
                    return self.answer(404)
                if calendar.read_only:
                    return self.answer(403, "forbidden", "text/plain")
                expected = self.headers.get("If-Match")
                exists = filename in calendar.events
                if expected and (not exists or expected != calendar.etag(filename)):
                    return self.answer(412)
                if self.headers.get("If-None-Match") == "*" and exists:
                    return self.answer(412)
                calendar.put(filename, body)
                self.answer(204 if exists else 201, headers={"ETag": calendar.etag(filename)})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def puts(self) -> list[tuple[str, str, dict]]:
        return [request for request in self.requests if request[0] == "PUT"]

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
