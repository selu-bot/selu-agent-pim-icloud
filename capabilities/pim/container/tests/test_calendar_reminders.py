"""Reminders, place and notes of calendar events: setting them on a new
event, reading them, and changing them on an event that exists.

The tools talk over HTTP, through the real `caldav` library, to a small
calendar server inside the test process (`fake_caldav`).  The events it
holds are written the way Apple's apps write them; they are fixtures made
by hand, not copies from an account.
"""

import json
import unittest
from datetime import datetime, timedelta, timezone

import icalendar

from tests import CONFIG, server
from tests.fake_caldav import Calendar, FakeCalDavServer

import caltext

UID = "5D0F2C1A-7B3E-4F6A-9C0D-112233445566"
SOON = datetime.now(timezone.utc) + timedelta(days=3)
DAY = SOON.strftime("%Y%m%d")
NEXT_WEEK = (SOON + timedelta(days=7)).strftime("%Y%m%d")

TIMEZONE = [
    "BEGIN:VTIMEZONE",
    "TZID:Europe/Berlin",
    "BEGIN:DAYLIGHT",
    "DTSTART:19810329T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
    "TZNAME:CEST",
    "TZOFFSETFROM:+0100",
    "TZOFFSETTO:+0200",
    "END:DAYLIGHT",
    "BEGIN:STANDARD",
    "DTSTART:19961027T030000",
    "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU",
    "TZNAME:CET",
    "TZOFFSETFROM:+0200",
    "TZOFFSETTO:+0100",
    "END:STANDARD",
    "END:VTIMEZONE",
]

# A weekly event as Apple Calendar keeps it: a place with its map entry,
# an invited person, two alerts (one of them sounded and acknowledged), the
# marker Apple writes for "no default alert", and one occurrence that was
# moved on its own.
TRAINING = "\r\n".join([
    "BEGIN:VCALENDAR",
    "CALSCALE:GREGORIAN",
    "PRODID:-//Apple Inc.//iPhone OS 18.1//EN",
    "VERSION:2.0",
    *TIMEZONE,
    "BEGIN:VEVENT",
    "CREATED:20261201T080000Z",
    f"DTEND;TZID=Europe/Berlin:{DAY}T190000",
    "DTSTAMP:20261201T080005Z",
    f"DTSTART;TZID=Europe/Berlin:{DAY}T180000",
    "LAST-MODIFIED:20261201T080005Z",
    "LOCATION:Turnhalle Grundschule\\, Schulstraße 3\\, 48143 Münster",
    "RRULE:FREQ=WEEKLY;COUNT=10",
    "SEQUENCE:1",
    "SUMMARY:Training",
    "TRANSP:OPAQUE",
    f"UID:{UID}",
    "X-APPLE-STRUCTURED-LOCATION;VALUE=URI;X-ADDRESS=\"Schulstraße 3\\\\n48143 M",
    " ünster\";X-APPLE-RADIUS=70;X-TITLE=\"Turnhalle Grundschule\":geo:51.96,7.62",
    "X-APPLE-TRAVEL-ADVISORY-BEHAVIOR:AUTOMATIC",
    "ATTENDEE;CN=Anna Beispiel;CUTYPE=INDIVIDUAL;PARTSTAT=ACCEPTED;ROLE=REQ-PART",
    " ICIPANT:mailto:anna@example.org",
    "ORGANIZER;CN=Jan:mailto:me@icloud.example",
    "BEGIN:VALARM",
    "ACTION:DISPLAY",
    "DESCRIPTION:Reminder",
    "TRIGGER:-PT30M",
    "UID:AAAAAAAA-0000-4000-8000-000000000001",
    "X-WR-ALARMUID:AAAAAAAA-0000-4000-8000-000000000001",
    "END:VALARM",
    "BEGIN:VALARM",
    "ACKNOWLEDGED:20261205T170000Z",
    "ACTION:AUDIO",
    "ATTACH;VALUE=URI:Chord",
    "TRIGGER:-P1D",
    "UID:BBBBBBBB-0000-4000-8000-000000000002",
    "X-WR-ALARMUID:BBBBBBBB-0000-4000-8000-000000000002",
    "END:VALARM",
    "BEGIN:VALARM",
    "ACTION:NONE",
    "TRIGGER;VALUE=DATE-TIME:19760401T005545Z",
    "X-APPLE-DEFAULT-ALARM:TRUE",
    "END:VALARM",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "CREATED:20261201T080000Z",
    f"DTEND;TZID=Europe/Berlin:{NEXT_WEEK}T193000",
    "DTSTAMP:20261202T090000Z",
    f"DTSTART;TZID=Europe/Berlin:{NEXT_WEEK}T183000",
    "LOCATION:Sportplatz",
    f"RECURRENCE-ID;TZID=Europe/Berlin:{NEXT_WEEK}T180000",
    "SEQUENCE:2",
    "SUMMARY:Training",
    f"UID:{UID}",
    "BEGIN:VALARM",
    "ACTION:DISPLAY",
    "DESCRIPTION:Reminder",
    "TRIGGER:-PT30M",
    "UID:CCCCCCCC-0000-4000-8000-000000000003",
    "X-WR-ALARMUID:CCCCCCCC-0000-4000-8000-000000000003",
    "END:VALARM",
    "END:VEVENT",
    "END:VCALENDAR",
    "",
])

# What a change may touch, by what was asked for.
PLACE = ("LOCATION", "X-APPLE-STRUCTURED-LOCATION")
STAMP = ("LAST-MODIFIED",)


def plain(*lines: str) -> str:
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//EN", "BEGIN:VEVENT", *lines,
        "END:VEVENT", "END:VCALENDAR", "",
    ])


def events_of(text: str) -> list:
    return [part for part in icalendar.Calendar.from_ical(text).walk() if part.name == "VEVENT"]


def alarms_of(event) -> list:
    return [part for part in event.subcomponents if part.name == "VALARM"]


def triggers(text: str) -> list[str]:
    return [line.value for line in caltext.read_lines(text) if line.name == "TRIGGER"]


class WithCalendarServer(unittest.TestCase):
    def setUp(self):
        self.home = Calendar("home", "Home")
        self.work = Calendar("work", "Work")
        self.fake = FakeCalDavServer(
            self.home, self.work, Calendar("tasks", "Reminders", components=("VTODO",))
        )
        self.addCleanup(self.fake.stop)
        self.config = {**CONFIG, "CALDAV_URL": self.fake.url}

    def create(self, **args):
        args.setdefault("calendar_name", "Home")
        return json.loads(server.handle_create_calendar_event(args, self.config))

    def update(self, **args):
        return json.loads(server.handle_update_calendar_event(args, self.config))

    def fails(self, call, **args) -> server.ToolFailure:
        with self.assertRaises(server.ToolFailure) as raised:
            call(**args)
        return raised.exception

    def check(self, **args):
        return json.loads(server.handle_check_calendar(args, self.config))["events"]

    def only_event_text(self, calendar: Calendar) -> str:
        self.assertEqual(len(calendar.events), 1)
        return next(iter(calendar.events.values()))[0]

    def assertRestUntouched(self, before: str, after: str, touched=(), alarms_gone=()):
        """Every line of `before` is in `after`, written the same and in the
        same order, except the lines named and the alarms named by UID."""
        def lines(text):
            kept, skip_until_end, block = [], False, []
            for line in caltext.read_lines(text):
                if line.name == "BEGIN" and line.value == "VALARM":
                    block = [line]
                    continue
                if block:
                    block.append(line)
                    if line.name == "END":
                        if not any(uid in entry.text for entry in block for uid in alarms_gone):
                            kept.extend(entry.written for entry in block)
                        block = []
                    continue
                if line.name not in touched:
                    kept.append(line.written)
            return kept

        expected = lines(before)
        got = lines(after)
        position = 0
        for line in expected:
            self.assertIn(line, got[position:], f"lost or moved: {line}")
            position = got.index(line, position) + 1


# ── The text of reminders ────────────────────────────────────────────────────


class ReminderText(unittest.TestCase):
    def test_minutes_are_written_the_way_apple_calendar_writes_them(self):
        for minutes, text in {
            0: "PT0S", 5: "-PT5M", 15: "-PT15M", 60: "-PT1H", 90: "-PT1H30M", 120: "-PT2H",
            1440: "-P1D", 2880: "-P2D", 10080: "-P7D",
            900: "-PT15H", -540: "PT9H", 2340: "-P1DT15H", 9540: "-P6DT15H",
        }.items():
            self.assertEqual(caltext.trigger_text(minutes), text)
            self.assertEqual(caltext.minutes_before_of(text), minutes)
            # And a calendar reads it as that long before the start.
            alarm = icalendar.Alarm.from_ical(f"BEGIN:VALARM\r\nTRIGGER:{text}\r\nEND:VALARM\r\n")
            self.assertEqual(alarm["TRIGGER"].dt, timedelta(minutes=-minutes))

    def test_durations_written_by_others_are_read(self):
        self.assertEqual(caltext.minutes_before_of("-P1W"), 10080)
        self.assertEqual(caltext.minutes_before_of("-PT900S"), 15)
        self.assertEqual(caltext.minutes_before_of("-P0DT0H30M0S"), 30)
        self.assertEqual(caltext.minutes_before_of("+PT10M"), -10)
        self.assertIsNone(caltext.minutes_before_of("-PT20S"))
        self.assertIsNone(caltext.minutes_before_of("19760401T005545Z"))
        self.assertIsNone(caltext.minutes_before_of("P"))

    def test_what_the_model_passes_is_read_generously(self):
        read = caltext.parse_reminders
        self.assertIsNone(read(None))
        self.assertIsNone(read(""))
        self.assertEqual(read([]), [])
        self.assertEqual(read([15, 60]), [15, 60])
        self.assertEqual(read(15), [15])
        self.assertEqual(read("15"), [15])
        self.assertEqual(read("[1440, 60]"), [1440, 60])
        self.assertEqual(read(["15", 60.0, 15]), [15, 60])
        self.assertEqual(read([0, -540]), [0, -540])
        # The entries check_calendar returns can be handed back.
        self.assertEqual(
            read([{"minutes_before": 30, "when": "30 minutes before"}, {"at": "2026-01-01T09:00:00"}]),
            [30],
        )

    def test_what_cannot_be_a_reminder_is_refused_with_a_sentence(self):
        for bad in (["soon"], [1.5], [True], [None], {"a": 1}.keys(), [10 ** 7], [-20000],
                    [1, 2, 3, 4, 5, 6]):
            with self.assertRaises(caltext.ReminderError, msg=str(bad)):
                caltext.parse_reminders(bad)

    def test_a_reminder_is_said_in_words(self):
        words = caltext.reminder_words
        self.assertEqual(words(0, False), "at the start")
        self.assertEqual(words(15, False), "15 minutes before")
        self.assertEqual(words(60, False), "1 hour before")
        self.assertEqual(words(90, False), "1 hour 30 minutes before")
        self.assertEqual(words(1440, False), "1 day before")
        self.assertEqual(words(-10, False), "10 minutes after the start")
        self.assertEqual(words(900, True), "1 day before at 09:00")
        self.assertEqual(words(-540, True), "on the day at 09:00")
        self.assertEqual(words(2340, True), "2 days before at 09:00")
        self.assertEqual(words(1440, True), "1 day before at 00:00")
        self.assertEqual(words(0, True), "on the day at 00:00")
        self.assertEqual(words(-1980, True), "1 day after the first day at 09:00")


class LinesOfAnEvent(unittest.TestCase):
    def test_a_long_line_is_folded_at_75_bytes_and_never_inside_a_letter(self):
        for text in (
            "DESCRIPTION:" + "ä" * 200,
            "DESCRIPTION:x" + "ö" * 200,
            "LOCATION:" + "Straße 🏟 " * 40,
            "SUMMARY:" + "a" * 75,
            "SUMMARY:" + "a" * 67,
        ):
            folded = caltext.fold(text)
            for piece in folded.encode("utf-8").split(b"\r\n"):
                self.assertLessEqual(len(piece), 75)
                piece.decode("utf-8")
            self.assertEqual(caltext.read_lines(folded)[0].text, text)
        self.assertEqual(caltext.fold("SUMMARY:" + "a" * 67), "SUMMARY:" + "a" * 67)

    def test_commas_semicolons_backslashes_and_line_breaks_are_escaped(self):
        self.assertEqual(
            caltext.escape_text("Raum 2; Haus A, Eingang C:\\Hof\r\nzweite Zeile\nund dritte"),
            "Raum 2\\; Haus A\\, Eingang C:\\\\Hof\\nzweite Zeile\\nund dritte",
        )

    def test_a_line_knows_its_name_and_its_value(self):
        line = caltext.read_lines(
            'ATTENDEE;CN="Beispiel: Anna";ROLE=REQ-PARTICIPANT:mailto:anna@example.org\r\n'
        )[0]
        self.assertEqual(line.name, "ATTENDEE")
        self.assertEqual(line.value, "mailto:anna@example.org")
        self.assertIn("ROLE=REQ-PARTICIPANT", line.parameters)

    def test_text_that_is_not_changed_is_written_back_byte_for_byte(self):
        self.assertEqual(caltext.write_lines(caltext.read_lines(TRAINING)), TRAINING)


# ── A new event ──────────────────────────────────────────────────────────────


class CreateWithReminders(WithCalendarServer):
    def test_reminders_are_alerts_as_apple_calendar_writes_its_own(self):
        result = self.create(
            summary="Zahnarzt", start="2027-01-12T14:00:00", end="2027-01-12T15:00:00",
            reminders=[1440, 60, 0],
        )
        self.assertEqual(result["reminders"], [
            {"minutes_before": 1440, "when": "1 day before"},
            {"minutes_before": 60, "when": "1 hour before"},
            {"minutes_before": 0, "when": "at the start"},
        ])
        text = self.only_event_text(self.home)
        # (The library that sends a new event writes "at the start" as P0D.)
        self.assertEqual(triggers(text)[:2], ["-P1D", "-PT1H"])
        self.assertIn(triggers(text)[2], ("PT0S", "P0D"))
        self.assertIn(f"{result['uid']}.ics", self.home.events)

        event = events_of(text)[0]
        alarms = alarms_of(event)
        self.assertEqual([alarm["TRIGGER"].dt for alarm in alarms],
                         [timedelta(days=-1), timedelta(hours=-1), timedelta(0)])
        ids = set()
        for alarm in alarms:
            # What a display alarm must carry, and what Apple's apps look for.
            self.assertEqual(str(alarm["ACTION"]), "DISPLAY")
            self.assertEqual(str(alarm["DESCRIPTION"]), "Reminder")
            self.assertEqual(str(alarm["UID"]), str(alarm["X-WR-ALARMUID"]))
            self.assertRegex(str(alarm["UID"]), r"^[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}$")
            ids.add(str(alarm["UID"]))
        self.assertEqual(len(ids), 3)
        # The alarms are inside the event, and the event is still whole.
        self.assertEqual(str(event["SUMMARY"]), "Zahnarzt")
        self.assertEqual(event["DTSTART"].dt.isoformat(), "2027-01-12T14:00:00")
        self.assertLess(text.index("BEGIN:VALARM"), text.index("END:VEVENT"))

    def test_an_all_day_event_is_reminded_the_day_before_at_nine(self):
        result = self.create(summary="Geburtstag Oma", start="2027-03-04", all_day=True,
                             reminders=[900, -540])
        self.assertEqual(result["reminders"], [
            {"minutes_before": 900, "when": "1 day before at 09:00"},
            {"minutes_before": -540, "when": "on the day at 09:00"},
        ])
        text = self.only_event_text(self.home)
        self.assertEqual(triggers(text), ["-PT15H", "PT9H"])
        self.assertEqual(events_of(text)[0]["DTSTART"].dt.isoformat(), "2027-03-04")

    def test_without_reminders_an_event_has_no_alarm_as_before(self):
        for reminders in (None, [], ""):
            self.home.events.clear()
            args = {} if reminders is None else {"reminders": reminders}
            result = self.create(summary="Call", start="2027-01-12T14:00:00Z", **args)
            self.assertEqual(result["reminders"], [])
            self.assertNotIn("VALARM", self.only_event_text(self.home))

    def test_reminders_arrive_as_text_too(self):
        self.create(summary="Call", start="2027-01-12T14:00:00Z", reminders="[15, 60]")
        self.assertEqual(triggers(self.only_event_text(self.home)), ["-PT15M", "-PT1H"])

    def test_reminders_that_cannot_be_read_stop_the_event(self):
        failure = self.fails(self.create, summary="Call", start="2027-01-12T14:00:00Z",
                             reminders=["a quarter of an hour"])
        self.assertEqual(failure.code, "invalid_reminders")
        self.assertIn("minutes before the start", failure.public_message)
        self.assertEqual(self.home.events, {})

    def test_place_and_notes_keep_their_commas_line_breaks_and_umlauts(self):
        location = "Praxis Dr. Müller; 2. Stock, Königstraße 12, 48143 Münster"
        description = (
            "Überweisung mitbringen, Versichertenkarte; Röntgenbilder.\n"
            "Parken: Tiefgarage \\ Hof\n\n"
            + "Bitte nüchtern erscheinen – größere Mahlzeiten vermeiden. " * 6
        ).strip()
        result = self.create(
            summary="Zahnarzt, Kontrolle; jährlich", start="2027-01-12T14:00:00",
            location=location, description=description, reminders=[30],
        )
        self.assertEqual(result["location"], location)
        text = self.only_event_text(self.home)
        for piece in text.encode("utf-8").split(b"\r\n"):
            self.assertLessEqual(len(piece), 75)
            piece.decode("utf-8")
        self.assertIn("LOCATION:Praxis Dr. Müller\\; 2. Stock\\, Königstraße 12\\, 48143 Münster",
                      "".join(line.text + "\n" for line in caltext.read_lines(text)))
        event = events_of(text)[0]
        self.assertEqual(str(event["LOCATION"]), location)
        self.assertEqual(str(event["DESCRIPTION"]), description)
        self.assertEqual(str(event["SUMMARY"]), "Zahnarzt, Kontrolle; jährlich")
        # The alarm's own DESCRIPTION did not take the place of the event's.
        self.assertEqual(str(alarms_of(event)[0]["DESCRIPTION"]), "Reminder")


# ── Reading ──────────────────────────────────────────────────────────────────


class CheckReturnsReminders(WithCalendarServer):
    def test_an_event_from_apple_calendar_lists_its_alerts(self):
        self.home.put("training.ics", TRAINING)
        events = self.check(days_ahead=5)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["uid"], UID)
        self.assertEqual(event["location"], "Turnhalle Grundschule, Schulstraße 3, 48143 Münster")
        # Apple's "no alert" marker is not a reminder.
        self.assertEqual(event["reminders"], [
            {"minutes_before": 1440, "when": "1 day before"},
            {"minutes_before": 30, "when": "30 minutes before"},
        ])
        self.assertNotIn("description_cut", event)

    def test_an_event_without_alarms_says_so_with_an_empty_list(self):
        self.home.put("a.ics", plain(
            "UID:a-1", "SUMMARY:Lunch", f"DTSTART:{DAY}T110000Z", f"DTEND:{DAY}T120000Z"))
        self.assertEqual(self.check()[0]["reminders"], [])

    def test_all_day_fixed_time_and_end_related_alerts_are_read(self):
        self.home.put("a.ics", plain(
            "UID:a-1", "SUMMARY:Ausflug", f"DTSTART;VALUE=DATE:{DAY}",
            "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Reminder", "TRIGGER:-PT15H", "END:VALARM",
            "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Reminder", "TRIGGER:PT9H", "END:VALARM",
        ))
        self.home.put("b.ics", plain(
            "UID:b-1", "SUMMARY:Kino", f"DTSTART:{DAY}T190000Z", f"DTEND:{DAY}T210000Z",
            "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Reminder",
            f"TRIGGER;VALUE=DATE-TIME:{DAY}T120000Z", "END:VALARM",
            "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Reminder",
            "TRIGGER;RELATED=END:-PT2H15M", "END:VALARM",
        ))
        by_uid = {event["uid"]: event for event in self.check()}
        self.assertEqual(by_uid["a-1"]["reminders"], [
            {"minutes_before": 900, "when": "1 day before at 09:00"},
            {"minutes_before": -540, "when": "on the day at 09:00"},
        ])
        at = f"{SOON.strftime('%Y-%m-%d')}T12:00:00+00:00"
        self.assertEqual(by_uid["b-1"]["reminders"], [
            {"minutes_before": 15, "when": "15 minutes before"},
            {"at": at, "when": f"at {at}"},
        ])

    def test_long_notes_are_cut_and_said_to_be(self):
        self.home.put("a.ics", plain(
            "UID:a-1", "SUMMARY:Lunch", f"DTSTART:{DAY}T110000Z", "DESCRIPTION:" + "n" * 2500))
        event = self.check()[0]
        self.assertEqual(len(event["description"]), 2000)
        self.assertIs(event["description_cut"], True)

    def test_what_create_wrote_is_what_check_reads(self):
        start = SOON.strftime("%Y-%m-%dT10:00:00Z")
        created = self.create(summary="Elternabend", start=start, location="Aula",
                              description="Zettel mitbringen", reminders=[60, 1440])
        event = self.check()[0]
        self.assertEqual(event["id"], created["uid"])
        self.assertEqual(event["location"], "Aula")
        self.assertEqual(event["description"], "Zettel mitbringen")
        self.assertEqual([entry["minutes_before"] for entry in event["reminders"]], [1440, 60])


# ── Changing an event that exists ────────────────────────────────────────────


class UpdateEvent(WithCalendarServer):
    def setUp(self):
        super().setUp()
        self.home.put(f"{UID}.ics", TRAINING)

    def after(self) -> str:
        return self.home.text(f"{UID}.ics")

    def test_a_reminder_is_added_and_nothing_else_about_the_event_changes(self):
        result = self.update(event_id=UID, reminders=[1440, 30, 120])
        self.assertTrue(result["ok"])
        self.assertEqual([entry["minutes_before"] for entry in result["reminders"]], [1440, 120, 30])
        self.assertIs(result["repeats"], True)
        self.assertEqual(result["calendar"], "Home")
        after = self.after()
        # Repetition, the invited person, the time zone, the place with its
        # map entry and both alarms that were there: as they were written.
        self.assertRestUntouched(TRAINING, after, touched=STAMP)
        master, moved = events_of(after)
        self.assertEqual(sorted(alarm["TRIGGER"].dt for alarm in alarms_of(master)
                                if str(alarm["ACTION"]) != "NONE"),
                         [timedelta(days=-1), timedelta(hours=-2), timedelta(minutes=-30)])
        # The alarm that was acknowledged still is, under its own id.
        self.assertIn("ACKNOWLEDGED:20261205T170000Z", after)
        self.assertEqual(after.count("\r\nUID:BBBBBBBB-0000-4000-8000-000000000002"), 1)
        # The occurrence that was moved on its own repeats with the others.
        self.assertEqual(sorted(alarm["TRIGGER"].dt for alarm in alarms_of(moved)),
                         [timedelta(days=-1), timedelta(hours=-2), timedelta(minutes=-30)])
        self.assertEqual(str(moved["LOCATION"]), "Sportplatz")
        self.assertEqual(str(master["RRULE"].to_ical().decode()), "FREQ=WEEKLY;COUNT=10")
        self.assertEqual(master["DTSTART"].params["TZID"], "Europe/Berlin")
        self.assertEqual(master["SEQUENCE"], 1)
        self.assertNotEqual(str(master["LAST-MODIFIED"].to_ical().decode()), "20261201T080005Z")

    def test_reminders_are_replaced(self):
        result = self.update(event_id=UID, reminders=[10])
        self.assertEqual(result["reminders"], [{"minutes_before": 10, "when": "10 minutes before"}])
        after = self.after()
        self.assertRestUntouched(TRAINING, after, touched=STAMP, alarms_gone=("AAAAAAAA", "BBBBBBBB", "CCCCCCCC"))
        self.assertEqual(triggers(after), ["19760401T005545Z", "-PT10M", "-PT10M"])
        self.assertNotIn("AAAAAAAA", after)
        self.assertNotIn("Chord", after)

    def test_one_reminder_is_removed_by_passing_the_others(self):
        self.update(event_id=UID, reminders=[30])
        after = self.after()
        self.assertRestUntouched(TRAINING, after, touched=STAMP, alarms_gone=("BBBBBBBB",))
        self.assertNotIn("BBBBBBBB", after)
        self.assertIn("UID:AAAAAAAA-0000-4000-8000-000000000001", after)

    def test_all_reminders_are_removed_with_clear(self):
        result = self.update(event_id=UID, clear=["reminders"])
        self.assertEqual(result["reminders"], [])
        after = self.after()
        self.assertRestUntouched(TRAINING, after, touched=STAMP, alarms_gone=("AAAAAAAA", "BBBBBBBB", "CCCCCCCC"))
        # Apple's own "no alert" marker is all that is left.
        self.assertEqual(triggers(after), ["19760401T005545Z"])
        self.assertEqual(self.check(days_ahead=5)[0]["reminders"], [])

    def test_an_empty_list_changes_nothing(self):
        failure = self.fails(self.update, event_id=UID, reminders=[])
        self.assertEqual(failure.code, "invalid_arguments")
        self.assertIn("clear", failure.public_message)
        self.assertEqual(self.after(), TRAINING)
        self.assertEqual(self.fake.puts(), [])

    def test_a_place_is_replaced_and_the_old_map_entry_goes_with_it(self):
        result = self.update(event_id=UID, location="Sporthalle Süd, Am Kanal 5; Eingang B")
        self.assertEqual(result["location"], "Sporthalle Süd, Am Kanal 5; Eingang B")
        after = self.after()
        self.assertRestUntouched(TRAINING, after, touched=PLACE + STAMP)
        self.assertNotIn("X-APPLE-STRUCTURED-LOCATION", after)
        self.assertEqual(after.count("LOCATION:Sporthalle Süd\\, Am Kanal 5\\; Eingang B"), 2)
        for event in events_of(after):
            self.assertEqual(str(event["LOCATION"]), "Sporthalle Süd, Am Kanal 5; Eingang B")
            self.assertEqual(len(alarms_of(event)), len(alarms_of(event)))
        self.assertEqual(triggers(after), triggers(TRAINING))
        # The new place stands where the old one stood.
        names = [line.name for line in caltext.read_lines(after)]
        self.assertEqual(names.index("LOCATION"), [l.name for l in caltext.read_lines(TRAINING)].index("LOCATION"))

    def test_a_place_is_removed_with_clear(self):
        result = self.update(event_id=UID, clear=["location"])
        self.assertEqual(result["location"], "")
        after = self.after()
        self.assertRestUntouched(TRAINING, after, touched=PLACE + STAMP)
        self.assertNotIn("LOCATION", after)

    def test_notes_are_added_replaced_and_removed(self):
        notes = (
            "Hallenschuhe, Trinkflasche; Ausweis.\nTrainer: Jörg Großmann\n"
            + "Bei Verspätung bitte über den Hintereingang – der Hausmeister öffnet. " * 3
        ).strip()
        result = self.update(event_id=UID, description=notes)
        self.assertEqual(result["description"], notes)
        added = self.after()
        self.assertRestUntouched(TRAINING, added, touched=STAMP)
        for piece in added.encode("utf-8").split(b"\r\n"):
            self.assertLessEqual(len(piece), 75)
            piece.decode("utf-8")
        for event in events_of(added):
            self.assertEqual(str(event["DESCRIPTION"]), notes)
            # The notes are the event's, not an alarm's.
            self.assertTrue(all(str(a.get("DESCRIPTION", "Reminder")) == "Reminder" for a in alarms_of(event)))

        self.update(event_id=UID, description="Fällt aus")
        replaced = self.after()
        self.assertRestUntouched(TRAINING, replaced, touched=STAMP)
        self.assertEqual(replaced.count("DESCRIPTION:Fällt aus"), 2)
        self.assertNotIn("Hallenschuhe", replaced)

        self.update(event_id=UID, clear=["description"])
        removed = self.after()
        self.assertRestUntouched(TRAINING, removed, touched=STAMP)
        self.assertEqual(removed.count("DESCRIPTION:"), 2)  # the alarms' own
        self.assertEqual(self.home.events[f"{UID}.ics"][1], 4)

    def test_several_things_change_in_one_call(self):
        result = self.update(
            event_id=UID, summary="Training (Halle)", location="Halle 2",
            description="Neu", reminders=[30, 1440, 0],
        )
        self.assertEqual(result["summary"], "Training (Halle)")
        after = self.after()
        self.assertRestUntouched(TRAINING, after, touched=PLACE + STAMP + ("SUMMARY",))
        self.assertEqual(len(self.fake.puts()), 1)
        master = events_of(after)[0]
        self.assertEqual(str(master["SUMMARY"]), "Training (Halle)")
        self.assertEqual(len(master["ATTENDEE"] if isinstance(master["ATTENDEE"], list) else [master["ATTENDEE"]]), 1)

    def test_empty_fields_that_come_along_do_not_empty_the_event(self):
        """A model fills what it does not mean with nothing."""
        self.update(event_id=UID, reminders=[30, 1440, 5], location="", description="  ", summary="",
                    clear=[], calendar_name="")
        after = self.after()
        self.assertRestUntouched(TRAINING, after, touched=STAMP)
        self.assertIn("LOCATION:Turnhalle Grundschule", after)

    def test_the_id_of_one_occurrence_finds_the_event(self):
        listed = self.check(days_ahead=5)[0]
        self.assertIn("@", listed["id"])
        result = self.update(event_id=listed["id"], reminders=[45])
        self.assertEqual(result["uid"], UID)
        self.assertIn("TRIGGER:-PT45M", self.after())

    def test_a_snooze_goes_with_the_alarm_it_belongs_to_and_a_fixed_alert_stays(self):
        fixed = [
            "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Reminder",
            "TRIGGER;VALUE=DATE-TIME:20270101T090000Z", "UID:FIXED-1", "END:VALARM",
        ]
        snooze = [
            "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Reminder",
            "TRIGGER;VALUE=DATE-TIME:20270102T091500Z", "UID:SNOOZE-1",
            "RELATED-TO:ALARM-15", "END:VALARM",
        ]
        text = plain(
            "UID:x-1", "SUMMARY:Kino", f"DTSTART:{DAY}T190000Z",
            "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Reminder", "TRIGGER:-PT15M",
            "UID:ALARM-15", "END:VALARM", *fixed, *snooze,
        )
        self.home.put("x-1.ics", text)
        self.update(event_id="x-1", reminders=[60])
        after = self.home.text("x-1.ics")
        self.assertIn("UID:FIXED-1", after)
        self.assertNotIn("SNOOZE-1", after)
        self.assertNotIn("ALARM-15", after)
        self.assertIn("TRIGGER:-PT1H", after)

        self.update(event_id="x-1", clear=["reminders"])
        self.assertNotIn("VALARM", self.home.text("x-1.ics"))

    def test_an_event_selu_created_can_be_changed_afterwards(self):
        created = self.create(summary="Elternabend", start="2027-02-01T19:00:00",
                              calendar_name="Work", reminders=[60])
        result = self.update(event_id=created["uid"], location="Aula", reminders=[60, 1440])
        self.assertEqual(result["calendar"], "Work")
        self.assertEqual(result["location"], "Aula")
        self.assertEqual(result["start"], "2027-02-01T19:00:00")
        self.assertEqual([entry["minutes_before"] for entry in result["reminders"]], [1440, 60])
        event = events_of(self.only_event_text(self.work))[0]
        # Still a time on the wall, as it was created.
        self.assertIsNone(event["DTSTART"].dt.tzinfo)

    def test_an_event_under_another_file_name_is_found_among_the_coming_events(self):
        """An event made elsewhere need not be named after its UID, and
        iCloud does not answer a search for a UID."""
        self.work.put("some-other-name.ics", plain(
            "UID:web-77@example.org", "SUMMARY:Review", f"DTSTART:{DAY}T100000Z", f"DTEND:{DAY}T110000Z"))
        result = self.update(event_id="web-77@example.org", reminders=[15])
        self.assertEqual(result["calendar"], "Work")
        self.assertIn("TRIGGER:-PT15M", self.work.text("some-other-name.ics"))
        self.assertEqual(len(self.work.events), 1)

        # Where the search for a UID is answered, it is used.
        self.fake.uid_search_works = True
        self.fake.requests.clear()
        self.update(event_id="web-77@example.org", reminders=[20])
        self.assertIn("TRIGGER:-PT20M", self.work.text("some-other-name.ics"))

    def test_the_event_is_written_only_if_nobody_changed_it_meanwhile(self):
        self.update(event_id=UID, reminders=[30, 1440, 5])
        method, path, headers = self.fake.puts()[0]
        self.assertEqual(path, f"/cal/home/{UID}.ics")
        self.assertEqual(headers.get("If-Match"), f'"home-{UID}.ics-1"')
        self.assertIn("text/calendar", headers.get("Content-Type"))

        # The iPhone moves the event between reading and writing.
        elsewhere = self.after().replace("SUMMARY:Training", "SUMMARY:Training (verlegt)")
        self.fake.before_put = lambda: self.home.put(f"{UID}.ics", elsewhere)
        failure = self.fails(self.update, event_id=UID, reminders=[10])
        self.assertEqual(failure.code, "event_changed")
        self.assertEqual(self.after(), elsewhere)

    def test_an_event_that_may_not_be_changed_is_said(self):
        self.home.read_only = True
        failure = self.fails(self.update, event_id=UID, location="Halle 2")
        self.assertEqual(failure.code, "event_not_editable")
        self.assertEqual(self.after(), TRAINING)

    def test_an_event_that_is_not_there_is_said(self):
        failure = self.fails(self.update, event_id="nope-1", reminders=[15])
        self.assertEqual(failure.code, "event_not_found")
        self.assertIn("check_calendar", failure.public_message)
        failure = self.fails(self.update, event_id=UID, reminders=[15], calendar_name="Work")
        self.assertEqual(failure.code, "event_not_found")
        self.assertIn("'Work'", failure.public_message)
        self.assertEqual(self.fake.puts(), [])

    def test_what_is_wrong_with_a_call_is_said_plainly(self):
        def code(**args):
            return self.fails(self.update, **args).code

        self.assertEqual(code(reminders=[15]), "invalid_arguments")
        self.assertEqual(code(event_id="no-uid-0123456789abcdef", reminders=[15]), "invalid_arguments")
        self.assertEqual(code(event_id=UID), "invalid_arguments")
        self.assertEqual(code(event_id=UID, clear=["attendees"]), "invalid_arguments")
        self.assertEqual(code(event_id=UID, clear=["location"], location="Halle"), "invalid_arguments")
        self.assertEqual(code(event_id=UID, reminders=["soon"]), "invalid_reminders")
        self.assertEqual(code(event_id=UID, reminders=[15], calendar_name="Nope"), "unknown_calendar")
        self.assertEqual(self.after(), TRAINING)
        self.assertEqual(self.fake.puts(), [])

    def test_clear_arrives_as_text_too(self):
        self.update(event_id=UID, clear='["location", "reminders"]')
        after = self.after()
        self.assertNotIn("LOCATION", after)
        self.assertEqual(triggers(after), ["19760401T005545Z"])

    def test_the_tool_answers_through_the_capability_as_the_others_do(self):
        import capability_pb2

        request = capability_pb2.InvokeRequest(
            tool_name="update_calendar_event",
            args_json=json.dumps({"event_id": UID, "reminders": [30, 1440, 15]}).encode(),
            config_json=json.dumps(self.config).encode(),
        )
        response = server.PimCapabilityServicer().Invoke(request, None)
        self.assertEqual(response.error, "")
        result = json.loads(response.result_json)
        self.assertEqual([entry["minutes_before"] for entry in result["reminders"]], [1440, 30, 15])


if __name__ == "__main__":
    unittest.main()
