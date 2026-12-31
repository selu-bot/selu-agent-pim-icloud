"""Deleting a calendar event: one event, one date of a repeating event,
the whole series - and everything that must leave the calendar as it is.

The tool talks over HTTP, through the real `caldav` library, to the small
calendar server inside the test process (`fake_caldav`).  What is deleted
there is gone, as on a real server; nothing leaves the machine.
"""

import json
import os
import re
import unittest
from datetime import date, datetime, timedelta, timezone

import capability_pb2
import yaml

import caltext
from tests import server
from tests.fake_caldav import Calendar
from tests.test_calendar_reminders import DAY, NEXT_WEEK, TRAINING, UID, WithCalendarServer, events_of, plain

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
TOOL = "delete_calendar_event"

SOON = datetime.strptime(DAY, "%Y%m%d").date()


def day(offset: int) -> str:
    return (SOON + timedelta(days=offset)).strftime("%Y%m%d")


DENTIST = plain(
    "UID:dentist-1", "SUMMARY:Zahnarzt Dr. Müller", f"DTSTART:{DAY}T130000Z", f"DTEND:{DAY}T140000Z",
    "LOCATION:Königstraße 12",
)
HOLIDAY = plain(
    "UID:holiday-1", "SUMMARY:Urlaub", f"DTSTART;VALUE=DATE:{day(5)}", f"DTEND;VALUE=DATE:{day(9)}",
)
# Every day at 07:00 UTC, five times.
STANDUP = plain(
    "UID:standup-1", "SUMMARY:Standup", f"DTSTART:{DAY}T070000Z", f"DTEND:{DAY}T071500Z",
    "RRULE:FREQ=DAILY;COUNT=5",
)
# The bins, every second week, all day, with no end.
BINS = plain(
    "UID:bins-1", "SUMMARY:Papiertonne", f"DTSTART;VALUE=DATE:{DAY}", f"DTEND;VALUE=DATE:{day(1)}",
    "RRULE:FREQ=WEEKLY;INTERVAL=2",
)
# Twice, at a time on the wall with no zone.
TWICE = plain(
    "UID:twice-1", "SUMMARY:Elternsprechtag", f"DTSTART:{DAY}T160000", f"DTEND:{DAY}T170000",
    "RRULE:FREQ=WEEKLY;COUNT=2",
)
TEAM_MEETING = plain(
    "UID:team-1", "SUMMARY:Team meeting", f"DTSTART:{DAY}T090000Z", f"DTEND:{DAY}T100000Z",
)
TEAM_WEEKLY = plain(
    "UID:team-2", "SUMMARY:Team weekly", f"DTSTART:{DAY}T110000Z", f"DTEND:{DAY}T120000Z",
    "RRULE:FREQ=WEEKLY;COUNT=4",
)


class Deleting(WithCalendarServer):
    def setUp(self):
        super().setUp()
        # A calendar someone else shares for reading only.
        self.team = Calendar("team", "Team", read_only=True)
        self.fake.calendars["team"] = self.team
        self.home.put("dentist-1.ics", DENTIST)
        self.home.put("holiday-1.ics", HOLIDAY)
        self.home.put("bins-1.ics", BINS)
        self.home.put("twice-1.ics", TWICE)
        self.work.put(f"{UID}.ics", TRAINING)
        self.work.put("standup-1.ics", STANDUP)
        self.team.put("team-1.ics", TEAM_MEETING)
        self.team.put("team-2.ics", TEAM_WEEKLY)

    def delete(self, **args):
        return json.loads(server.handle_delete_calendar_event(args, self.config))

    def listed(self, title: str, days_ahead: int = 80) -> list:
        """The entries of check_calendar with this title, soonest first."""
        return [event for event in self.check(days_ahead=days_ahead) if event["summary"] == title]

    def named(self, event: dict, **more) -> dict:
        """The arguments that name an entry of check_calendar."""
        return {
            "event_id": event["id"], "summary": event["summary"], "start": event["start"],
            "calendar_name": event["calendar"], **more,
        }

    def writes(self) -> list:
        return [(method, path) for method, path, _ in self.fake.requests if method in ("PUT", "DELETE")]

    def assertNothingDeleted(self, before: dict):
        self.assertEqual(self.writes_that_worked(), before)

    def writes_that_worked(self) -> dict:
        return {
            calendar.slug: {name: text for name, (text, _) in calendar.events.items()}
            for calendar in self.fake.calendars.values()
        }


class OneEvent(Deleting):
    def test_an_event_is_deleted_and_the_result_says_which(self):
        event = self.listed("Zahnarzt Dr. Müller")[0]
        self.assertFalse(event["repeats"])
        result = self.delete(**self.named(event))
        self.assertEqual(
            {key: result[key] for key in ("ok", "deleted", "summary", "start", "calendar", "uid")},
            {"ok": True, "deleted": "event", "summary": "Zahnarzt Dr. Müller", "start": event["start"],
             "calendar": "Home", "uid": "dentist-1"},
        )
        self.assertEqual(result["message"], "The event was deleted. It cannot be brought back from here.")
        self.assertNotIn("invited", result)
        self.assertNotIn("dentist-1.ics", self.home.events)
        self.assertEqual(self.listed("Zahnarzt Dr. Müller"), [])
        # Nothing else went.
        self.assertEqual(sorted(self.home.events), ["bins-1.ics", "holiday-1.ics", "twice-1.ics"])
        self.assertEqual(len(self.work.events), 2)
        # Asked for by its address, and only if nobody changed it since.
        self.assertEqual(self.writes(), [("DELETE", "/cal/home/dentist-1.ics")])
        self.assertEqual(self.fake.deletes()[0][2].get("If-Match"), '"home-dentist-1.ics-1"')

    def test_an_all_day_event_is_deleted(self):
        event = self.listed("Urlaub")[0]
        result = self.delete(**self.named(event))
        self.assertEqual((result["deleted"], result["start"]), ("event", event["start"]))
        self.assertNotIn("holiday-1.ics", self.home.events)

    def test_the_calendar_may_be_left_out_and_every_calendar_is_looked_through(self):
        event = self.listed("Zahnarzt Dr. Müller")[0]
        named = self.named(event)
        del named["calendar_name"]
        self.assertEqual(self.delete(**named)["calendar"], "Home")

    def test_an_event_kept_under_another_file_name_is_found(self):
        self.work.put("some-other-name.ics", plain(
            "UID:web-77@example.org", "SUMMARY:Review", f"DTSTART:{DAY}T100000Z", f"DTEND:{DAY}T110000Z"))
        result = self.delete(**self.named(self.listed("Review")[0]))
        self.assertEqual(result["deleted"], "event")
        self.assertNotIn("some-other-name.ics", self.work.events)

    def test_invited_people_are_mentioned(self):
        self.home.put("dinner-1.ics", plain(
            "UID:dinner-1", "SUMMARY:Dinner", f"DTSTART:{DAY}T190000Z", f"DTEND:{DAY}T210000Z",
            "ORGANIZER:mailto:me@home.example", "ATTENDEE:mailto:anna@example.org",
            "ATTENDEE:mailto:ben@example.org",
        ))
        result = self.delete(**self.named(self.listed("Dinner")[0]))
        self.assertEqual(result["invited"], 2)
        self.assertIn("Other people were invited", result["message"])

    def test_the_tool_answers_through_invoke_with_a_result_selu_can_read(self):
        event = self.listed("Zahnarzt Dr. Müller")[0]
        response = server.PimCapabilityServicer().Invoke(
            capability_pb2.InvokeRequest(
                tool_name=TOOL, capability_id="pim",
                # What Selu's own arguments look like when they reach a tool.
                args_json=json.dumps(self.named(event)).encode(),
                config_json=json.dumps(self.config).encode(),
            ),
            None,
        )
        self.assertEqual(response.error, "")
        result = json.loads(response.result_json)
        self.assertEqual(result["deleted"], "event")
        # Nothing to take it back with is offered: there is nothing.
        self.assertNotIn("undo", result)


class ARepeatingEvent(Deleting):
    def test_one_date_goes_and_the_series_stays(self):
        dates = self.listed("Training")
        self.assertEqual(len(dates), 10)
        self.assertTrue(all(entry["repeats"] for entry in dates))
        third = dates[2]
        before = self.work.text(f"{UID}.ics")

        result = self.delete(**self.named(third, scope="this_occurrence"))

        self.assertEqual(
            {key: result[key] for key in ("ok", "deleted", "summary", "start", "calendar", "series_continues")},
            {"ok": True, "deleted": "occurrence", "summary": "Training", "start": third["start"],
             "calendar": "Work", "series_continues": True},
        )
        self.assertIn("Only the date at", result["message"])
        self.assertIn("the other dates of the repeating event stay", result["message"])
        after = self.work.text(f"{UID}.ics")
        # The date is excluded the way the event writes its own start.
        self.assertIn(f"EXDATE;TZID=Europe/Berlin:{day(14)}T180000\r\n", after)
        # Everything else is as it was written: the rule, the place, the
        # invited person, the alarms, the date that was moved on its own.
        self.assertRestUntouched(before, after, touched=("LAST-MODIFIED",))
        self.assertEqual(len(events_of(after)), 2)
        # Nine dates are left, and the one that went is not among them.
        left = self.listed("Training")
        self.assertEqual(len(left), 9)
        self.assertNotIn(third["start"], [entry["start"] for entry in left])
        self.assertEqual([entry["start"] for entry in left], [e["start"] for e in dates if e is not third])
        # Written back to where it was, and only if nobody changed it since.
        self.assertEqual(self.writes(), [("PUT", f"/cal/work/{UID}.ics")])
        self.assertEqual(self.fake.puts()[0][2].get("If-Match"), f'"work-{UID}.ics-1"')

    def test_a_date_that_was_moved_on_its_own_goes_with_what_was_changed_for_it(self):
        moved = self.listed("Training")[1]
        # It takes place at 18:30 that week, not at 18:00.
        self.assertIn("T18:30:00", moved["start"])
        result = self.delete(**self.named(moved, scope="this_occurrence"))
        self.assertEqual((result["deleted"], result["start"]), ("occurrence", moved["start"]))
        after = self.work.text(f"{UID}.ics")
        # The date it would have been on is excluded, and its own entry is gone.
        self.assertIn(f"EXDATE;TZID=Europe/Berlin:{NEXT_WEEK}T180000\r\n", after)
        self.assertNotIn("RECURRENCE-ID", after)
        self.assertNotIn("Sportplatz", after)
        self.assertEqual(len(events_of(after)), 1)
        self.assertEqual(len(self.listed("Training")), 9)

    def test_two_dates_can_go_one_after_the_other(self):
        dates = self.listed("Training")
        self.delete(**self.named(dates[3], scope="this_occurrence"))
        self.delete(**self.named(dates[5], scope="this_occurrence"))
        after = self.work.text(f"{UID}.ics")
        self.assertEqual(after.count("EXDATE;TZID=Europe/Berlin:"), 2)
        self.assertEqual(len(self.listed("Training")), 8)

    def test_the_whole_series_goes_only_when_that_is_said(self):
        first = self.listed("Training")[0]
        result = self.delete(**self.named(first, scope="whole_series"))
        self.assertEqual(
            {key: result[key] for key in ("ok", "deleted", "summary", "calendar", "repeated")},
            {"ok": True, "deleted": "series", "summary": "Training", "calendar": "Work",
             "repeated": "every week, 10 times in all"},
        )
        self.assertIn("with every date, past and coming", result["message"])
        # An invited person is on it.
        self.assertEqual(result["invited"], 1)
        self.assertNotIn(f"{UID}.ics", self.work.events)
        self.assertEqual(self.listed("Training"), [])
        self.assertEqual(self.writes(), [("DELETE", f"/cal/work/{UID}.ics")])

    def test_without_a_scope_nothing_is_deleted_and_the_answer_says_what_was_found(self):
        before = self.writes_that_worked()
        third = self.listed("Training")[2]
        failure = self.fails(self.delete, **self.named(third))
        self.assertEqual(failure.code, "scope_required")
        said = failure.public_message
        self.assertIn("'Training', which repeats every week, 10 times in all, in the calendar 'Work'", said)
        self.assertIn("is a repeating event. Nothing was deleted.", said)
        # The dates that come next, and the one that was asked about.
        self.assertIn("Its next dates: ", said)
        self.assertIn(f"only the date at {third['start']} is to go or the whole series", said)
        self.assertIn("Never choose whole_series yourself", said)
        self.assertEqual(self.writes(), [])
        self.assertNothingDeleted(before)

    def test_the_id_of_the_series_without_a_date_does_not_delete_the_series(self):
        # As create_calendar_event returns it, or update: the bare UID.
        before = self.writes_that_worked()
        first = self.listed("Training")[0]
        failure = self.fails(
            self.delete, event_id=UID, summary="Training", start=first["start"], calendar_name="Work"
        )
        self.assertEqual(failure.code, "scope_required")
        self.assertNothingDeleted(before)

    def test_a_scope_nobody_knows_deletes_nothing(self):
        before = self.writes_that_worked()
        for scope in ("all", "everything", "future", "this and following", True):
            with self.subTest(scope=scope):
                failure = self.fails(self.delete, **self.named(self.listed("Training")[0], scope=scope))
                self.assertEqual(failure.code, "invalid_arguments")
        self.assertEqual(self.fake.requests, [r for r in self.fake.requests if r[0] not in ("PUT", "DELETE")])
        self.assertNothingDeleted(before)

    def test_a_date_the_event_does_not_take_place_on_is_not_deleted(self):
        before = self.writes_that_worked()
        tuesday = self.listed("Training")[0]
        wrong = (caltext.read_when(tuesday["start"]) + timedelta(days=1)).isoformat()
        for scope in ("this_occurrence", "whole_series", None):
            with self.subTest(scope=scope):
                failure = self.fails(
                    self.delete, event_id=UID, summary="Training", start=wrong,
                    calendar_name="Work", **({"scope": scope} if scope else {}),
                )
                self.assertEqual(failure.code, "occurrence_not_found")
                self.assertIn(f"does not take place at {wrong}", failure.public_message)
                self.assertIn("Nothing was deleted.", failure.public_message)
                self.assertIn(tuesday["start"], failure.public_message)
        # The date a moved occurrence was moved away from is none either.
        moved_from = caltext.read_when(self.listed("Training")[1]["start"]).replace(minute=0).isoformat()
        failure = self.fails(
            self.delete, event_id=UID, summary="Training", start=moved_from,
            calendar_name="Work", scope="this_occurrence",
        )
        self.assertEqual(failure.code, "occurrence_not_found")
        self.assertNothingDeleted(before)

    def test_the_start_in_the_id_and_the_start_that_is_passed_must_be_the_same_date(self):
        before = self.writes_that_worked()
        dates = self.listed("Training")
        failure = self.fails(
            self.delete, event_id=dates[0]["id"], summary="Training", start=dates[4]["start"],
            calendar_name="Work", scope="this_occurrence",
        )
        self.assertEqual(failure.code, "invalid_arguments")
        self.assertNothingDeleted(before)

    def test_an_all_day_date_is_excluded_as_a_day(self):
        dates = self.listed("Papiertonne")
        result = self.delete(**self.named(dates[1], scope="this_occurrence"))
        self.assertEqual((result["deleted"], result["start"]), ("occurrence", dates[1]["start"]))
        self.assertIn(f"EXDATE;VALUE=DATE:{day(14)}\r\n", self.home.text("bins-1.ics"))
        self.assertNotIn(dates[1]["start"], [entry["start"] for entry in self.listed("Papiertonne")])
        self.assertEqual(len(self.listed("Papiertonne")), len(dates) - 1)

    def test_a_date_in_utc_and_a_date_on_the_wall_are_excluded_as_they_are_written(self):
        standup = self.listed("Standup")
        self.delete(**self.named(standup[3], scope="this_occurrence"))
        self.assertIn(f"EXDATE:{day(3)}T070000Z\r\n", self.work.text("standup-1.ics"))
        self.assertEqual(len(self.listed("Standup")), 4)

        twice = self.listed("Elternsprechtag")
        self.delete(**self.named(twice[1], scope="this_occurrence"))
        self.assertIn(f"EXDATE:{day(7)}T160000\r\n", self.home.text("twice-1.ics"))
        self.assertEqual(len(self.listed("Elternsprechtag")), 1)

    def test_when_the_last_date_goes_the_event_goes(self):
        twice = self.listed("Elternsprechtag")
        first = self.delete(**self.named(twice[0], scope="this_occurrence"))
        self.assertTrue(first["series_continues"])
        last = self.delete(**self.named(twice[1], scope="this_occurrence"))
        self.assertEqual((last["deleted"], last["series_continues"]), ("occurrence", False))
        self.assertIn("It was the last date of the repeating event, so the event is gone.", last["message"])
        self.assertNotIn("twice-1.ics", self.home.events)

    def test_the_rule_of_a_series_is_said_in_words(self):
        for text, uid, words in (
            (TRAINING, UID, "every week, 10 times in all"),
            (BINS, "bins-1", "every 2 weeks with no end"),
            (STANDUP, "standup-1", "every day, 5 times in all"),
            (plain("UID:u", "SUMMARY:x", f"DTSTART:{DAY}T100000Z", "RRULE:FREQ=MONTHLY;UNTIL=20301231T000000Z"),
             "u", "every month until 2030-12-31"),
            (plain("UID:u", "SUMMARY:x", f"DTSTART:{DAY}T100000Z", f"RDATE:{day(3)}T100000Z"),
             "u", "on several dates"),
        ):
            with self.subTest(words=words):
                series = caltext.Series(text, uid)
                self.assertTrue(series.repeats)
                self.assertEqual(series.rule, words)
        self.assertFalse(caltext.Series(DENTIST, "dentist-1").repeats)


class WhatIsNamedIsWhatGoes(Deleting):
    """The person is asked with the event's title, start and calendar.
    An event that is not that one is never deleted under its name."""

    def test_another_title_deletes_nothing_and_the_answer_names_the_event_that_is_there(self):
        before = self.writes_that_worked()
        event = self.listed("Zahnarzt Dr. Müller")[0]
        failure = self.fails(self.delete, **{**self.named(event), "summary": "Friseur"})
        self.assertEqual(failure.code, "event_mismatch")
        self.assertEqual(
            failure.public_message,
            f"The event with this id is 'Zahnarzt Dr. Müller' on {event['start']}, in the calendar "
            "'Home', not 'Friseur'. Nothing was deleted. Look at the calendar again and pass the "
            "summary and the start of the event that is meant.",
        )
        self.assertEqual(self.writes(), [])
        self.assertNothingDeleted(before)

    def test_another_start_deletes_nothing(self):
        before = self.writes_that_worked()
        event = self.listed("Zahnarzt Dr. Müller")[0]
        other = (caltext.read_when(event["start"]) + timedelta(hours=2)).isoformat()
        failure = self.fails(self.delete, **{**self.named(event), "start": other})
        self.assertEqual(failure.code, "event_mismatch")
        self.assertIn(f"it does not start at {other}", failure.public_message)
        self.assertNothingDeleted(before)

    def test_another_calendar_deletes_nothing(self):
        before = self.writes_that_worked()
        event = self.listed("Zahnarzt Dr. Müller")[0]
        failure = self.fails(self.delete, **{**self.named(event), "calendar_name": "Work"})
        self.assertEqual(failure.code, "event_not_found")
        self.assertIn("in the calendar 'Work'", failure.public_message)
        failure = self.fails(self.delete, **{**self.named(event), "calendar_name": "Garden"})
        self.assertEqual(failure.code, "unknown_calendar")
        self.assertNothingDeleted(before)

    def test_title_and_start_must_be_passed(self):
        before = self.writes_that_worked()
        event = self.listed("Zahnarzt Dr. Müller")[0]
        for missing in ("summary", "start"):
            with self.subTest(missing=missing):
                named = self.named(event)
                del named[missing]
                failure = self.fails(self.delete, **named)
                self.assertEqual(failure.code, "invalid_arguments")
        self.assertEqual(self.fails(self.delete, summary="Zahnarzt", start=event["start"]).code, "invalid_arguments")
        self.assertEqual(
            self.fails(self.delete, **{**self.named(event), "start": "next Tuesday"}).code, "invalid_date"
        )
        self.assertNothingDeleted(before)

    def test_the_title_is_compared_as_a_person_reads_it(self):
        event = self.listed("Zahnarzt Dr. Müller")[0]
        result = self.delete(**{**self.named(event), "summary": "  zahnarzt  dr. MÜLLER "})
        self.assertEqual(result["deleted"], "event")

    def test_the_start_may_be_written_in_another_zone_or_as_the_day(self):
        event = self.listed("Zahnarzt Dr. Müller")[0]
        moment = caltext.read_when(event["start"])
        elsewhere = moment.astimezone(timezone(timedelta(hours=1))).isoformat()
        self.assertEqual(self.delete(**{**self.named(event), "start": elsewhere})["deleted"], "event")
        self.home.put("dentist-1.ics", DENTIST)
        self.assertEqual(
            self.delete(**{**self.named(event), "start": moment.date().isoformat()})["deleted"], "event"
        )

    def test_an_id_that_is_in_two_calendars_needs_the_calendar(self):
        self.work.put("dentist-1.ics", DENTIST)
        before = self.writes_that_worked()
        event = self.listed("Zahnarzt Dr. Müller")[0]
        named = self.named(event)
        del named["calendar_name"]
        failure = self.fails(self.delete, **named)
        self.assertEqual(failure.code, "calendar_required")
        self.assertIn("more than one calendar: Home, Work. Nothing was deleted.", failure.public_message)
        self.assertNothingDeleted(before)
        self.assertEqual(self.delete(**named, calendar_name="Work")["calendar"], "Work")
        self.assertIn("dentist-1.ics", self.home.events)
        self.assertNotIn("dentist-1.ics", self.work.events)


class WhenItCannotBeDeleted(Deleting):
    def test_an_event_that_is_not_there_is_said(self):
        before = self.writes_that_worked()
        failure = self.fails(
            self.delete, event_id="no-such-event", summary="Zahnarzt", start=f"{SOON.isoformat()}T13:00:00Z"
        )
        self.assertEqual(failure.code, "event_not_found")
        self.assertEqual(
            failure.public_message,
            "No event with this id was found. Nothing was deleted. Use the id of an event as "
            "check_calendar returns it; an event further away than check_calendar's days_ahead is "
            "listed with a larger days_ahead.",
        )
        self.assertEqual(self.writes(), [])
        self.assertNothingDeleted(before)
        # An id check_calendar makes up for an event without one is none.
        self.assertEqual(
            self.fails(self.delete, event_id="no-uid-abc", summary="x", start="2027-01-01").code,
            "invalid_arguments",
        )

    def test_a_calendar_that_can_only_be_read_is_said(self):
        before = self.writes_that_worked()
        failure = self.fails(self.delete, **self.named(self.listed("Team meeting")[0]))
        self.assertEqual(failure.code, "event_not_deletable")
        said = failure.public_message
        self.assertIn("'Team meeting'", said)
        self.assertIn("in the calendar 'Team'", said)
        self.assertIn("the calendar can only be read (a subscribed calendar, or one someone else shares", said)
        self.assertIn("Nothing was deleted.", said)
        # One date of a series in such a calendar, and the series itself.
        weekly = self.listed("Team weekly")[1]
        for scope in ("this_occurrence", "whole_series"):
            with self.subTest(scope=scope):
                self.assertEqual(
                    self.fails(self.delete, **self.named(weekly, scope=scope)).code, "event_not_deletable"
                )
        self.assertNothingDeleted(before)

    def test_a_server_that_refuses_is_said_with_what_it_answered(self):
        before = self.writes_that_worked()
        for status in (500, 503, 507):
            with self.subTest(status=status):
                self.fake.answers_with = {"DELETE": status, "PUT": status}
                failure = self.fails(self.delete, **self.named(self.listed("Zahnarzt Dr. Müller")[0]))
                self.assertEqual(failure.code, "delete_refused")
                self.assertEqual(
                    failure.public_message,
                    f"The calendar server refused to delete the event (it answered {status}). Nothing "
                    "was deleted. Try again later; if it keeps refusing, the event has to be deleted "
                    "in the calendar app.",
                )
                failure = self.fails(
                    self.delete, **self.named(self.listed("Training")[2], scope="this_occurrence")
                )
                self.assertEqual(failure.code, "delete_refused")
        self.assertNothingDeleted(before)

    def test_an_event_changed_elsewhere_in_the_same_moment_is_not_deleted(self):
        event = self.listed("Zahnarzt Dr. Müller")[0]
        self.fake.before_delete = lambda: self.home.put("dentist-1.ics", DENTIST.replace("130000Z", "150000Z"))
        failure = self.fails(self.delete, **self.named(event))
        self.assertEqual(failure.code, "event_changed")
        self.assertIn("Nothing was deleted.", failure.public_message)
        self.assertIn("dentist-1.ics", self.home.events)

        third = self.listed("Training")[2]
        changed = TRAINING.replace("SUMMARY:Training", "SUMMARY:Training (Halle B)")
        self.fake.before_put = lambda: self.work.put(f"{UID}.ics", changed)
        failure = self.fails(self.delete, **self.named(third, scope="this_occurrence"))
        self.assertEqual(failure.code, "event_changed")
        self.assertEqual(self.work.text(f"{UID}.ics"), changed)

    def test_an_event_deleted_elsewhere_in_the_same_moment_is_said(self):
        event = self.listed("Zahnarzt Dr. Müller")[0]
        self.fake.before_delete = lambda: self.home.events.pop("dentist-1.ics")
        failure = self.fails(self.delete, **self.named(event))
        self.assertEqual(failure.code, "event_not_found")
        self.assertIn("deleted somewhere else in the meantime", failure.public_message)

    def test_a_refusal_reaches_selu_as_an_error_never_as_a_result(self):
        # Selu writes a result down as "done"; nothing was done here.
        before = self.writes_that_worked()
        for event, more in (
            (self.listed("Training")[2], {}),
            (self.listed("Team meeting")[0], {}),
            ({"id": "nope", "summary": "x", "start": "2027-01-01", "calendar": "Home"}, {}),
        ):
            response = server.PimCapabilityServicer().Invoke(
                capability_pb2.InvokeRequest(
                    tool_name=TOOL, capability_id="pim",
                    args_json=json.dumps(self.named(event, **more)).encode(),
                    config_json=json.dumps(self.config).encode(),
                ),
                None,
            )
            self.assertEqual(response.result_json, b"")
            self.assertRegex(response.error, r"^(scope_required|event_not_deletable|event_not_found): ")
            self.assertIn("Nothing was deleted", response.error)
        self.assertNothingDeleted(before)


def several(*events: list) -> str:
    """A calendar text with more than one VEVENT: an event and the dates
    of it that were changed on their own."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//EN"]
    for event in events:
        lines += ["BEGIN:VEVENT", *event, "END:VEVENT"]
    return "\r\n".join([*lines, "END:VCALENDAR", ""])


# Twice a day, at 09:00 and 18:00 UTC.
MEDICINE = plain(
    "UID:medicine-1", "SUMMARY:Arznei", f"DTSTART:{DAY}T090000Z", f"DTEND:{DAY}T091000Z",
    "RRULE:FREQ=DAILY;BYHOUR=9,18;COUNT=8",
)
# Twice a day in Bogota (always five hours behind UTC): 13:00 there is
# 18:00 UTC, so "18:00" without a zone is two of its dates.
CALLS = plain(
    "UID:calls-1", "SUMMARY:Anruf", f"DTSTART;TZID=America/Bogota:{DAY}T130000",
    f"DTEND;TZID=America/Bogota:{DAY}T131500", "RRULE:FREQ=DAILY;BYHOUR=13,18;COUNT=8",
)
# Two dates, a week apart; the second was moved to before the first.
MOVED_BEFORE = several(
    ["UID:moved-1", "SUMMARY:Probe", f"DTSTART:{day(7)}T160000Z", f"DTEND:{day(7)}T170000Z",
     "RRULE:FREQ=WEEKLY;COUNT=2"],
    ["UID:moved-1", "SUMMARY:Probe", f"RECURRENCE-ID:{day(14)}T160000Z",
     f"DTSTART:{day(1)}T160000Z", f"DTEND:{day(1)}T170000Z"],
)
# Weekly at 18:00; from the second date on, every date was moved to 20:00.
LATER_FROM_THEN = several(
    ["UID:later-1", "SUMMARY:Chor", f"DTSTART:{DAY}T180000Z", f"DTEND:{DAY}T190000Z",
     "RRULE:FREQ=WEEKLY;COUNT=6"],
    ["UID:later-1", "SUMMARY:Chor", f"RECURRENCE-ID;RANGE=THISANDFUTURE:{day(7)}T180000Z",
     f"DTSTART:{day(7)}T200000Z", f"DTEND:{day(7)}T210000Z"],
)
# A series whose second date has a title of its own.
WEEKLY_WITH_OFFSITE = several(
    ["UID:weekly-1", "SUMMARY:Weekly", f"DTSTART:{DAY}T100000Z", f"DTEND:{DAY}T110000Z",
     "RRULE:FREQ=WEEKLY;COUNT=5"],
    ["UID:weekly-1", "SUMMARY:Offsite", f"RECURRENCE-ID:{day(7)}T100000Z",
     f"DTSTART:{day(7)}T100000Z", f"DTEND:{day(7)}T160000Z"],
)
UNTITLED = plain("UID:untitled-1", f"DTSTART:{day(2)}T120000Z", f"DTEND:{day(2)}T130000Z")
# In a zone nobody here knows, and without a description of it.
SOMEWHERE = plain(
    "UID:somewhere-1", "SUMMARY:Funk", f"DTSTART;TZID=Nowhere/Special:{DAY}T180000",
    f"DTEND;TZID=Nowhere/Special:{DAY}T190000", "RRULE:FREQ=WEEKLY;COUNT=4",
)


class OnlyWhatWasMeant(Deleting):
    """The cases in which one date too many, or another one, could go."""

    def test_the_start_in_the_id_decides_on_a_day_with_two_dates(self):
        self.home.put("medicine-1.ics", MEDICINE)
        evening = [event for event in self.listed("Arznei") if "T18:00" in event["start"]][1]
        # The model passed the day only; the id still says which of the two.
        result = self.delete(**self.named(evening, start=evening["start"][:10], scope="this_occurrence"))
        self.assertEqual((result["deleted"], result["start"]), ("occurrence", evening["start"]))
        left = [event["start"] for event in self.listed("Arznei")]
        self.assertEqual(len(left), 7)
        self.assertNotIn(evening["start"], left)
        self.assertIn(evening["start"].replace("T18:00", "T09:00"), left)

    def test_a_day_on_which_the_event_takes_place_twice_is_not_enough(self):
        self.home.put("medicine-1.ics", MEDICINE)
        before = self.writes_that_worked()
        evening = [event for event in self.listed("Arznei") if "T18:00" in event["start"]][1]
        failure = self.fails(
            self.delete, event_id="medicine-1", summary="Arznei", start=evening["start"][:10],
            calendar_name="Home", scope="this_occurrence",
        )
        self.assertEqual(failure.code, "start_not_exact")
        self.assertIn(evening["start"].replace("T18:00", "T09:00") + ", " + evening["start"], failure.public_message)
        self.assertIn("Nothing was deleted.", failure.public_message)
        self.assertEqual(self.writes(), [])
        self.assertNothingDeleted(before)

    def test_a_time_without_a_zone_that_is_two_dates_is_not_enough(self):
        self.home.put("calls-1.ics", CALLS)
        before = self.writes_that_worked()
        late = [event for event in self.listed("Anruf") if "T18:00" in event["start"]][1]
        failure = self.fails(
            self.delete, event_id="calls-1", summary="Anruf", start=late["start"][:19],
            calendar_name="Home", scope="this_occurrence",
        )
        self.assertEqual(failure.code, "start_not_exact")
        self.assertNothingDeleted(before)

    def test_a_date_that_cannot_be_taken_out_alone_stays_and_that_is_said(self):
        # The library that reads the series back counts the 13:00 date as
        # excluded too once 18:00 is (13:00 in Bogota is 18:00 UTC).  The
        # text would be right; but what cannot be read back as "this date
        # and no other" is not written.
        self.home.put("calls-1.ics", CALLS)
        before = self.writes_that_worked()
        late = [event for event in self.listed("Anruf") if "T18:00" in event["start"]][1]
        failure = self.fails(self.delete, **self.named(late, scope="this_occurrence"))
        self.assertEqual(failure.code, "occurrence_not_deletable")
        self.assertIn("so nothing was deleted", failure.public_message)
        self.assertEqual(self.writes(), [])
        self.assertNothingDeleted(before)

    def test_a_date_that_is_left_before_the_first_one_keeps_the_event(self):
        self.home.put("moved-1.ics", MOVED_BEFORE)
        first, = [event for event in self.listed("Probe") if event["start"].startswith(
            (SOON + timedelta(days=7)).isoformat())]
        result = self.delete(**self.named(first, scope="this_occurrence"))
        self.assertEqual((result["deleted"], result["series_continues"]), ("occurrence", True))
        self.assertEqual(self.writes(), [("PUT", "/cal/home/moved-1.ics")])
        self.assertEqual(
            [event["start"][:10] for event in self.listed("Probe")], [(SOON + timedelta(days=1)).isoformat()]
        )

    def test_a_date_that_was_changed_together_with_every_later_one_is_not_taken_out_alone(self):
        self.home.put("later-1.ics", LATER_FROM_THEN)
        before = self.writes_that_worked()
        dates = self.listed("Chor")
        self.assertEqual([event["start"][11:16] for event in dates], ["18:00"] + ["20:00"] * 5)
        failure = self.fails(self.delete, **self.named(dates[1], scope="this_occurrence"))
        self.assertEqual(failure.code, "occurrence_not_deletable")
        self.assertIn("so nothing was deleted", failure.public_message)
        self.assertEqual(self.writes(), [])
        self.assertNothingDeleted(before)

    def test_a_later_date_of_such_a_series_goes_alone_or_not_at_all(self):
        self.home.put("later-1.ics", LATER_FROM_THEN)
        before = self.writes_that_worked()
        dates = self.listed("Chor")
        try:
            self.delete(**self.named(dates[3], scope="this_occurrence"))
        except server.ToolFailure:
            self.assertEqual(self.writes(), [])
            self.assertNothingDeleted(before)
        else:
            self.assertEqual(
                [event["start"] for event in self.listed("Chor")],
                [event["start"] for event in dates if event is not dates[3]],
            )

    def test_an_event_without_a_title_is_not_deleted_under_a_title(self):
        self.home.put("untitled-1.ics", UNTITLED)
        before = self.writes_that_worked()
        event, = self.listed("")
        failure = self.fails(self.delete, **self.named(event, summary="Zahnarzt Dr. Müller"))
        self.assertEqual(failure.code, "event_mismatch")
        self.assertIn("The event with this id is an event without a title on", failure.public_message)
        self.assertNothingDeleted(before)
        self.assertEqual(self.delete(**self.named(event))["deleted"], "event")
        self.assertNotIn("untitled-1.ics", self.home.events)

    def test_a_whole_series_is_not_deleted_under_the_title_of_one_of_its_dates(self):
        self.home.put("weekly-1.ics", WEEKLY_WITH_OFFSITE)
        before = self.writes_that_worked()
        offsite, = self.listed("Offsite")
        failure = self.fails(self.delete, **self.named(offsite, scope="whole_series"))
        self.assertEqual(failure.code, "event_mismatch")
        self.assertIn("is 'Weekly', which repeats every week, 5 times in all", failure.public_message)
        self.assertIn("not 'Offsite'", failure.public_message)
        self.assertNothingDeleted(before)
        # The one date goes under the title it is listed with.
        result = self.delete(**self.named(offsite, scope="this_occurrence"))
        self.assertEqual((result["deleted"], result["summary"]), ("occurrence", "Offsite"))
        self.assertEqual(len(self.listed("Weekly")), 4)
        # And the series under its own.
        weekly = self.listed("Weekly")[0]
        self.assertEqual(self.delete(**self.named(weekly, scope="whole_series"))["deleted"], "series")

    def test_a_date_in_a_zone_nobody_knows_is_excluded_in_that_zone(self):
        series = caltext.Series(SOMEWHERE, "somewhere-1")
        second = series.occurrence(datetime.strptime(NEXT_WEEK + "180000", "%Y%m%d%H%M%S"))
        self.assertIsNotNone(second)
        text = series.without(second)
        self.assertIn(f"EXDATE;TZID=Nowhere/Special:{NEXT_WEEK}T180000\r\n", text)
        self.assertEqual(len(caltext.Series(text, "somewhere-1").starts_around(SOON)), 3)

    def test_the_calendar_that_is_named_is_that_one_and_not_another_with_the_word_in_it(self):
        office = Calendar("office", "Home Office")
        self.fake.calendars["office"] = office
        office.put("dentist-1.ics", DENTIST)
        event = [event for event in self.listed("Zahnarzt Dr. Müller") if event["calendar"] == "Home"][0]
        before = self.writes_that_worked()
        failure = self.fails(self.delete, **self.named(event, calendar_name="Hom"))
        self.assertEqual(failure.code, "calendar_required")
        self.assertIn("Home, Home Office", failure.public_message)
        self.assertNothingDeleted(before)
        self.assertEqual(self.delete(**self.named(event))["calendar"], "Home")
        self.assertNotIn("dentist-1.ics", self.home.events)
        self.assertIn("dentist-1.ics", office.events)


class WhatTheServerSaysIsLookedAt(Deleting):
    def test_a_server_that_sends_the_request_on_has_deleted_nothing_and_that_is_said(self):
        self.fake.sends_on = {"DELETE", "PUT"}
        before = self.writes_that_worked()
        for named in (
            self.named(self.listed("Zahnarzt Dr. Müller")[0]),
            self.named(self.listed("Training")[2], scope="this_occurrence"),
            self.named(self.listed("Training")[2], scope="whole_series"),
        ):
            with self.subTest(scope=named.get("scope")):
                failure = self.fails(self.delete, **named)
                self.assertEqual(failure.code, "delete_not_confirmed")
                self.assertIn("is still in the calendar as before", failure.public_message)
        self.assertNothingDeleted(before)

    def test_after_deleting_the_event_is_looked_for_once_more(self):
        self.delete(**self.named(self.listed("Zahnarzt Dr. Müller")[0]))
        asked = [(method, path) for method, path, _ in self.fake.requests if path.endswith("dentist-1.ics")]
        self.assertEqual(asked[-2:], [("DELETE", "/cal/home/dentist-1.ics"), ("GET", "/cal/home/dentist-1.ics")])

    def test_a_server_that_gives_no_version_is_asked_again_right_before(self):
        self.fake.versions = False
        event = self.listed("Zahnarzt Dr. Müller")[0]
        self.assertEqual(self.delete(**self.named(event))["deleted"], "event")
        asked = [(method, path) for method, path, _ in self.fake.requests if path.endswith("dentist-1.ics")]
        self.assertEqual([method for method, _ in asked[-4:]], ["GET", "GET", "DELETE", "GET"])
        self.assertNotIn("If-Match", self.fake.deletes()[0][2])

    def test_without_a_version_an_event_changed_in_between_is_not_deleted(self):
        self.fake.versions = False
        event = self.listed("Zahnarzt Dr. Müller")[0]
        changed = DENTIST.replace("130000Z", "150000Z")
        seen = []

        def elsewhere(method, path):
            if method == "GET" and path == "/cal/home/dentist-1.ics":
                seen.append(path)
                if len(seen) == 2:
                    self.home.put("dentist-1.ics", changed)

        self.fake.on_request = elsewhere
        failure = self.fails(self.delete, **self.named(event))
        self.assertEqual(failure.code, "event_changed")
        self.assertEqual(self.fake.deletes(), [])
        self.assertEqual(self.home.text("dentist-1.ics"), changed)

    def test_a_sign_in_that_is_refused_while_deleting_is_not_called_a_read_only_calendar(self):
        self.fake.answers_with = {"DELETE": 401}
        before = self.writes_that_worked()
        failure = self.fails(self.delete, **self.named(self.listed("Zahnarzt Dr. Müller")[0]))
        self.assertNotEqual(failure.code, "event_not_deletable")
        self.assertNotIn("can only be read", failure.public_message)
        self.assertNothingDeleted(before)


def load(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def read(*parts) -> str:
    with open(os.path.join(REPO, *parts), encoding="utf-8") as handle:
        return handle.read()


class TheApproval(unittest.TestCase):
    """Selu asks before a destructive tool runs.  The sentence of that
    question is written by the model, and Selu shows the call's arguments
    under it: both must name the event."""

    def setUp(self):
        self.tool = next(
            tool for tool in load("capabilities", "pim", "manifest.yaml")["tools"] if tool["name"] == TOOL
        )

    def test_it_is_destructive_and_asks(self):
        self.assertEqual(self.tool["risk"], "destructive")
        self.assertEqual(self.tool["recommended_policy"], "ask")

    def test_the_call_must_carry_the_title_and_the_start_and_takes_the_calendar(self):
        schema = self.tool["input_schema"]
        self.assertEqual(schema["required"], ["event_id", "summary", "start"])
        self.assertEqual(
            sorted(schema["properties"]), ["calendar_name", "event_id", "scope", "start", "summary"]
        )
        self.assertEqual(schema["properties"]["scope"]["enum"], ["this_occurrence", "whole_series"])

    def test_the_model_is_told_to_name_title_date_time_and_calendar_in_the_question(self):
        said = " ".join(self.tool["description"].split())
        self.assertIn(
            "Write the question (_approval_message) so that it names the event's title, its date and "
            "time and its calendar and, for a repeating event, whether one date or the whole series goes",
            said,
        )
        self.assertIn("Never pass whole_series unless the person said that the whole series is to go", said)
        for path, words in (
            (("capabilities", "pim", "prompt.md"),
             "Write `_approval_message` so that they see what will be gone: the title, the date and time, "
             "and the calendar"),
            (("capabilities", "pim", "prompt.de.md"),
             "Schreibe `_approval_message` so, dass er sieht, was weg sein wird: Titel, Datum und Uhrzeit "
             "und der Kalender"),
            (("agent.md",), "Word the question so that it names the event: its title, its date and time, "
             "and its calendar"),
            (("agent.de.md",), "Formuliere die Rueckfrage so, dass sie den Termin nennt: Titel, Datum und "
             "Uhrzeit und den Kalender"),
        ):
            with self.subTest(path=path):
                self.assertIn(words, read(*path))

    def test_the_questions_given_as_examples_fit_what_selu_shows_and_name_the_event(self):
        # Selu cuts the sentence of a question after 80 bytes.
        for path, lead in (
            (("capabilities", "pim", "prompt.md"), "### Deleting an event"),
            (("capabilities", "pim", "prompt.de.md"), "### Einen Termin loeschen"),
        ):
            section = read(*path).split(lead, 1)[1].split("\n## ", 1)[0]
            examples = [text for text in re.findall(r"`([^`]+\?)`", section)]
            self.assertEqual(len(examples), 3, examples)
            for example in examples:
                with self.subTest(example=example):
                    self.assertLessEqual(len(example.encode("utf-8")), 80)
                    # A title, a calendar and - but for a whole series - a date and time.
                    self.assertRegex(example, r'"(Dentist|Zahnarzt|Training)"')
                    self.assertRegex(example, r"(Home|Privat|Sport)")
                    if "series" not in example and "Serie" not in example:
                        self.assertRegex(example, r"\b12\b.*\b1[48]:00\b")

    def test_what_the_person_reads_when_the_model_wrote_no_sentence_says_that_it_is_for_good(self):
        for locale, label, words in (
            ("en", "Delete calendar event", "It cannot be brought back."),
            ("de", "Kalendereintrag löschen", "Er lässt sich nicht zurückholen."),
        ):
            with self.subTest(locale=locale):
                texts = load("i18n", f"{locale}.yaml")
                asked = texts["approval"]["tools"][f"pim__{TOOL}"]
                self.assertEqual(asked["label"], label)
                self.assertIn(words, asked["message"])
                shown = texts["capabilities"]["pim"]["tools"][TOOL]
                self.assertEqual(shown["display_name"], label)
                self.assertTrue(shown["description"])


class Starts(unittest.TestCase):
    def test_a_start_is_read_as_check_calendar_writes_it(self):
        self.assertEqual(caltext.read_when("2027-01-12"), date(2027, 1, 12))
        self.assertEqual(caltext.read_when("2027-01-12T18:00:00"), datetime(2027, 1, 12, 18))
        self.assertEqual(
            caltext.read_when("2027-01-12T17:00:00Z"), datetime(2027, 1, 12, 17, tzinfo=timezone.utc)
        )
        for nothing in ("", None, "soon", "12.01.2027", "2027-13-40"):
            self.assertIsNone(caltext.read_when(nothing))

    def test_two_starts_are_the_same_moment_however_they_are_written(self):
        berlin = timezone(timedelta(hours=1))
        six = datetime(2027, 1, 12, 18, tzinfo=berlin)
        same = caltext.same_start
        self.assertTrue(same(six, datetime(2027, 1, 12, 17, tzinfo=timezone.utc)))
        self.assertTrue(same(six, datetime(2027, 1, 12, 18)))
        self.assertTrue(same(six, date(2027, 1, 12)))
        self.assertTrue(same(date(2027, 1, 12), date(2027, 1, 12)))
        self.assertFalse(same(six, datetime(2027, 1, 12, 18, tzinfo=timezone.utc)))
        self.assertFalse(same(six, datetime(2027, 1, 12, 19)))
        self.assertFalse(same(six, date(2027, 1, 13)))
        self.assertFalse(same(date(2027, 1, 12), date(2027, 1, 19)))


if __name__ == "__main__":
    unittest.main()
