"""The text of a calendar event (iCalendar, RFC 5545): its reminders, and
changing an event that is already on the server.

An event is changed in its own text.  Only the lines that are asked for are
replaced; every other line goes back to the server as it came: the
repetition rule, the invited people, the time zone, alarms that were not
touched, and whatever Apple's own apps keep in the event.
"""

import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from uuid import uuid4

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
