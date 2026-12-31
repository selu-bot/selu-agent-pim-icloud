"""The text of a calendar event (iCalendar, RFC 5545): its reminders,
changing an event that is already on the server, and taking one occurrence
out of a repeating event.

An event is changed in its own text.  Only the lines that are asked for are
replaced; every other line goes back to the server as it came: the
repetition rule, the invited people, the time zone, alarms that were not
touched, and whatever Apple's own apps keep in the event.
"""

import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional, Union
from uuid import uuid4

import icalendar
import recurring_ical_events

# Apple Calendar offers two alerts per event and keeps more when it is
# handed more; a handful is plenty for a person.
MAX_REMINDERS = 5
# A year before the start, a week after it (the last days of a long trip).
MOST_MINUTES_BEFORE = 366 * 24 * 60
MOST_MINUTES_AFTER = 7 * 24 * 60

CLEARABLE = ("location", "description", "reminders")


class ReminderError(ValueError):
    """Reminders that cannot be read; the message is for the model."""


# ── Reminders as the model gives them ────────────────────────────────────────


def parse_reminders(value: Any) -> Optional[list[int]]:
    """The reminders of a tool call as minutes before the start, in the
    order given and each once.  None when none were given.

    A list of whole numbers is what the tool asks for.  What arrives is
    read generously: one number, numbers as text, a list written as text,
    and the entries `check_calendar` returns (`{"minutes_before": 15}`).
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip().strip("[]")
        if not text:
            return None
        value = [part for part in re.split(r"[,\s]+", text) if part]
    elif isinstance(value, (int, float, dict)):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise ReminderError("reminders must be a list of whole numbers: minutes before the start.")

    minutes: list[int] = []
    for entry in value:
        if isinstance(entry, dict):
            if "minutes_before" not in entry:
                # A reminder at a fixed time, as it is read back: it cannot
                # be set here and is not touched either.
                continue
            entry = entry["minutes_before"]
        if isinstance(entry, str):
            entry = entry.strip().strip('"')
        try:
            if isinstance(entry, bool):
                raise ValueError
            number = float(entry)
            if not math.isfinite(number) or number != int(number):
                raise ValueError
        except (TypeError, ValueError):
            raise ReminderError(
                "Each reminder must be a whole number of minutes before the start "
                "(0 = at the start, 15, 60, 1440 = one day before)."
            ) from None
        number = int(number)
        if number > MOST_MINUTES_BEFORE or number < -MOST_MINUTES_AFTER:
            raise ReminderError(
                "A reminder can be at most a year before the start and a week after it."
            )
        if number not in minutes:
            minutes.append(number)
    if len(minutes) > MAX_REMINDERS:
        raise ReminderError(f"An event can have at most {MAX_REMINDERS} reminders.")
    return minutes


def trigger_text(minutes_before: int) -> str:
    """Minutes before the start as Apple Calendar writes them: -PT15M,
    -PT1H, -P1D, -PT15H (the day before at 09:00 for an all-day event),
    PT9H (on the day at 09:00), PT0S (at the start)."""
    if minutes_before == 0:
        return "PT0S"
    sign = "-" if minutes_before > 0 else ""
    days, rest = divmod(abs(minutes_before), 24 * 60)
    hours, minutes = divmod(rest, 60)
    text = f"{sign}P"
    if days and not rest:
        return f"{text}{days}D"
    # The day before at 09:00 is -PT15H, two days before at 09:00 -P1DT15H.
    if days:
        text += f"{days}D"
    text += "T"
    if hours:
        text += f"{hours}H"
    if minutes:
        text += f"{minutes}M"
    return text


DURATION = re.compile(
    r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$",
    re.IGNORECASE,
)


def minutes_before_of(duration: str) -> Optional[int]:
    """What `trigger_text` writes, read back.  None when it is no duration
    or not a whole number of minutes."""
    found = DURATION.match(duration.strip())
    if not found or not any(found.groups()[1:]):
        return None
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in found.groups()[1:])
    if seconds % 60:
        return None
    total = ((weeks * 7 + days) * 24 + hours) * 60 + minutes + seconds // 60
    return total if found.group(1) == "-" else -total


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def reminder_words(minutes_before: int, all_day: bool) -> str:
    """A reminder in words, for the model to pass on."""
    if all_day:
        # The start of an all-day event is 00:00 of its first day.
        days_before, minute_of_day = divmod(minutes_before, 24 * 60)
        if minute_of_day:
            days_before += 1
            minute_of_day = 24 * 60 - minute_of_day
        clock = f"{minute_of_day // 60:02d}:{minute_of_day % 60:02d}"
        if days_before == 0:
            day = "on the day"
        elif days_before > 0:
            day = f"{plural(days_before, 'day')} before"
        else:
            day = f"{plural(-days_before, 'day')} after the first day"
        return f"{day} at {clock}"
    if minutes_before == 0:
        return "at the start"
    days, rest = divmod(abs(minutes_before), 24 * 60)
    hours, minutes = divmod(rest, 60)
    parts = [
        plural(count, word)
        for count, word in ((days, "day"), (hours, "hour"), (minutes, "minute")) if count
    ]
    return " ".join(parts) + (" before" if minutes_before > 0 else " after the start")


# ── Reminders as they are read from an event ─────────────────────────────────


def reminders_of(component: Any) -> list[dict]:
    """The reminders of a parsed event (an `icalendar` VEVENT), soonest
    last: `minutes_before` the start and the same in words (`when`), or
    `at` for the rare reminder at a fixed time."""
    start = getattr(component.get("DTSTART"), "dt", None)
    all_day = start is not None and not isinstance(start, datetime)
    end = getattr(component.get("DTEND"), "dt", None)
    if end is None and start is not None and component.get("DURATION") is not None:
        end = start + component.get("DURATION").dt

    found: list[dict] = []
    for alarm in getattr(component, "subcomponents", []):
        if alarm.name != "VALARM":
            continue
        # Apple writes an alarm with ACTION:NONE to say "no alert".
        if str(alarm.get("ACTION", "")).strip().upper() == "NONE":
            continue
        trigger = alarm.get("TRIGGER")
        when = getattr(trigger, "dt", None)
        if isinstance(when, timedelta):
            related = str(getattr(trigger, "params", {}).get("RELATED", "START")).upper()
            if related == "END":
                if start is None or end is None:
                    continue
                try:
                    when = when + (end - start)
                except TypeError:
                    continue
            seconds = when.total_seconds()
            minutes = int(-seconds // 60) if seconds <= 0 else -int(seconds // 60)
            found.append({"minutes_before": minutes, "when": reminder_words(minutes, all_day)})
        elif isinstance(when, datetime):
            if when.tzinfo is not None:
                when = when.astimezone(timezone.utc)
            found.append({"at": when.isoformat(), "when": f"at {when.isoformat()}"})
        elif isinstance(when, date):
            found.append({"at": when.isoformat(), "when": f"on {when.isoformat()}"})
    found.sort(key=lambda entry: (-entry.get("minutes_before", 0), entry.get("at", "")))
    return found


# ── Lines of an event ────────────────────────────────────────────────────────


def escape_text(value: str) -> str:
    """A text value as a line may carry it (RFC 5545, 3.3.11)."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return (
        value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    )


def fold(line: str) -> str:
    """A line in pieces of at most 75 bytes, as the standard asks; a
    letter of several bytes (ä, ß, an emoji) is never cut in two."""
    raw = line.encode("utf-8")
    pieces = []
    room = 75
    while len(raw) > room:
        cut = room
        while cut > 1 and (raw[cut] & 0xC0) == 0x80:
            cut -= 1
        pieces.append(raw[:cut])
        raw = raw[cut:]
        # Every further piece starts with the blank that marks it.
        room = 74
    pieces.append(raw)
    return "\r\n ".join(piece.decode("utf-8") for piece in pieces)


class Line:
    """One line of an event: what it says, and how it was written."""

    __slots__ = ("text", "written")

    def __init__(self, text: str, written: Optional[str] = None) -> None:
        self.text = text
        # A line that is not changed goes back exactly as it came.
        self.written = fold(text) if written is None else written

    @property
    def name(self) -> str:
        return re.split(r"[;:]", self.text, maxsplit=1)[0].strip().upper()

    @property
    def value(self) -> str:
        """What follows the colon that ends the name and its parameters
        (a parameter in quotes may hold a colon of its own)."""
        quoted = False
        for index, char in enumerate(self.text):
            if char == '"':
                quoted = not quoted
            elif char == ":" and not quoted:
                return self.text[index + 1:]
        return ""

    @property
    def parameters(self) -> str:
        head = self.text[: len(self.text) - len(self.value) - 1]
        return head.partition(";")[2].upper()


def read_lines(text: str) -> list[Line]:
    lines: list[Line] = []
    for physical in re.split(r"\r\n|\n|\r", text):
        if physical[:1] in (" ", "\t") and lines:
            lines[-1].text += physical[1:]
            lines[-1].written += "\r\n" + physical
        elif physical:
            lines.append(Line(physical, physical))
    return lines


def write_lines(lines: Iterable[Line]) -> str:
    return "".join(line.written + "\r\n" for line in lines)


def block_end(lines: list[Line], begin: int) -> int:
    """The index of the END that closes the BEGIN at `begin`."""
    depth = 0
    for index in range(begin, len(lines)):
        if lines[index].name == "BEGIN":
            depth += 1
        elif lines[index].name == "END":
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("an event's text ends before the event does")


def uids_in(text: str) -> set[str]:
    """The UIDs of the events in a calendar text."""
    found = set()
    stack: list[str] = []
    for line in read_lines(text):
        if line.name == "BEGIN":
            stack.append(line.value.strip().upper())
        elif line.name == "END":
            if stack:
                stack.pop()
        elif line.name == "UID" and stack and stack[-1] == "VEVENT":
            found.add(line.value.strip())
    return found


# ── Changing an event ────────────────────────────────────────────────────────


def alarm_lines(minutes_before: int) -> list[Line]:
    """An alert as Apple Calendar writes its own: shown on the screen, with
    the id Apple's apps look for under both of its names."""
    alarm_id = str(uuid4()).upper()
    return [
        Line("BEGIN:VALARM"),
        Line(f"X-WR-ALARMUID:{alarm_id}"),
        Line(f"UID:{alarm_id}"),
        Line(f"TRIGGER:{trigger_text(minutes_before)}"),
        Line("DESCRIPTION:Reminder"),
        Line("ACTION:DISPLAY"),
        Line("END:VALARM"),
    ]


class Alarm:
    """An alarm that is in an event, as far as changing it needs to know."""

    def __init__(self, lines: list[Line]) -> None:
        self.lines = lines
        own = {}
        depth = 0
        for line in lines:
            if line.name == "BEGIN":
                depth += 1
            elif line.name == "END":
                depth -= 1
            elif depth == 1:
                own.setdefault(line.name, line)
        action = own.get("ACTION")
        trigger = own.get("TRIGGER")
        self.ids = {
            own[name].value.strip() for name in ("UID", "X-WR-ALARMUID") if name in own
        }
        self.belongs_to = own["RELATED-TO"].value.strip() if "RELATED-TO" in own else ""
        # "No alert", as Apple writes it: not a reminder, and it stays.
        self.says_none = action is not None and action.value.strip().upper() == "NONE"
        self.minutes_before: Optional[int] = None
        self.fixed_time = False
        if trigger is not None:
            value = trigger.value.strip()
            if "VALUE=DATE-TIME" in trigger.parameters or re.match(r"^\d{8}", value):
                self.fixed_time = True
            elif "RELATED=END" not in trigger.parameters:
                self.minutes_before = minutes_before_of(value)


# What Apple's apps keep next to a place or a note, and what would go on
# showing the old one.
GOES_WITH = {
    "LOCATION": ("LOCATION", "X-APPLE-STRUCTURED-LOCATION"),
    "DESCRIPTION": ("DESCRIPTION", "X-ALT-DESC"),
    "SUMMARY": ("SUMMARY",),
}


def changed_event(
    lines: list[Line],
    texts: dict[str, Optional[str]],
    reminders: Optional[list[int]],
    stamp: str,
) -> list[Line]:
    """One VEVENT, from BEGIN to END, with the changes made."""
    # The event's own lines and the blocks inside it, in their order.
    parts: list[Any] = []
    index = 1
    while index < len(lines) - 1:
        if lines[index].name == "BEGIN":
            end = block_end(lines, index)
            parts.append(lines[index:end + 1])
            index = end + 1
        else:
            parts.append(lines[index])
            index += 1

    # Texts: the new line takes the place of the old one.
    new_lines = {
        name: (Line(f"{name}:{escape_text(text)}") if text else None)
        for name, text in texts.items()
    }
    new_lines["LAST-MODIFIED"] = Line(f"LAST-MODIFIED:{stamp}")
    dropped = {
        other: name for name in texts for other in GOES_WITH[name]
    }
    dropped["LAST-MODIFIED"] = "LAST-MODIFIED"
    placed: set[str] = set()
    kept: list[Any] = []
    for part in parts:
        if isinstance(part, Line) and part.name in dropped:
            name = dropped[part.name]
            if part.name == name and name not in placed and new_lines[name] is not None:
                kept.append(new_lines[name])
                placed.add(name)
            continue
        kept.append(part)
    last_line = max(
        (position for position, part in enumerate(kept) if isinstance(part, Line)), default=-1
    )
    added = [
        line for name, line in new_lines.items() if line is not None and name not in placed
    ]
    kept[last_line + 1:last_line + 1] = added

    # Reminders: the ones asked for are what the event has afterwards.  An
    # alarm that is already there for one of them is left as it is.
    if reminders is not None:
        wanted = list(reminders)
        gone: set[str] = set()
        alarms = [
            (position, Alarm(part)) for position, part in enumerate(kept)
            if not isinstance(part, Line) and part[0].value.strip().upper() == "VALARM"
        ]
        remove: set[int] = set()
        for position, alarm in alarms:
            if alarm.says_none or alarm.fixed_time:
                continue
            if alarm.minutes_before is not None and alarm.minutes_before in wanted:
                wanted.remove(alarm.minutes_before)
                continue
            remove.add(position)
            gone |= alarm.ids
        for position, alarm in alarms:
            # A reminder at a fixed time cannot be asked for here: it stays,
            # unless every reminder goes or it is the snooze of one that went.
            if alarm.says_none:
                continue
            if alarm.fixed_time and (not reminders or alarm.belongs_to in gone):
                remove.add(position)
        kept = [part for position, part in enumerate(kept) if position not in remove]
        for minutes in wanted:
            kept.append(alarm_lines(minutes))

    result = [lines[0]]
    for part in kept:
        if isinstance(part, Line):
            result.append(part)
        else:
            result.extend(part)
    result.append(lines[-1])
    return result


def change_event(
    text: str,
    uid: str,
    *,
    summary: Optional[str] = None,
    location: Optional[str] = None,
    description: Optional[str] = None,
    reminders: Optional[list[int]] = None,
    now: Optional[datetime] = None,
) -> str:
    """The text of a calendar resource with the event `uid` changed.

    None leaves a thing as it is; an empty text removes the place or the
    note, an empty list every reminder.  A repeating event is changed as a
    whole: the event itself and the occurrences that were changed on their
    own.  Everything that is not named stays as it was written.
    """
    texts = {
        name: value for name, value in
        (("SUMMARY", summary), ("LOCATION", location), ("DESCRIPTION", description))
        if value is not None
    }
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = read_lines(text)
    result: list[Line] = []
    index = 0
    depth = 0
    changed = 0
    while index < len(lines):
        line = lines[index]
        if line.name == "BEGIN" and line.value.strip().upper() == "VEVENT" and depth == 1:
            end = block_end(lines, index)
            block = lines[index:end + 1]
            if uid in uids_in(write_lines(block)):
                block = changed_event(block, texts, reminders, stamp)
                changed += 1
            result.extend(block)
            index = end + 1
            continue
        if line.name == "BEGIN":
            depth += 1
        elif line.name == "END":
            depth -= 1
        result.append(line)
        index += 1
    if not changed:
        raise ValueError("the event is not in the text")
    return write_lines(result)


def add_reminders(text: str, reminders: list[int]) -> str:
    """The text of a new event with its reminders put in."""
    lines = read_lines(text)
    result: list[Line] = []
    for index, line in enumerate(lines):
        if line.name == "END" and line.value.strip().upper() == "VEVENT":
            for minutes in reminders:
                result.extend(alarm_lines(minutes))
        result.append(line)
    return write_lines(result)


# ── A repeating event and its occurrences ────────────────────────────────────
#
# Deleting needs to know what an event is before anything goes: whether it
# repeats, which occurrence a date means, and what the event's text is with
# that one occurrence taken out.

When = Union[date, datetime]


def read_when(value: Any) -> Optional[When]:
    """A start as `check_calendar` lists it (`2027-01-12`,
    `2027-01-12T18:00:00+01:00`), as a date or a time.  None when it is
    neither."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return date.fromisoformat(text)
        return datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None


def same_start(one: When, other: When) -> bool:
    """Whether two starts are the same moment.  A day stands for whatever
    starts on it; a time without a zone is the time on the wall."""
    one_is_day = not isinstance(one, datetime)
    other_is_day = not isinstance(other, datetime)
    if one_is_day and other_is_day:
        return one == other
    if one_is_day or other_is_day:
        day, moment = (one, other) if one_is_day else (other, one)
        return moment.date() == day
    if (one.tzinfo is None) == (other.tzinfo is None):
        return one == other
    aware, naive = (one, other) if one.tzinfo is not None else (other, one)
    return (
        aware.replace(tzinfo=None) == naive
        or aware.astimezone(timezone.utc).replace(tzinfo=None) == naive
    )


def more_exact(one: When, other: When) -> When:
    """Of two ways to write one start, the one that says more: a moment
    with its zone before a time on the wall, a time before a day."""
    def exactness(value: When) -> int:
        if not isinstance(value, datetime):
            return 0
        return 1 if value.tzinfo is None else 2
    return other if exactness(other) > exactness(one) else one


def day_of(value: When) -> date:
    return value.date() if isinstance(value, datetime) else value


def start_of(component: Any) -> Optional[When]:
    return getattr(component.get("DTSTART"), "dt", None)


def when_text(value: Optional[When]) -> str:
    return value.isoformat() if value is not None else ""


FREQUENCIES = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month", "YEARLY": "year"}


def rule_words(rule: Any) -> str:
    """A repetition rule in words, as far as words are certain: how often,
    and when it ends.  The rest (which weekdays) is in the occurrences."""
    if rule is None:
        return "on several dates"

    def first(name: str) -> Any:
        value = rule.get(name)
        return value[0] if isinstance(value, list) and value else value

    unit = FREQUENCIES.get(str(first("FREQ") or "").upper())
    if unit is None:
        return "repeatedly"
    try:
        interval = int(first("INTERVAL") or 1)
    except (TypeError, ValueError):
        interval = 1
    words = f"every {unit}" if interval == 1 else f"every {interval} {unit}s"
    until, count = first("UNTIL"), first("COUNT")
    if until is not None:
        words += f" until {until.date().isoformat() if isinstance(until, datetime) else until.isoformat()}"
    elif count is not None:
        words += f", {count} times in all"
    else:
        words += " with no end"
    return words


class NotOneDate(ValueError):
    """A start that more than one occurrence fits: a day on which the
    event takes place twice, or a time on the wall that is two moments."""

    def __init__(self, starts: list[str]) -> None:
        super().__init__("more than one occurrence starts then")
        self.starts = starts


class ChangedWithLaterDates(ValueError):
    """The occurrence was changed together with every date after it
    (RANGE=THISANDFUTURE): taking it out alone would change those too."""


class NotTakenOutCleanly(ValueError):
    """Read again, the text without the date is not the event minus that
    one date: the date is still there, or another one went or moved."""


# How far around a date the other dates are compared before and after it
# is taken out.
COMPARED_DAYS = 400


class Series:
    """What a calendar text holds under one UID: the event itself and, for
    a repeating event, the occurrences that were changed on their own."""

    def __init__(self, text: str, uid: str) -> None:
        self.text = text
        self.uid = uid
        self.calendar = icalendar.Calendar.from_ical(text)
        # Every VEVENT of the text, in the order it is written in.
        self._all = [part for part in self.calendar.subcomponents if part.name == "VEVENT"]
        self.events = [part for part in self._all if str(part.get("UID", "")).strip() == uid]
        if not self.events:
            raise ValueError("the event is not in the text")
        # The event itself; an invitation to one date of someone else's
        # series comes without it.
        self.master = next((part for part in self.events if part.get("RECURRENCE-ID") is None), None)
        self.shown = self.master if self.master is not None else self.events[0]
        self.repeats = len(self.events) > 1 or (
            self.master is not None
            and (self.master.get("RRULE") is not None or self.master.get("RDATE") is not None)
        )

    @property
    def summary(self) -> str:
        return str(self.shown.get("SUMMARY", ""))

    @property
    def start(self) -> Optional[When]:
        return start_of(self.shown)

    @property
    def all_day(self) -> bool:
        return self.start is not None and not isinstance(self.start, datetime)

    @property
    def invited(self) -> int:
        """How many people the event was sent to."""
        attendees = self.shown.get("ATTENDEE") or []
        return len(attendees) if isinstance(attendees, list) else 1

    @property
    def rule(self) -> str:
        return rule_words(self.master.get("RRULE") if self.master is not None else None)

    def _occurrences(self, query: Iterable[Any]) -> Iterable[Any]:
        for found in query:
            if str(found.get("UID", "")).strip() == self.uid and start_of(found) is not None:
                yield found

    def occurrence(self, when: When) -> Optional[Any]:
        """The occurrence that starts at `when`, as it takes place: one
        that was moved is found at where it was moved to.  None when the
        event does not take place then.

        NotOneDate when `when` fits more than one: which of them is meant
        is never guessed.
        """
        day = day_of(when)
        around = recurring_ical_events.of(self.calendar).between(
            day - timedelta(days=1), day + timedelta(days=2)
        )
        fitting = [found for found in self._occurrences(around) if same_start(start_of(found), when)]
        if len({when_text(start_of(found)) for found in fitting}) > 1:
            raise NotOneDate(sorted({when_text(start_of(found)) for found in fitting}))
        return fitting[0] if fitting else None

    def starts_around(self, when: When) -> list[str]:
        """Every start within COMPARED_DAYS of a date, in order."""
        day = day_of(when)
        try:
            earliest = day - timedelta(days=COMPARED_DAYS)
            latest = day + timedelta(days=COMPARED_DAYS)
        except OverflowError:
            return []
        return sorted(
            when_text(start_of(found))
            for found in self._occurrences(recurring_ical_events.of(self.calendar).between(earliest, latest))
        )

    def takes_place(self) -> bool:
        """Whether the event has any date at all, however long ago."""
        days = [day_of(start_of(part)) for part in self.events if start_of(part) is not None]
        earliest = min([date(1900, 1, 2), *days]) - timedelta(days=1)
        every = recurring_ical_events.of(self.calendar).after(earliest)
        return next(iter(self._occurrences(every)), None) is not None

    def coming(self, count: int = 3, now: Optional[datetime] = None) -> list[str]:
        """The starts of the next occurrences."""
        now = now or datetime.now(timezone.utc)
        starts: list[str] = []
        for found in self._occurrences(recurring_ical_events.of(self.calendar).after(now)):
            starts.append(when_text(start_of(found)))
            if len(starts) >= count:
                break
        return starts

    def without(self, occurrence: Any, now: Optional[datetime] = None) -> Optional[str]:
        """The text with one occurrence taken out: the date is excluded
        from the repetition (EXDATE), and what was changed for that date
        alone goes with it.  Every other line stays as it was written.

        None when nothing would be left of the event: then it is the whole
        event that goes.
        """
        which = getattr(occurrence.get("RECURRENCE-ID"), "dt", None) or start_of(occurrence)
        stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines = read_lines(self.text)
        result: list[Line] = []
        index = depth = number = 0
        left = 0
        while index < len(lines):
            line = lines[index]
            if line.name == "BEGIN" and line.value.strip().upper() == "VEVENT" and depth == 1:
                end = block_end(lines, index)
                block = lines[index:end + 1]
                parsed = self._all[number] if number < len(self._all) else None
                number += 1
                index = end + 1
                if parsed is None or str(parsed.get("UID", "")).strip() != self.uid:
                    result.extend(block)
                    continue
                changed_alone = getattr(parsed.get("RECURRENCE-ID"), "dt", None)
                if changed_alone is not None:
                    if same_start(changed_alone, which):
                        if getattr(parsed.get("RECURRENCE-ID"), "params", {}).get("RANGE"):
                            raise ChangedWithLaterDates("the date was changed together with the dates after it")
                        continue
                    result.extend(block)
                else:
                    result.extend(excluding(block, start_of(parsed), which, stamp))
                left += 1
                continue
            if line.name == "BEGIN":
                depth += 1
            elif line.name == "END":
                depth -= 1
            result.append(line)
            index += 1
        if not left:
            return None
        text = write_lines(result)
        # Read back: what goes to the server must be an event a calendar
        # can read, and one that still takes place at least once.
        after = Series(text, self.uid)
        gone = start_of(occurrence)
        if after.occurrence(gone) is not None:
            raise NotTakenOutCleanly("the date is still there after it was taken out")
        # And every other date is where it was: one date goes, no more.
        expected = self.starts_around(gone)
        if when_text(gone) in expected:
            expected.remove(when_text(gone))
        if after.starts_around(gone) != expected:
            raise NotTakenOutCleanly("other dates changed when the date was taken out")
        if not after.takes_place():
            return None
        return text


def excluding(block: list[Line], start: Optional[When], which: When, stamp: str) -> list[Line]:
    """The lines of a repeating event with one more date it does not take
    place on, written the way the event writes its own start."""
    own: list[int] = []
    depth = 0
    for position, line in enumerate(block):
        if line.name == "BEGIN":
            depth += 1
        elif line.name == "END":
            depth -= 1
        elif depth == 1:
            own.append(position)
    start_line = next((block[position] for position in own if block[position].name == "DTSTART"), None)
    head = start_line.text[: len(start_line.text) - len(start_line.value) - 1] if start_line else ""
    zone = re.search(r'(?i);TZID=("[^"]*"|[^;:]*)', head)
    if not isinstance(start, datetime):
        day = which.date() if isinstance(which, datetime) else which
        excluded = f"EXDATE;VALUE=DATE:{day:%Y%m%d}"
    else:
        if not isinstance(which, datetime):
            which = datetime.combine(which, start.timetz())
        if zone and (start.tzinfo is None or which.tzinfo is None):
            # A zone by a name nobody here knows, or a date written without
            # one: the time on the wall, in the zone the start names.
            if which.tzinfo is not None:
                raise ValueError("the zone of the event is not known")
            excluded = f"EXDATE;TZID={zone.group(1)}:{which:%Y%m%dT%H%M%S}"
        elif start.tzinfo is None or which.tzinfo is None:
            excluded = f"EXDATE:{which.replace(tzinfo=None):%Y%m%dT%H%M%S}"
        elif zone:
            excluded = f"EXDATE;TZID={zone.group(1)}:{which.astimezone(start.tzinfo):%Y%m%dT%H%M%S}"
        else:
            excluded = f"EXDATE:{which.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"

    # After the dates that are excluded already, else after the rule, else
    # after the start.
    after = None
    for name in ("EXDATE", "RRULE", "DTSTART"):
        places = [position for position in own if block[position].name == name]
        if places:
            after = places[-1]
            break
    added = [Line(excluded)]
    if not any(block[position].name == "LAST-MODIFIED" for position in own):
        added.append(Line(f"LAST-MODIFIED:{stamp}"))
    result: list[Line] = []
    for position, line in enumerate(block):
        if position in own and line.name == "LAST-MODIFIED":
            line = Line(f"LAST-MODIFIED:{stamp}")
        result.append(line)
        if position == (after if after is not None else 0):
            result.extend(added)
    return result
