"""Searching mail, and the names of folders: words and names as people
write them, with umlauts, spaces and quotation marks."""

import json
import unittest

from tests import CONFIG, point_at, server
from tests.fake_imap import FakeImapServer, Mailbox


class Searching(unittest.TestCase):
    def setUp(self):
        self.mailbox = Mailbox()
        self.mailbox.add("Angebot für das Dach", sender="Anna Müller <anna@roofer.example>", body="Grüße aus Münster")
        self.mailbox.add("Offer for the roof", sender="Ben Miller <ben@roofer.example>", body='He said "hello" twice')
        self.mailbox.add("Rechnung", sender="Stadtwerke <service@werke.example>", body="Bitte überweisen")
        self.fake = FakeImapServer(self.mailbox)
        self.addCleanup(self.fake.close)
        point_at(self.fake)
        self.imap = server.ImapManager()
        self.imap.configure("fake", 0, CONFIG["EMAIL_ADDRESS"], CONFIG["APP_PASSWORD"])
        self.addCleanup(self.imap.close)

    def found(self, **args) -> list:
        result = json.loads(server.handle_search_emails(args, self.imap))
        return sorted(item["subject"] for item in result["emails"])

    def test_a_word_with_an_umlaut_is_found(self):
        self.assertEqual(self.found(query="Münster"), ["Angebot für das Dach"])
        self.assertEqual(self.found(from_addr="Müller"), ["Angebot für das Dach"])
        self.assertEqual(self.found(subject="für"), ["Angebot für das Dach"])
        self.assertEqual(self.found(query="überweisen"), ["Rechnung"])
        # Sent as the bytes it is, with its charset named.
        self.assertIn(["CHARSET", "UTF-8", "TEXT", "Münster"], self.fake.searches)

    def test_plain_words_go_into_one_search(self):
        self.assertEqual(self.found(query="twice", from_addr="ben"), ["Offer for the roof"])
        self.assertEqual(self.fake.searches, [["TEXT", "twice", "FROM", "ben"]])

    def test_several_words_are_one_phrase(self):
        self.assertEqual(self.found(subject="for the roof"), ["Offer for the roof"])
        self.assertEqual(self.found(subject="the for roof"), [])

    def test_quotation_marks_in_a_search_are_part_of_the_words(self):
        self.assertEqual(self.found(query='said "hello"'), ["Offer for the roof"])
        # Nothing a caller writes becomes a search of its own.
        self.assertEqual(self.found(query='x" OR ALL OR TEXT "'), [])
        self.assertEqual(self.found(subject='" ALL'), [])

    def test_umlaut_and_plain_words_must_all_match(self):
        self.assertEqual(self.found(query="Münster", from_addr="anna"), ["Angebot für das Dach"])
        self.assertEqual(self.found(query="Münster", from_addr="ben"), [])
        self.assertEqual(self.found(query="Grüße", subject="für", from_addr="Müller"), ["Angebot für das Dach"])

    def test_a_server_that_cannot_search_for_umlauts_is_said(self):
        self.fake.searches_utf8 = False
        with self.assertRaises(server.ToolFailure) as raised:
            self.found(query="Münster")
        self.assertEqual(raised.exception.code, "search_not_possible")
        self.assertIn("umlauts", raised.exception.public_message)
        # A plain word is still found there.
        self.assertEqual(self.found(query="twice"), ["Offer for the roof"])

    def test_a_limit_that_is_no_number_is_the_usual_limit(self):
        self.assertEqual(len(self.found(limit="many")), 3)
        self.assertEqual(len(self.found(limit=None)), 3)
        self.assertEqual(len(self.found(limit=1)), 1)
        self.assertEqual(len(self.found(limit=-5)), 1)

    def test_dates_narrow_the_search(self):
        self.assertEqual(self.found(since_date="2026-12-18T00:00:00Z"), [])
        self.assertEqual(len(self.found(before_date="2026-12-18T00:00:00Z")), 3)
        self.assertEqual(self.found(before_date="2026-12-17T00:00:00Z"), [])


class FolderNames(unittest.TestCase):
    def test_names_are_read_and_written_in_imap_s_own_form(self):
        for readable, written in (
            ("Entwürfe", "Entw&APw-rfe"),
            ("Gelöscht", "Gel&APY-scht"),
            ("Gesendete Objekte", "Gesendete Objekte"),
            ("Büro & Schule", "B&APw-ro &- Schule"),
            ("日本語", "&ZeVnLIqe-"),
            ("INBOX", "INBOX"),
        ):
            with self.subTest(readable=readable):
                self.assertEqual(server.imap_name_encode(readable), written)
                self.assertEqual(server.imap_name_decode(written), readable)

    def test_a_name_that_is_not_in_that_form_is_left_as_it_is(self):
        for raw in ("R&D", "A&-B&", "&!!!-", "Tom & Jerry"):
            with self.subTest(raw=raw):
                self.assertIsInstance(server.imap_name_decode(raw), str)
        self.assertEqual(server.imap_name_decode("R&D"), "R&D")

    def listed(self, *lines) -> list:
        class Connection:
            def list(self):
                return "OK", list(lines)
        return server.list_mailboxes(Connection())

    def test_what_a_server_lists_is_read_with_its_marks(self):
        found = self.listed(
            b'(\\HasNoChildren) "/" INBOX',
            b'(\\HasNoChildren \\Sent) "/" "Gesendete Objekte"',
            b'(\\Noselect \\HasChildren) "." "[Provider]"',
            b'(\\HasNoChildren) NIL "Entw&APw-rfe"',
            b'(\\HasNoChildren) "/" "With \\"quotes\\""',
            # A name sent as bytes of its own (a literal).
            (b'(\\HasNoChildren) "/" {12}', b"Odd \\ folder"),
            b"not a line of a listing",
            None,
        )
        self.assertEqual(
            [(entry["name"], entry["delimiter"]) for entry in found],
            [("INBOX", "/"), ("Gesendete Objekte", "/"), ("[Provider]", "."), ("Entwürfe", ""),
             ('With "quotes"', "/"), ("Odd \\ folder", "/")],
        )
        self.assertEqual(found[1]["flags"], ["\\hasnochildren", "\\sent"])
        self.assertEqual(found[3]["raw"], "Entw&APw-rfe")


if __name__ == "__main__":
    unittest.main()
