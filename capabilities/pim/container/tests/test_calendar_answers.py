"""A calendar server that does not answer, and a calendar that cannot be
read: neither may look like an empty week, and neither may hold a call
for ever.

Against the small calendar server inside the test process (`fake_caldav`),
through the real `caldav` library."""

import time
from unittest import mock

from tests import server
from tests.test_calendar_reminders import DAY, WithCalendarServer, plain


class ACalendarThatCannotBeRead(WithCalendarServer):
    def setUp(self):
        super().setUp()
        self.home.put("dentist-1.ics", plain(
            "UID:dentist-1", "SUMMARY:Zahnarzt", f"DTSTART:{DAY}T130000Z", f"DTEND:{DAY}T140000Z"))
        self.work.put("review-1.ics", plain(
            "UID:review-1", "SUMMARY:Review", f"DTSTART:{DAY}T150000Z", f"DTEND:{DAY}T160000Z"))

    def result(self, **args) -> dict:
        import json
        return json.loads(server.handle_check_calendar({"days_ahead": 14, **args}, self.config))

    def test_every_calendar_that_answers_is_listed_and_nothing_is_said(self):
        result = self.result()
        self.assertEqual([event["summary"] for event in result["events"]], ["Zahnarzt", "Review"])
        self.assertNotIn("calendars_not_read", result)
        self.assertNotIn("note", result)

    def test_a_calendar_that_fails_is_named_with_the_reason(self):
        self.fake.unreadable = {"work"}
        result = self.result()
        # What could be read is there ...
        self.assertEqual([event["summary"] for event in result["events"]], ["Zahnarzt"])
        self.assertEqual(result["total"], 1)
        # ... and what could not is said, by name and with why.
        self.assertEqual(
            result["calendars_not_read"],
            [{"calendar": "Work", "reason": "the server answered with an error"}],
        )
        self.assertEqual(
            result["note"],
            "These calendars could not be read just now, so their events are missing from this "
            "list: Work (the server answered with an error). Say so.",
        )

    def test_a_list_of_reminders_is_not_a_calendar_that_failed(self):
        # It holds no events and is not asked for any.
        self.fake.unreadable = {"tasks"}
        self.assertNotIn("calendars_not_read", self.result())

    def test_when_no_calendar_answers_it_is_a_failure_not_an_empty_week(self):
        self.fake.unreadable = {"home", "work"}
        failure = self.fails(self.result)
        self.assertEqual(failure.code, "check_calendar_failed")

    def test_the_one_calendar_that_was_asked_for_and_failed_is_a_failure(self):
        self.fake.unreadable = {"work"}
        self.assertEqual(self.fails(self.result, calendar_name="Work").code, "check_calendar_failed")
        self.assertEqual(len(self.result(calendar_name="Home")["events"]), 1)

    def test_the_reason_is_in_a_few_words_and_never_what_the_server_said(self):
        import caldav
        import requests

        Refused = caldav.lib.error.AuthorizationError
        for exc, words in (
            (Refused(url="https://caldav.example/123456/secret/", reason="Forbidden"),
             "the server refused access to it"),
            (caldav.lib.error.NotFoundError("https://caldav.example/123456/gone/"),
             "the server no longer finds it"),
            (requests.exceptions.ReadTimeout("read timed out"), "the server did not answer in time"),
            (requests.exceptions.ConnectionError("caldav.example: name not resolved"),
             "the server could not be reached"),
            (caldav.lib.error.ReportError("500 at https://caldav.example/123456/"),
             "the server answered with an error"),
            (ValueError("unexpected <xml>"), "its answer could not be read"),
        ):
            with self.subTest(exc=type(exc).__name__):
                self.assertEqual(server.why_not_read(exc), words)


class AServerThatDoesNotAnswer(WithCalendarServer):
    def test_the_calendar_server_gets_a_limited_time(self):
        self.assertEqual(server.CALDAV_TIMEOUT_SECONDS, 30)
        self.fake.slow = 3.0
        with mock.patch.object(server, "CALDAV_TIMEOUT_SECONDS", 0.5):
            for call, args in (
                (server.handle_list_calendars, {}),
                (server.handle_check_calendar, {}),
                (server.handle_create_calendar_event, {"summary": "Review", "start": "2027-01-12T10:00:00"}),
                (server.handle_update_calendar_event, {"event_id": "review-1", "summary": "Review 2"}),
                (server.handle_delete_calendar_event,
                 {"event_id": "review-1", "summary": "Review", "start": "2027-01-12T10:00:00"}),
            ):
                with self.subTest(call=call.__name__):
                    started = time.monotonic()
                    with self.assertRaises(server.ToolFailure) as raised:
                        call(args, self.config)
                    # It ended because the time was up, not because the server answered.
                    self.assertLess(time.monotonic() - started, 2.5)
                    self.assertEqual(raised.exception.code, "calendar_unavailable")
                    self.assertIn("could not be reached", raised.exception.public_message)
