"""get_email returns the mail that was asked for, or an error: never
another one.

A mail has two numbers.  Its UID stays with it for good; its sequence
number is its place in the folder and changes whenever a mail before it is
deleted.  The ids the tools hand out end in the UID (see test_mail_ids for
the rest of an id).  In a mailbox where mails were deleted the two differ,
and a UID used as a sequence number points at a different mail.
"""

import json
import logging
import unittest

import capability_pb2

from tests import CONFIG, point_at, server
from tests.fake_imap import FakeImapServer, Mailbox

GENERIC = "The requested operation could not be completed."


def inbox(uid) -> str:
    """The id of the inbox mail with this UID."""
    return f"INBOX:77:{uid}"
NOT_FOUND = (
    "email_not_found: No email with this id is in the folder 'INBOX'. "
    "Use the id of a check_email or search_emails item."
)


class AfterDeletions(unittest.TestCase):
    """Five mails came in, the first two were deleted: the mail with UID 3
    is now the first in the folder, UID 5 the third."""

    def setUp(self):
        self.mailbox = Mailbox()
        for number in range(1, 6):
            self.mailbox.add(f"Mail {number}", message_id=f"<mail-{number}@roofer.example>")
        self.mailbox.remove(1)
        self.mailbox.remove(2)
        self.fake = FakeImapServer(self.mailbox)
        self.addCleanup(self.fake.close)
        point_at(self.fake)

    def invoke(self, tool, **args):
        return server.PimCapabilityServicer().Invoke(
            capability_pb2.InvokeRequest(
                tool_name=tool,
                capability_id="pim",
                args_json=json.dumps(args).encode(),
                config_json=json.dumps(CONFIG).encode(),
            ),
            None,
        )

    def result(self, tool, **args):
        response = self.invoke(tool, **args)
        self.assertEqual(response.error, "")
        return json.loads(response.result_json)

    def error(self, tool, **args):
        response = self.invoke(tool, **args)
        self.assertFalse(response.result_json)
        return response.error

    def logged(self):
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)
        return self.assertLogs("pim", level="WARNING")

    def only_by_uid(self):
        """No mail was asked for by its place in the folder."""
        self.assertNotIn("FETCH", self.fake.commands)
        self.assertNotIn("SEARCH", self.fake.commands)


class GetEmail(AfterDeletions):
    def test_a_mail_is_read_by_its_uid(self):
        for uid in ("3", "4", "5"):
            with self.subTest(uid=uid):
                mail = self.result("get_email", email_id=inbox(uid))
                self.assertEqual(mail["id"], inbox(uid))
                self.assertEqual(mail["subject"], f"Mail {uid}")
                self.assertEqual(mail["message_id"], f"<mail-{uid}@roofer.example>")
                self.assertEqual(mail["body_text"].strip(), f"Text of Mail {uid}")
        self.only_by_uid()

    def test_the_id_of_a_list_item_opens_that_very_mail(self):
        for tool in ("check_email", "search_emails"):
            for item in self.result(tool)["emails"]:
                with self.subTest(tool=tool, id=item["id"]):
                    mail = self.result("get_email", email_id=item["id"])
                    self.assertEqual(mail["subject"], item["subject"])
                    self.assertEqual(server.message_ids(mail["message_id"]), [item["message_id"]])

    def test_an_unreadable_answer_is_an_error_not_the_mail_in_that_place(self):
        # The fault: when the server's answers to the fetches by UID could
        # not be read, the UID was used as a sequence number.  UID 3 is the
        # first mail; the third mail is the one with UID 5.
        self.fake.unreadable_uid_bodies = True
        with self.logged() as log:
            response = self.invoke("get_email", email_id=inbox(3))
        self.assertNotIn("Mail 5", response.result_json.decode())
        self.assertFalse(response.result_json)
        self.assertEqual(response.error, f"get_email_failed: {GENERIC}")
        self.assertIn("id=INBOX:77:3", "\n".join(log.output))
        self.only_by_uid()

    def test_a_deleted_mail_is_not_found_even_where_another_took_its_place(self):
        # There is a first and a second mail in the folder, but none with
        # UID 1 or 2.
        for answers_unreadable in (False, True):
            self.fake.unreadable_uid_bodies = answers_unreadable
            for uid in ("1", "2", "6", "99"):
                with self.subTest(uid=uid, answers_unreadable=answers_unreadable):
                    self.assertEqual(self.error("get_email", email_id=inbox(uid)), NOT_FOUND)
        self.only_by_uid()

    def test_an_answer_about_another_mail_is_not_returned(self):
        self.fake.answer_with_uid = 5
        # Asked for itself, that mail is of course returned.
        self.assertEqual(self.result("get_email", email_id=inbox(5))["subject"], "Mail 5")
        with self.logged() as log:
            response = self.invoke("get_email", email_id=inbox(3))
        self.assertFalse(response.result_json)
        self.assertEqual(response.error, f"get_email_failed: {GENERIC}")
        self.assertIn("UID 5", "\n".join(log.output))

    def test_an_answer_that_does_not_say_which_mail_it_is_is_not_returned(self):
        self.fake.omit_uid = True
        with self.logged():
            self.assertEqual(self.error("get_email", email_id=inbox(3)), f"get_email_failed: {GENERIC}")

    def test_the_uid_may_stand_after_the_mail(self):
        self.fake.uid_after_literal = True
        self.assertEqual(self.result("get_email", email_id=inbox(4))["subject"], "Mail 4")


class Lists(AfterDeletions):
    """The ids in a list name the UID, whatever the server's answer looks like."""

    def ids(self, tool, **args):
        return {item["id"]: item["subject"] for item in self.result(tool, **args)["emails"]}

    EXPECTED = {inbox(3): "Mail 3", inbox(4): "Mail 4", inbox(5): "Mail 5"}

    def test_the_lists_carry_uids(self):
        self.assertEqual(self.ids("check_email"), self.EXPECTED)
        self.assertEqual(self.ids("check_email", since_date="2026-12-01T00:00:00Z"), self.EXPECTED)
        self.assertEqual(self.ids("search_emails"), self.EXPECTED)
        self.assertEqual(
            {item["id"]: item["subject"] for item in self.result("watch_inbox", cursor="77:2")["items"]},
            self.EXPECTED,
        )
        self.only_by_uid()

    def test_the_lists_carry_uids_when_the_uid_stands_after_the_mail(self):
        self.fake.uid_after_literal = True
        self.assertEqual(self.ids("check_email"), self.EXPECTED)
        self.assertEqual(self.ids("search_emails"), self.EXPECTED)
        self.assertEqual(
            {item["id"]: item["subject"] for item in self.result("watch_inbox", cursor="77:2")["items"]},
            self.EXPECTED,
        )

    def test_a_mail_whose_uid_the_server_does_not_say_is_left_out(self):
        # Its place in the folder is not an id: get_email would open
        # another mail with it.
        self.fake.omit_uid = True
        with self.logged():
            self.assertEqual(self.ids("check_email"), {})
            self.assertEqual(self.ids("search_emails"), {})

    def test_an_answer_about_another_mail_is_not_listed_under_the_wrong_id(self):
        self.fake.answer_with_uid = 5
        with self.logged():
            for tool in ("check_email", "search_emails"):
                with self.subTest(tool=tool):
                    for uid, subject in self.ids(tool).items():
                        self.assertEqual(subject, self.EXPECTED[uid])


if __name__ == "__main__":
    unittest.main()
