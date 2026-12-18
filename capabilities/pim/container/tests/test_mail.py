import email
import json
import unittest
from datetime import datetime, timedelta, timezone

from tests import CONFIG, point_at, server
from tests.fake_imap import FakeImapServer, Mailbox

NOON = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)


class MailTest(unittest.TestCase):
    def setUp(self):
        self.mailbox = Mailbox()
        self.fake = FakeImapServer(self.mailbox)
        self.addCleanup(self.fake.close)
        point_at(self.fake)
        self.imap = server.ImapManager()
        self.imap.configure("fake", 0, CONFIG["EMAIL_ADDRESS"], CONFIG["APP_PASSWORD"])
        self.addCleanup(self.imap.close)

    def check(self, **args):
        return json.loads(server.handle_check_email(args, self.imap))


class CheckEmailItems(MailTest):
    def test_an_item_carries_what_the_contract_reads(self):
        self.mailbox.add(
            "Offer for the roof",
            received=NOON,
            sender='"Roofer, Anna" <Anna@Roofer.Example>',
            message_id="<offer-1@roofer.example>",
            extra="References: <ask-1@icloud.example> <mid@roofer.example>",
        )
        result = self.check()
        self.assertEqual(result["total"], 1)
        item = result["emails"][0]
        self.assertEqual(item["id"], "INBOX:77:1")
        self.assertEqual(item["message_id"], "offer-1@roofer.example")
        self.assertEqual(item["thread_id"], "ask-1@icloud.example")
        self.assertEqual(item["from_name"], "Roofer, Anna")
        self.assertEqual(item["from_address"], "anna@roofer.example")
        self.assertEqual(item["importance"], "normal")
        self.assertEqual(item["received_at"], "2026-12-17T12:00:00Z")
        self.assertFalse(item["is_read"])
        self.assertEqual(result["newest_date"], "2026-12-17T12:00:00Z")
        # What the list returned before is still there, under the same names.
        self.assertEqual(item["subject"], "Offer for the roof")
        self.assertEqual(item["from"], '"Roofer, Anna" <Anna@Roofer.Example>')
        self.assertEqual(item["date"], "2026-12-17T10:00:00+01:00")
        for field in ("to", "snippet"):
            self.assertIn(field, item)

    def test_a_mail_that_starts_a_conversation_is_its_own_thread(self):
        self.mailbox.add("Hello", message_id="<first@x.example>")
        self.mailbox.add(
            "Re: Hello", message_id="<second@x.example>", extra="In-Reply-To: <first@x.example>"
        )
        newest, oldest = self.check()["emails"]
        self.assertEqual(oldest["thread_id"], "first@x.example")
        self.assertEqual(newest["thread_id"], "first@x.example")
        self.assertEqual(newest["message_id"], "second@x.example")

    def test_a_mail_without_an_id_or_a_name_still_gets_stable_ones(self):
        self.mailbox.add("No id", sender="plain@x.example", message_id=None)
        first = self.check()["emails"][0]
        second = self.check()["emails"][0]
        self.assertTrue(first["message_id"].startswith("no-id-"))
        self.assertEqual(first["message_id"], second["message_id"])
        self.assertEqual(first["thread_id"], first["message_id"])
        self.assertEqual(first["from_name"], "plain@x.example")

    def test_bulk_mail_is_marked_low_and_urgent_mail_high(self):
        cases = [
            ("List-Unsubscribe: <mailto:off@news.example>", "low"),
            ("List-Id: <news.example>", "low"),
            ("Precedence: bulk", "low"),
            ("Auto-Submitted: auto-replied", "low"),
            ("Importance: High", "high"),
            ("X-Priority: 1 (Highest)", "high"),
            # A newsletter that calls itself urgent is still a newsletter.
            ("X-Priority: 1\r\nList-Id: <news.example>", "low"),
            ("X-Mailer: something", "normal"),
            ("Auto-Submitted: no", "normal"),
        ]
        for extra, expected in cases:
            message = email.message_from_bytes(f"From: a@x.example\r\n{extra}\r\n\r\n".encode())
            self.assertEqual(server.mail_importance(message), expected, extra)

    def test_flags_are_read_wherever_the_server_puts_them(self):
        self.fake.flags_after_literal = True
        self.mailbox.add("Read already", seen=True)
        self.mailbox.add("Unread")
        unread, read = self.check()["emails"]
        self.assertTrue(read["is_read"])
        self.assertFalse(unread["is_read"])
        self.assertEqual(read["id"], "INBOX:77:1")

    def test_an_encoded_sender_name_is_decoded(self):
        self.mailbox.add("Hi", sender="=?utf-8?q?J=C3=BCrgen_M=C3=BCller?= <jm@x.example>")
        item = self.check()["emails"][0]
        self.assertEqual(item["from_name"], "Jürgen Müller")
        self.assertEqual(item["from_address"], "jm@x.example")


class CheckEmailSince(MailTest):
    def test_only_unread_mail_is_returned_when_asked(self):
        self.mailbox.add("Read", seen=True)
        self.mailbox.add("Unread")
        result = self.check(unseen_only=True)
        self.assertEqual([item["subject"] for item in result["emails"]], ["Unread"])

    def test_nothing_there_leaves_the_position_alone(self):
        result = self.check(unseen_only=True)
        self.assertEqual(result, {"emails": [], "total": 0, "newest_date": None})

    def test_since_compares_the_time_of_arrival_not_the_day(self):
        self.mailbox.add("Morning", received=NOON - timedelta(hours=3))
        self.mailbox.add("Noon", received=NOON)
        self.mailbox.add("Afternoon", received=NOON + timedelta(hours=3))
        result = self.check(since_date="2026-12-17T12:00:00Z")
        self.assertEqual([item["subject"] for item in result["emails"]], ["Afternoon", "Noon"])
        # Without an offset the time is UTC, and an offset is honoured.
        for since in ("2026-12-17T12:00:01", "2026-12-17T13:00:01+01:00"):
            result = self.check(since_date=since)
            self.assertEqual([item["subject"] for item in result["emails"]], ["Afternoon"])

    def test_a_mail_the_server_files_under_the_day_before_is_not_lost(self):
        # Arrived at 00:30 UTC on the 18th; the server's clock is eight
        # hours behind and says the 17th.
        behind = timezone(timedelta(hours=-8))
        arrived = datetime(2026, 12, 18, 0, 30, tzinfo=timezone.utc).astimezone(behind)
        self.mailbox.add("Late", received=arrived)
        result = self.check(since_date="2026-12-18T00:10:00Z")
        self.assertEqual([item["subject"] for item in result["emails"]], ["Late"])
        self.assertEqual(result["newest_date"], "2026-12-18T00:30:00Z")

    def test_polling_with_the_newest_date_misses_nothing_and_ends(self):
        """What the watcher does: call, remember newest_date, call again."""
        for minute in range(7):
            self.mailbox.add(f"Mail {minute}", received=NOON + timedelta(minutes=minute))
        seen: list[str] = []
        since = "2026-12-17T11:00:00Z"
        for _ in range(10):
            result = self.check(limit=3, since_date=since, oldest_first=True)
            self.assertLessEqual(result["total"], 3)
            seen.extend(item["message_id"] for item in result["emails"])
            if result["newest_date"] == since:
                break
            since = result["newest_date"]
        else:
            self.fail("the position never came to rest")
        self.assertEqual(len(set(seen)), 7, "every mail was returned at least once")
        # A mail that arrives later is the next thing returned.
        self.mailbox.add("Mail 7", received=NOON + timedelta(minutes=30))
        result = self.check(limit=3, since_date=since, oldest_first=True)
        self.assertIn("Mail 7", [item["subject"] for item in result["emails"]])

    def test_a_mail_read_elsewhere_before_the_next_look_is_still_returned(self):
        """The watcher does not ask for unread mail only: a mail read on
        the phone in between is still something Selu hears about."""
        self.mailbox.add("Read on the phone", received=NOON + timedelta(minutes=5), seen=True)
        self.mailbox.add("Unread", received=NOON + timedelta(minutes=6))
        result = self.check(limit=50, since_date="2026-12-17T12:00:00Z", oldest_first=True)
        self.assertEqual(
            sorted(item["subject"] for item in result["emails"]),
            ["Read on the phone", "Unread"],
        )

    def test_without_oldest_first_the_newest_are_kept(self):
        for minute in range(5):
            self.mailbox.add(f"Mail {minute}", received=NOON + timedelta(minutes=minute))
        result = self.check(limit=2, since_date="2026-12-17T11:00:00Z")
        self.assertEqual([item["subject"] for item in result["emails"]], ["Mail 4", "Mail 3"])
        # And without a date there is nothing to go through step by step.
        result = self.check(limit=2, oldest_first=True)
        self.assertEqual([item["subject"] for item in result["emails"]], ["Mail 4", "Mail 3"])

    def test_the_mailbox_is_only_ever_opened_for_reading(self):
        self.mailbox.add("One")
        self.check()
        self.assertIn("EXAMINE", self.fake.commands)
        self.assertNotIn("SELECT", self.fake.commands)


if __name__ == "__main__":
    unittest.main()
