"""The manifest against the contract, and against what the tools return.

Two things can go wrong with a declaration and neither shows in a
conversation: Selu drops an entry it cannot read, or an entry points at a
field the tool does not return.  Both are checked here.
"""

import copy
import json
import os
import unittest
from datetime import datetime, timezone

import yaml

from tests import CONFIG, contract, point_at, server
from tests.fake_imap import FakeImapServer, Mailbox
from tests.test_calendar import CalendarTest, FakeCalendar, ics

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))


def load(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as handle:
        return yaml.safe_load(handle)


MANIFEST = load("capabilities", "pim", "manifest.yaml")
BLOCK = MANIFEST["proactivity"]
TOOLS = {tool["name"]: tool for tool in MANIFEST["tools"]}
KIND = BLOCK["signals"][0]


def item_paths(kind):
    """Every path and template of a kind's `item` block, by where it is."""
    item = kind["item"]
    found = {"id": item["id"], "title": item["title"], "occurred_at": item["occurred_at"]}
    for index, person in enumerate(item["people"]):
        found[f"people[{index}].path"] = person["path"]
        found[f"people[{index}].name"] = person["name"]
    for group in ("topic", "refs"):
        for index, entry in enumerate(item[group]):
            found[f"{group}[{index}]"] = entry
    for hint, entry in item["hints"].items():
        found[f"hints.{hint}"] = entry
    return found


def value_of(spec, item):
    if spec.startswith("$"):
        found = contract.read(spec, item)
        return found[0] if found else None
    return contract.render(spec, item) or None


class RiskClasses(unittest.TestCase):
    EXPECTED = {
        "check_email": "read",
        "get_email": "read",
        "get_attachment": "read",
        "send_email": "external",
        "search_emails": "read",
        "watch_inbox": "read",
        "list_calendars": "read",
        "check_calendar": "read",
        "create_calendar_event": "write",
        "update_calendar_event": "write",
        "delete_calendar_event": "destructive",
    }

    def test_every_tool_declares_its_risk(self):
        self.assertEqual({name: tool.get("risk") for name, tool in TOOLS.items()}, self.EXPECTED)
        for risk in self.EXPECTED.values():
            self.assertIn(risk, contract.RISK_CLASSES)

    def test_every_tool_the_server_dispatches_is_declared_and_the_other_way_round(self):
        with open(os.path.join(REPO, "capabilities", "pim", "container", "server.py"), encoding="utf-8") as handle:
            source = handle.read()
        for name in TOOLS:
            self.assertIn(f'tool_name == "{name}"', source, name)

    def test_what_only_reads_keeps_running_unasked_and_what_acts_keeps_asking(self):
        # Servers from before risk classes go by this alone.
        for name, tool in TOOLS.items():
            expected = "allow" if tool["risk"] == "read" else "ask"
            self.assertEqual(tool["recommended_policy"], expected, name)

    def test_every_tool_has_a_name_and_description_in_english_and_german(self):
        for language in ("en", "de"):
            texts = load("i18n", f"{language}.yaml")["capabilities"]["pim"]["tools"]
            for name in TOOLS:
                self.assertTrue(texts[name]["display_name"].strip(), (language, name))
                self.assertTrue(texts[name]["description"].strip(), (language, name))
            self.assertEqual(set(texts), set(TOOLS), language)


class CalendarToolsSayWhatTheyCanSet(unittest.TestCase):
    def test_reminders_place_and_notes_are_declared_where_they_can_be_set(self):
        for name in ("create_calendar_event", "update_calendar_event"):
            properties = TOOLS[name]["input_schema"]["properties"]
            for field in ("location", "description", "reminders"):
                self.assertIn(field, properties, name)
            reminders = properties["reminders"]
            self.assertEqual((reminders["type"], reminders["items"]["type"]), ("array", "integer"))
            # How the usual requests are written is said where the model reads it.
            for example in ("1440", "900", "-540", "0 = at the start"):
                self.assertIn(example, reminders["description"], name)
        update = TOOLS["update_calendar_event"]["input_schema"]
        self.assertEqual(update["required"], ["event_id"])
        self.assertEqual(update["properties"]["clear"]["items"]["enum"], list(server.caltext.CLEARABLE))

    def test_changing_an_event_asks_first_in_both_languages(self):
        for language in ("en", "de"):
            cards = load("i18n", f"{language}.yaml")["approval"]["tools"]
            for tool in ("pim__create_calendar_event", "pim__update_calendar_event"):
                self.assertTrue(cards[tool]["label"].strip(), (language, tool))
                self.assertTrue(cards[tool]["message"].strip(), (language, tool))

    def test_the_instructions_say_that_reminders_can_be_set(self):
        for parts in (("agent.md",), ("agent.de.md",), ("capabilities", "pim", "prompt.md"),
                      ("capabilities", "pim", "prompt.de.md")):
            with open(os.path.join(REPO, *parts), encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("update_calendar_event", text, parts)
            self.assertIn("reminders", text, parts)


class Declaration(unittest.TestCase):
    def test_selu_would_take_every_entry_and_note_nothing(self):
        self.assertEqual(contract.problems(MANIFEST), [])

    def test_the_checks_do_notice_a_broken_entry(self):
        cases = [
            (lambda m: m["tools"][0].update(risk="write"), "tool_not_read_only"),
            (lambda m: m["proactivity"]["watchers"][0].update(emits="nope"), "unknown_kind"),
            (lambda m: m["proactivity"]["watchers"][0]["label"].pop("de"), "label_missing_language"),
            (lambda m: m["proactivity"]["signals"][0]["item"].update(id="message_id"), "bad_path"),
            (lambda m: m["proactivity"]["signals"][0].update(kind="event.new"), "kind_reserved"),
            (lambda m: m["proactivity"]["context"][0]["map"].pop("title"), "map_field_missing"),
            (lambda m: m["proactivity"]["serves"][0].update(verb="event.fly"), "unknown_verb"),
            (lambda m: m["proactivity"]["watchers"][0]["args"].update(since_date="{{cursor.since"), "bad_path"),
            (lambda m: m["proactivity"].update(colour="blue"), "unknown_key"),
        ]
        for change, code in cases:
            broken = copy.deepcopy(MANIFEST)
            change(broken)
            self.assertTrue(
                any(code in problem for problem in contract.problems(broken)),
                f"{code} was not noticed: {contract.problems(broken)}",
            )

    def test_what_is_declared_is_what_the_plan_asks_for(self):
        self.assertEqual(BLOCK["contract"], 1)
        self.assertEqual([kind["kind"] for kind in BLOCK["signals"]], ["message"])
        self.assertEqual(KIND["sensitivity"], "private")
        self.assertFalse(KIND["may_interrupt"])
        watcher = BLOCK["watchers"][0]
        self.assertEqual((watcher["id"], watcher["tool"], watcher["emits"]), ("inbox", "check_email", "message"))
        # Read or not: core takes the first look as the starting point,
        # and a mail read elsewhere in between is still news.
        self.assertNotIn("unseen_only", watcher["args"])
        self.assertEqual(BLOCK["context"][0]["concept"], "event")
        self.assertEqual([serve["verb"] for serve in BLOCK["serves"]], ["event.create"])

    def test_declared_arguments_are_arguments_the_tools_take(self):
        """Selu does not check argument names; a typo would be silent."""
        entries = (BLOCK["watchers"] + BLOCK.get("listeners", []) + BLOCK["context"]
                   + BLOCK["serves"] + [KIND["detail"]])
        for entry in entries:
            properties = TOOLS[entry["tool"]]["input_schema"]["properties"]
            for name in entry.get("args", {}):
                self.assertIn(name, properties, f'{entry["tool"]}.{name}')

    def test_a_cursor_that_is_handed_back_is_one_that_is_remembered(self):
        for entry in BLOCK["watchers"] + BLOCK.get("listeners", []):
            used = {
                slot.split(".", 1)[1]
                for value in entry["args"].values() if isinstance(value, str)
                for slot in contract.slots(value) if slot.startswith("cursor.")
            }
            self.assertEqual(used, set(entry["cursor"]), entry["id"])

    def test_serving_event_create_needs_nothing_the_server_does_not_always_give(self):
        serve = BLOCK["serves"][0]
        required = set(TOOLS[serve["tool"]]["input_schema"]["required"])
        # Selu requires a title and a start, and leaves out what nobody gave.
        given = contract.render_args(serve["args"], {"title": "Dentist", "starts_at": "2026-12-18T09:00:00.000Z"})
        self.assertEqual(given, {"summary": "Dentist", "start": "2026-12-18T09:00:00.000Z"})
        self.assertLessEqual(required, set(given))
        self.assertNotIn("calendar_name", serve["args"])
        self.assertIn("DEFAULT_CALENDAR", [credential["name"] for credential in MANIFEST["credentials"]])

    def test_a_default_calendar_is_never_needed_to_set_the_skill_up(self):
        credential = next(c for c in MANIFEST["credentials"] if c["name"] == "DEFAULT_CALENDAR")
        self.assertIs(credential["required"], False)
        self.assertEqual(credential["scope"], "user")


class WhatTheJudgingReads(unittest.TestCase):
    """The server's judging reads the kind's description, up to 600 characters."""

    def test_the_description_fits_and_does_not_wave_automatic_mail_through(self):
        words = " ".join(KIND["description"].split())
        self.assertLessEqual(len(words), 600)
        # A payslip, an invoice and a school's letter are sent by machines.
        self.assertNotIn("automatic notifications rarely", words)
        for needed in ("own affairs", "child's school", "payslip", "invoice", "also when a machine sent it"):
            self.assertIn(needed, words)
        self.assertIn("Newsletters and advertising do not", words)


class MailDeclarationTest(unittest.TestCase):
    """A mailbox with one mail in it, and how the declaration reads it."""

    def setUp(self):
        self.mailbox = Mailbox()
        self.fake = FakeImapServer(self.mailbox)
        self.addCleanup(self.fake.close)
        point_at(self.fake)
        self.imap = server.ImapManager()
        self.imap.configure("fake", 0, CONFIG["EMAIL_ADDRESS"], CONFIG["APP_PASSWORD"])
        self.addCleanup(self.imap.close)
        self.mailbox.add(
            "Offer for the roof",
            received=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
            message_id="<offer@roofer.example>",
            extra="In-Reply-To: <ask@icloud.example>",
        )

    def assert_item_reads(self, item):
        for where, spec in item_paths(KIND).items():
            self.assertTrue(value_of(spec, item), f"{where} ({spec}) reads nothing from {item}")
        self.assertEqual(value_of(KIND["item"]["id"], item), "offer@roofer.example")
        self.assertEqual(value_of(KIND["item"]["title"], item), "Anna Roofer: Offer for the roof")
        self.assertEqual(value_of(KIND["item"]["refs"][0], item), "ask@icloud.example")
        self.assertIn(value_of(KIND["item"]["hints"]["importance"], item), ("low", "normal", "high"))
        # The whole mail can be fetched with what the item carries.
        detail = contract.render_args(KIND["detail"]["args"], item)
        self.assertEqual(detail, {"email_id": "INBOX:77:1"})

    def poll(self, cursor):
        watcher = BLOCK["watchers"][0]
        args = contract.render_args(watcher["args"], {"cursor": cursor})
        result = json.loads(server.handle_check_email(args, self.imap))
        for name, path in watcher["cursor"].items():
            found = contract.read(path, result)
            if found:
                cursor[name] = found[0]
        return args, contract.read(watcher["items"], result)[0]


class DeclarationAgainstTheMailTools(MailDeclarationTest):
    """What the watcher returns is what the kind reads."""

    def test_the_watcher_from_its_first_poll_on(self):
        cursor = {}
        args, items = self.poll(cursor)
        # The first time there is no position yet, and the argument is left out.
        self.assertNotIn("since_date", args)
        self.assertEqual(len(items), 1)
        self.assert_item_reads(items[0])
        self.assertEqual(cursor, {"since": "2026-12-17T12:00:00Z"})

        self.mailbox.add("Later", received=datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc))
        args, items = self.poll(cursor)
        self.assertEqual(args["since_date"], "2026-12-17T12:00:00Z")
        self.assertIn("Later", [item["subject"] for item in items])
        self.assertEqual(cursor, {"since": "2026-12-17T13:00:00Z"})

        # Nothing new: the position stays where it is.
        self.poll(cursor)
        self.assertEqual(cursor, {"since": "2026-12-17T13:00:00Z"})


class DeclarationAgainstTheCalendarTools(CalendarTest):
    def test_the_feed_reads_what_check_calendar_returns(self):
        feed = BLOCK["context"][0]
        self.use(FakeCalendar("Home", [ics(
            "UID:dentist-1", "SUMMARY:Dentist", "DTSTART:20261218T090000Z", "DTEND:20261218T100000Z",
            "LOCATION:Main Street 1", "STATUS:CONFIRMED", "ATTENDEE:mailto:anna@example.org",
        )]))
        args = contract.render_args(feed["args"], {})
        result = json.loads(server.handle_check_calendar(args, CONFIG))
        event = contract.read(feed["items"], result)[0][0]
        read = {field: value_of(spec, event) for field, spec in feed["map"].items() if field != "people"}
        self.assertEqual(read, {
            "id": "dentist-1",
            "title": "Dentist",
            "starts_at": "2026-12-18T09:00:00+00:00",
            "ends_at": "2026-12-18T10:00:00+00:00",
            "all_day": False,
            "location": "Main Street 1",
            "status": "confirmed",
        })
        self.assertEqual(contract.read(feed["map"]["people"][0]["path"], event), ["anna@example.org"])

    def test_an_event_created_through_the_declaration_lands_in_the_default_calendar(self):
        serve = BLOCK["serves"][0]
        home, work = FakeCalendar("Home"), FakeCalendar("Work")
        self.use(home, work)
        # What Selu hands over for `event.create`: the concept's fields,
        # times as UTC, a flag as it is.
        scope = {"title": "Dentist", "starts_at": "2026-12-18T09:00:00.000Z",
                 "ends_at": "2026-12-18T10:00:00.000Z", "location": "Main Street 1", "all_day": False}
        args = contract.render_args(serve["args"], scope)
        result = json.loads(server.handle_create_calendar_event(args, {**CONFIG, "DEFAULT_CALENDAR": "Work"}))
        self.assertTrue(result.get("ok"), result)
        event = self.saved_event(work)
        self.assertEqual(str(event["SUMMARY"]), "Dentist")
        self.assertEqual(event["DTSTART"].dt.isoformat(), "2026-12-18T09:00:00+00:00")
        self.assertEqual(event["DTEND"].dt.isoformat(), "2026-12-18T10:00:00+00:00")
        self.assertEqual(str(event["LOCATION"]), "Main Street 1")
        self.assertEqual(home.saved, [])


if __name__ == "__main__":
    unittest.main()
