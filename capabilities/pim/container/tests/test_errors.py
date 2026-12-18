"""What a tool says when it cannot do what was asked.

A failure the person or Selu can act on comes back with a code of its own
and a plain sentence; anything else comes back as the same generic sentence
and is logged.  Every test here goes through Invoke: what it sees is what
Selu sees.
"""

import json
import logging
import unittest
from unittest import mock

import caldav
import capability_pb2

from tests import CONFIG, point_at, server
from tests.fake_imap import FakeImapServer, Mailbox
from tests.test_calendar import CalendarTest, FakeCalendar

GENERIC = "The requested operation could not be completed."
START = "2026-12-18T14:00:00Z"


class Invoking:
    def error(self, tool, config=CONFIG, **args) -> str:
        """The error a call ends with."""
        response = server.PimCapabilityServicer().Invoke(
            capability_pb2.InvokeRequest(
                tool_name=tool,
                capability_id="pim",
                args_json=json.dumps(args).encode(),
                config_json=json.dumps(config).encode(),
            ),
            None,
        )
        self.assertFalse(response.result_json, tool)
        return response.error

    def stream_error(self, tool, **args) -> str:
        chunks = list(server.PimCapabilityServicer().StreamInvoke(
            capability_pb2.InvokeRequest(
                tool_name=tool,
                capability_id="pim",
                args_json=json.dumps(args).encode(),
                config_json=json.dumps(CONFIG).encode(),
            ),
            mock.Mock(),
        ))
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].done)
        return chunks[0].error

    def logged(self):
        """The log, which the tests otherwise keep quiet."""
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)
        return self.assertLogs("pim", level="WARNING")


class MailErrors(Invoking, unittest.TestCase):
    def setUp(self):
        self.mailbox = Mailbox()
        self.fake = FakeImapServer(self.mailbox)
        self.fake.folders = ["INBOX", "Archive", "Sent Messages"]
        self.addCleanup(self.fake.close)
        point_at(self.fake)

    def test_an_unknown_folder_is_answered_with_the_folders_there_are(self):
        expected = (
            "unknown_folder: The mailbox folder 'Nope' does not exist. "
            "Available folders: INBOX, Archive, Sent Messages."
        )
        self.assertEqual(self.error("check_email", folder="Nope"), expected)
        self.assertEqual(self.error("search_emails", folder="Nope", query="roof"), expected)
        self.assertEqual(self.error("watch_inbox", folder="Nope"), expected)
        self.assertEqual(self.stream_error("watch_inbox", folder="Nope"), expected)

    def test_a_folder_with_a_space_in_its_name_can_be_opened(self):
        self.mailbox.add("Sent earlier")
        response = server.PimCapabilityServicer().Invoke(
            capability_pb2.InvokeRequest(
                tool_name="check_email",
                args_json=json.dumps({"folder": "Sent Messages"}).encode(),
                config_json=json.dumps(CONFIG).encode(),
            ),
            None,
        )
        self.assertEqual(response.error, "")
        self.assertEqual(json.loads(response.result_json)["total"], 1)

    def test_a_folder_that_is_there_and_does_not_open_is_an_internal_failure(self):
        self.fake.broken_folders = {"Archive"}
        with self.logged() as log:
            error = self.error("check_email", folder="Archive")
        self.assertEqual(error, f"check_email_failed: {GENERIC}")
        # What the server said is in the log and nowhere else.
        self.assertIn("server detail", "\n".join(log.output))

    def test_a_date_that_cannot_be_read_is_said(self):
        sentence = "{} could not be read as a date. Use ISO 8601, for example 2026-03-01T09:30:00Z."
        self.assertEqual(
            self.error("check_email", since_date="yesterday"),
            "invalid_date: " + sentence.format("since_date"),
        )
        self.assertEqual(
            self.error("search_emails", since_date="last week"),
            "invalid_date: " + sentence.format("since_date"),
        )
        self.assertEqual(
            self.error("search_emails", before_date="2026-13-45"),
            "invalid_date: " + sentence.format("before_date"),
        )

    def test_a_date_that_is_left_empty_is_no_date(self):
        response = server.PimCapabilityServicer().Invoke(
            capability_pb2.InvokeRequest(
                tool_name="check_email",
                args_json=json.dumps({"since_date": ""}).encode(),
                config_json=json.dumps(CONFIG).encode(),
            ),
            None,
        )
        self.assertEqual(response.error, "")

    def test_refused_credentials_are_said_without_what_the_server_answered(self):
        self.fake.refuse_login = True
        expected = "authentication_failed: iCloud rejected the email address or app-specific password."
        for tool in ("check_email", "get_email", "search_emails", "watch_inbox"):
            with self.subTest(tool=tool):
                error = self.error(tool, email_id="INBOX:77:1")
                self.assertEqual(error, expected)
                self.assertNotIn(CONFIG["APP_PASSWORD"], error)
                self.assertNotIn(CONFIG["EMAIL_ADDRESS"], error)
        self.assertEqual(self.stream_error("watch_inbox"), expected)

    def test_a_mailbox_that_cannot_be_reached_is_said(self):
        self.fake.close()
        expected = "imap_unavailable: The iCloud mailbox could not be reached. Try again later."
        self.assertEqual(self.error("check_email"), expected)
        self.assertEqual(self.error("get_email", email_id="INBOX:77:1"), expected)
        self.assertEqual(self.error("search_emails", query="roof"), expected)
        self.assertEqual(self.error("watch_inbox"), expected)
        self.assertEqual(self.stream_error("watch_inbox"), expected)

    def test_an_email_id_that_is_not_known_is_said(self):
        self.mailbox.add("The only one")
        self.assertEqual(
            self.error("get_email", email_id="INBOX:77:99"),
            "email_not_found: No email with this id is in the folder 'INBOX'. "
            "Use the id of a check_email or search_emails item.",
        )
        not_an_id = (
            "invalid_arguments: email_id is not the id of an email. "
            "Pass the id of a check_email or search_emails item exactly as it was returned."
        )
        self.assertEqual(self.error("get_email", email_id="99"), not_an_id)
        self.assertEqual(self.error("get_email", email_id="offer-1@roofer.example"), not_an_id)
        self.assertEqual(
            self.error("get_email"), "invalid_arguments: An email id is required."
        )

    def test_missing_credentials_are_said(self):
        self.assertEqual(
            self.error("check_email", config={"EMAIL_ADDRESS": "me@icloud.example"}),
            "missing_credentials: The iCloud app-specific password is required.",
        )
        chunks = list(server.PimCapabilityServicer().StreamInvoke(
            capability_pb2.InvokeRequest(tool_name="watch_inbox", config_json=b"{}"),
            mock.Mock(),
        ))
        self.assertEqual(
            chunks[0].error,
            "missing_credentials: The iCloud email address and app-specific password are required.",
        )

    def test_a_reply_id_that_is_not_known_is_said_as_september_defined_it(self):
        error = self.error(
            "send_email", to="jane@example.com", subject="Re", body="Hello",
            reply_to_message_id="12345",
        )
        self.assertEqual(
            error,
            "invalid_reply_message_id: The reply reference must be an RFC Message-ID "
            "returned by get_email.",
        )

    def test_anything_else_keeps_the_generic_sentence_and_is_logged(self):
        self.mailbox.add("One")
        detail = "backend detail about anna@roofer.example"
        for tool, args in (
            ("check_email", {}),
            ("get_email", {"email_id": "INBOX:77:1"}),
            ("search_emails", {"query": "roof"}),
        ):
            with self.subTest(tool=tool):
                with mock.patch.object(server, "email_summary", side_effect=RuntimeError(detail)), \
                        mock.patch.object(server, "get_email_body", side_effect=RuntimeError(detail)), \
                        mock.patch.object(server, "parse_fetch", side_effect=RuntimeError(detail)):
                    with self.logged() as log:
                        error = self.error(tool, **args)
                self.assertEqual(error, f"{tool}_failed: {GENERIC}")
                if tool != "get_email":
                    self.assertIn(detail, "\n".join(log.output))

    def test_a_listener_that_breaks_keeps_the_generic_sentence(self):
        with mock.patch.object(server.InboxWatch, "uids_after", side_effect=RuntimeError("detail")):
            with self.logged() as log:
                self.assertEqual(self.stream_error("watch_inbox"), f"watch_inbox_failed: {GENERIC}")
                self.assertEqual(self.error("watch_inbox"), f"watch_inbox_failed: {GENERIC}")
        self.assertIn("detail", "\n".join(log.output))


class CalendarErrors(Invoking, CalendarTest):
    def test_without_a_calendar_the_setting_and_the_names_are_said(self):
        self.use(FakeCalendar("Home"), FakeCalendar("Work"), FakeCalendar("Reminders", components=["VTODO"]))
        self.assertEqual(
            self.error("create_calendar_event", summary="Review", start=START),
            "calendar_required: No calendar was named and no default calendar is set up. "
            "Pass calendar_name, or set DEFAULT_CALENDAR in the skill's settings. "
            "Available calendars: Home, Work.",
        )

    def test_an_unknown_calendar_is_answered_with_the_calendars_there_are(self):
        self.use(FakeCalendar("Home"), FakeCalendar("Work"))
        self.assertEqual(
            self.error("create_calendar_event", summary="Review", start=START, calendar_name="Nope"),
            "unknown_calendar: The calendar 'Nope' does not exist. Available calendars: Home, Work.",
        )
        self.assertEqual(
            self.error("check_calendar", calendar_name="Nope"),
            "unknown_calendar: The calendar 'Nope' does not exist. Available calendars: Home, Work.",
        )
        self.assertEqual(
            self.error(
                "create_calendar_event", {**CONFIG, "DEFAULT_CALENDAR": "Old"},
                summary="Review", start=START,
            ),
            "unknown_calendar: The default calendar 'Old' set as DEFAULT_CALENDAR in the "
            "skill's settings does not exist. Available calendars: Home, Work.",
        )

    def test_an_account_without_calendars_is_said(self):
        self.use()
        self.assertEqual(
            self.error("create_calendar_event", summary="Review", start=START),
            "no_calendars: This iCloud account has no calendars.",
        )

    def test_what_an_event_needs_is_said(self):
        self.use(FakeCalendar("Home"))
        needs = "invalid_arguments: An event needs a summary and a start."
        self.assertEqual(self.error("create_calendar_event", start=START), needs)
        self.assertEqual(self.error("create_calendar_event", summary="Review"), needs)
        self.assertEqual(
            self.error("check_calendar", days_ahead="soon"),
            "invalid_arguments: days_ahead must be a whole number of days.",
        )

    def test_a_time_that_cannot_be_read_is_said(self):
        home = FakeCalendar("Home")
        self.use(home)
        sentence = "invalid_date: {} could not be read as a date. Use ISO 8601, for example 2026-03-15T14:00:00."
        self.assertEqual(
            self.error("create_calendar_event", summary="Review", start="tomorrow at three"),
            sentence.format("start"),
        )
        self.assertEqual(
            self.error("create_calendar_event", summary="Review", start=START, end="later"),
            sentence.format("end"),
        )
        self.assertEqual(
            self.error("create_calendar_event", summary="Review", start=START, end="2026-12-18T15:00:00"),
            "invalid_date: Give start and end both with a time zone offset or both without.",
        )
        self.assertEqual(home.saved, [])

    def test_an_end_before_the_start_is_said(self):
        home = FakeCalendar("Home")
        self.use(home)
        expected = "invalid_time_range: The end must not be before the start."
        self.assertEqual(
            self.error("create_calendar_event", summary="Review", start=START, end="2026-12-18T13:00:00Z"),
            expected,
        )
        self.assertEqual(
            self.error(
                "create_calendar_event", summary="Trip", start="2026-05-06", end="2026-05-04", all_day=True,
            ),
            expected,
        )
        self.assertEqual(home.saved, [])

    def stop_with(self, exc: Exception) -> None:
        """The CalDAV account answers every call with `exc`."""
        class Client:
            def __init__(self, **kwargs):
                pass

            def principal(self):
                raise exc

        self.addCleanup(setattr, server.caldav, "DAVClient", server.caldav.DAVClient)
        server.caldav.DAVClient = Client

    def test_refused_credentials_are_said_without_what_the_server_answered(self):
        self.stop_with(caldav.lib.error.AuthorizationError(
            url="https://caldav.icloud.com/123456/principal/", reason="Unauthorized"
        ))
        for tool in ("list_calendars", "check_calendar", "create_calendar_event"):
            with self.subTest(tool=tool):
                error = self.error(tool, summary="Review", start=START)
                self.assertEqual(
                    error,
                    "authentication_failed: iCloud rejected the email address or app-specific password.",
                )

    def test_a_calendar_server_that_cannot_be_reached_is_said(self):
        import requests

        self.stop_with(requests.exceptions.ConnectionError("caldav.icloud.com: name not resolved"))
        for tool in ("list_calendars", "check_calendar", "create_calendar_event"):
            with self.subTest(tool=tool):
                self.assertEqual(
                    self.error(tool, summary="Review", start=START),
                    "calendar_unavailable: The iCloud calendar server could not be reached. Try again later.",
                )

    def test_anything_else_keeps_the_generic_sentence_and_is_logged(self):
        self.stop_with(RuntimeError("server said: principal of ben@example.org"))
        for tool in ("list_calendars", "check_calendar", "create_calendar_event"):
            with self.subTest(tool=tool):
                with self.logged() as log:
                    error = self.error(tool, summary="Review", start=START)
                self.assertEqual(error, f"{tool}_failed: {GENERIC}")
                self.assertIn("ben@example.org", "\n".join(log.output))

    def test_an_event_the_server_does_not_take_keeps_the_generic_sentence(self):
        home = FakeCalendar("Home")
        home.save_event = mock.Mock(side_effect=RuntimeError("403 Forbidden <html>quota</html>"))
        self.use(home)
        with self.logged() as log:
            error = self.error("create_calendar_event", summary="Review", start=START)
        self.assertEqual(error, f"create_calendar_event_failed: {GENERIC}")
        self.assertIn("quota", "\n".join(log.output))


if __name__ == "__main__":
    unittest.main()
