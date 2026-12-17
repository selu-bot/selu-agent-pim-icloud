import json
import unittest

import icalendar

from tests import CONFIG, server


class FakeEvent:
    def __init__(self, data: str) -> None:
        self.data = data
        self.url = "https://caldav.example/event.ics"


class FakeCalendar:
    def __init__(self, name: str, events=(), components=("VEVENT",)) -> None:
        self.name = name
        self.url = f"https://caldav.example/{name}/"
        self.events = list(events)
        self.components = list(components)
        self.saved: list[str] = []

    def date_search(self, start, end, expand=True):
        return [FakeEvent(data) for data in self.events]

    def get_supported_components(self):
        return self.components

    def save_event(self, ical: str):
        self.saved.append(ical)
        return FakeEvent(ical)


def ics(*lines: str) -> str:
    return "\r\n".join(
        ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//EN", "BEGIN:VEVENT", *lines,
         "END:VEVENT", "END:VCALENDAR", ""]
    )


class CalendarTest(unittest.TestCase):
    def use(self, *calendars: FakeCalendar) -> None:
        """Stand in for the CalDAV account: nothing leaves the process."""
        class Principal:
            def calendars(self):
                return list(calendars)

        class Client:
            def __init__(self, **kwargs):
                pass

            def principal(self):
                return Principal()

        self.addCleanup(setattr, server.caldav, "DAVClient", server.caldav.DAVClient)
        server.caldav.DAVClient = Client

    def create(self, config=CONFIG, **args):
        return json.loads(server.handle_create_calendar_event(args, config))

    def saved_event(self, calendar: FakeCalendar):
        self.assertEqual(len(calendar.saved), 1)
        parsed = icalendar.Calendar.from_ical(calendar.saved[0])
        return [part for part in parsed.walk() if part.name == "VEVENT"][0]


class CheckCalendar(CalendarTest):
    def test_an_event_carries_what_the_calendar_feed_reads(self):
        self.use(FakeCalendar("Home", [ics(
            "UID:dentist-1",
            "SUMMARY:Dentist",
            "DTSTART:20261218T090000Z",
            "DTEND:20261218T100000Z",
            "LOCATION:Main Street 1",
            "STATUS:CONFIRMED",
            "ATTENDEE;CN=Anna:mailto:Anna@Example.org",
            "ATTENDEE:mailto:ben@example.org",
        )]))
        result = json.loads(server.handle_check_calendar({"days_ahead": 14}, CONFIG))
        event = result["events"][0]
        self.assertEqual(event["id"], "dentist-1")
        self.assertEqual(event["uid"], "dentist-1")
        self.assertEqual(event["status"], "confirmed")
        self.assertEqual(event["attendees"], ["anna@example.org", "ben@example.org"])
        # What it returned before is still there, under the same names.
        self.assertEqual(event["summary"], "Dentist")
        self.assertEqual(event["start"], "2026-12-18T09:00:00+00:00")
        self.assertEqual(event["end"], "2026-12-18T10:00:00+00:00")
        self.assertEqual(event["location"], "Main Street 1")
        self.assertEqual(event["calendar"], "Home")
        self.assertFalse(event["all_day"])

    def test_each_occurrence_of_a_repeating_event_has_its_own_id(self):
        self.use(FakeCalendar("Home", [
            ics("UID:run-1", "SUMMARY:Run", "DTSTART:20261218T070000Z", "DTEND:20261218T080000Z",
                "RECURRENCE-ID:20261218T070000Z"),
            ics("UID:run-1", "SUMMARY:Run", "DTSTART:20261219T070000Z", "DTEND:20261219T080000Z",
                "RECURRENCE-ID:20261219T070000Z"),
        ]))
        events = json.loads(server.handle_check_calendar({}, CONFIG))["events"]
        self.assertEqual([event["uid"] for event in events], ["run-1", "run-1"])
        self.assertEqual(len({event["id"] for event in events}), 2)
        self.assertEqual(events[0]["id"], "run-1@2026-12-18T07:00:00+00:00")

    def test_an_event_without_a_uid_or_attendees_still_reads(self):
        self.use(FakeCalendar("Home", [ics("SUMMARY:Loose", "DTSTART;VALUE=DATE:20261220")]))
        first = json.loads(server.handle_check_calendar({}, CONFIG))["events"][0]
        second = json.loads(server.handle_check_calendar({}, CONFIG))["events"][0]
        self.assertTrue(first["id"].startswith("no-uid-"))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["attendees"], [])
        self.assertEqual(first["status"], "")
        self.assertTrue(first["all_day"])


class CreateEvent(CalendarTest):
    def test_a_named_calendar_wins_as_before(self):
        home, work = FakeCalendar("Home"), FakeCalendar("Work")
        self.use(home, work)
        result = self.create(
            {**CONFIG, "DEFAULT_CALENDAR": "Home"},
            summary="Review", start="2026-12-18T14:00:00", end="2026-12-18T15:00:00",
            calendar_name="Work",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["calendar"], "Work")
        self.assertEqual(home.saved, [])
        event = self.saved_event(work)
        # A time without an offset stays a local time, as before.
        self.assertIsNone(event["DTSTART"].dt.tzinfo)
        self.assertEqual(str(event["UID"]), result["uid"])

    def test_without_a_name_the_default_calendar_from_setup_is_used(self):
        home, work = FakeCalendar("Home"), FakeCalendar("Work")
        self.use(home, work)
        result = self.create(
            {**CONFIG, "DEFAULT_CALENDAR": "work"},
            summary="Review", start="2026-12-18T14:00:00Z", end="2026-12-18T15:00:00Z",
        )
        self.assertEqual(result["calendar"], "Work")
        self.assertEqual(len(work.saved), 1)

    def test_without_a_name_or_a_default_nothing_is_guessed(self):
        home, work = FakeCalendar("Home"), FakeCalendar("Work")
        self.use(home, work)
        with self.assertRaises(server.ToolFailure) as raised:
            self.create(summary="Review", start="2026-12-18T14:00:00Z")
        self.assertEqual(raised.exception.code, "calendar_required")
        self.assertIn("DEFAULT_CALENDAR", raised.exception.public_message)
        self.assertIn("Home", raised.exception.public_message)
        self.assertEqual(home.saved + work.saved, [])

    def test_a_single_calendar_needs_no_default_and_a_reminders_list_is_not_one(self):
        home = FakeCalendar("Home")
        reminders = FakeCalendar("Reminders", components=("VTODO",))
        self.use(reminders, home)
        result = self.create(summary="Review", start="2026-12-18T14:00:00Z")
        self.assertEqual(result["calendar"], "Home")
        self.assertEqual(reminders.saved, [])

    def test_times_as_the_server_hands_them_over_are_kept_as_points_in_time(self):
        """Selu passes times as UTC, and leaves out what nobody gave."""
        home = FakeCalendar("Home")
        self.use(home)
        result = self.create(summary="Call", start="2026-12-18T13:00:00.000Z")
        self.assertTrue(result["ok"], result)
        event = self.saved_event(home)
        self.assertEqual(event["DTSTART"].dt.isoformat(), "2026-12-18T13:00:00+00:00")
        # No end given: it lasts an hour.
        self.assertEqual(event["DTEND"].dt.isoformat(), "2026-12-18T14:00:00+00:00")

    def test_all_day_arrives_as_text_and_means_the_users_day(self):
        home = FakeCalendar("Home")
        self.use(home)
        # The start of 4 May in Berlin, written as UTC.
        result = self.create(summary="Holiday", start="2026-05-03T22:00:00Z", all_day="true")
        self.assertTrue(result["ok"], result)
        event = self.saved_event(home)
        self.assertEqual(event["DTSTART"].dt.isoformat(), "2026-05-04")
        self.assertEqual(event["DTEND"].dt.isoformat(), "2026-05-05")

        # West of UTC the same day starts later, not earlier.
        home.saved.clear()
        self.create(summary="Holiday", start="2026-05-04T07:00:00Z", all_day=True)
        self.assertEqual(self.saved_event(home)["DTSTART"].dt.isoformat(), "2026-05-04")

        # "false" as text is not all-day.
        home.saved.clear()
        self.create(summary="Call", start="2026-05-04T07:00:00Z", all_day="false")
        self.assertEqual(self.saved_event(home)["DTSTART"].dt.isoformat(), "2026-05-04T07:00:00+00:00")

    def test_an_all_day_event_given_as_dates_is_unchanged(self):
        home = FakeCalendar("Home")
        self.use(home)
        self.create(summary="Trip", start="2026-05-04", end="2026-05-06", all_day=True,
                    calendar_name="Home")
        event = self.saved_event(home)
        self.assertEqual(event["DTSTART"].dt.isoformat(), "2026-05-04")
        # The end the user names is the last day; the calendar wants the day after.
        self.assertEqual(event["DTEND"].dt.isoformat(), "2026-05-07")

    def test_what_is_still_required_is_said_plainly(self):
        self.use(FakeCalendar("Home"))
        def code(**args):
            with self.assertRaises(server.ToolFailure) as raised:
                self.create(**args)
            return raised.exception.code

        self.assertEqual(code(start="2026-05-04T07:00:00Z"), "invalid_arguments")
        self.assertEqual(code(summary="x"), "invalid_arguments")
        self.assertEqual(
            code(summary="x", start="2026-05-04T07:00:00Z", end="2026-05-04T09:00:00"),
            "invalid_date",
        )
        self.assertEqual(
            code(summary="x", start="2026-05-04T07:00:00Z", calendar_name="Nope"),
            "unknown_calendar",
        )


if __name__ == "__main__":
    unittest.main()
