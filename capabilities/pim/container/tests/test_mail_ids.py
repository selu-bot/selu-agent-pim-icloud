"""The id of a mail says which folder it is in.

Every folder counts its own UIDs: the mail with UID 1 in the archive is not
the mail with UID 1 in the inbox.  An id that was only the UID opened the
inbox mail of that number, whichever folder it had been listed from.  The
id is now `<folder>:<UIDVALIDITY>:<UID>`, built and read in one place.
"""

import json
import logging
import re
import unittest

import capability_pb2

from tests import CONFIG, point_at, server
from tests.fake_imap import FakeImapServer, Mailbox
from tests.test_watch_inbox import Listening

# Folder names as an account has them: with a space, with what IMAP makes of
# "Entwürfe", with a slash, and with every character the id itself uses.
FOLDERS = ["Archive", "Sent Messages", "Entw&APw-rfe", "Work/2026", "a_b:c 1:2"]


class Account(unittest.TestCase):
    """An inbox with three mails, and further folders with two mails each:
    every UID that is in a folder is in the inbox too, as another mail."""

    def setUp(self):
        self.inbox = Mailbox()
        for number in (1, 2, 3):
            self.inbox.add(f"Inbox mail {number}", message_id=f"<inbox-{number}@roofer.example>")
        self.fake = FakeImapServer(self.inbox)
        self.folders = {"INBOX": self.inbox}
        for index, name in enumerate(FOLDERS):
            mailbox = self.fake.add_folder(name, Mailbox(uid_validity=501 + index))
            for number in (1, 2):
                mailbox.add(f"{name} mail {number}", message_id=f"<folder-{index}-{number}@roofer.example>")
            self.folders[name] = mailbox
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

    def listed(self, folder):
        """The items of a folder, from every tool that lists mail."""
        validity = self.folders[folder].uid_validity
        return {
            "check_email": self.result("check_email", folder=folder)["emails"],
            "search_emails": self.result("search_emails", folder=folder)["emails"],
            "watch_inbox": self.result("watch_inbox", folder=folder, cursor=f"{validity}:0")["items"],
        }


class RoundTrip(Account):
    def test_the_id_of_a_list_item_opens_that_very_mail_in_every_folder(self):
        # The fault: listed from the archive, the id "1" opened the mail
        # with UID 1 in the inbox.
        for folder in self.folders:
            for tool, items in self.listed(folder).items():
                self.assertEqual(len(items), len(self.folders[folder].messages), (tool, folder))
                for item in items:
                    with self.subTest(folder=folder, tool=tool, id=item["id"]):
                        mail = self.result("get_email", email_id=item["id"])
                        self.assertEqual(mail["subject"], item["subject"])
                        self.assertTrue(mail["subject"].startswith(folder if folder != "INBOX" else "Inbox"))
                        self.assertEqual(server.message_ids(mail["message_id"]), [item["message_id"]])
                        self.assertEqual(mail["id"], item["id"])

    def test_a_mail_has_one_id_whichever_tool_lists_it(self):
        for folder in self.folders:
            listed = self.listed(folder)
            ids = {tool: sorted(item["id"] for item in items) for tool, items in listed.items()}
            self.assertEqual(ids["check_email"], ids["search_emails"], folder)
            self.assertEqual(ids["check_email"], ids["watch_inbox"], folder)

    def test_no_two_mails_share_an_id_and_none_is_a_bare_number(self):
        ids = [item["id"] for folder in self.folders for item in self.listed(folder)["check_email"]]
        self.assertEqual(len(ids), 3 + 2 * len(FOLDERS))
        self.assertEqual(len(set(ids)), len(ids))
        for item_id in ids:
            # Letters, digits, "-", "_" and ":" only: nothing a JSON string
            # escapes, nothing that is rewritten when copied.
            self.assertRegex(item_id, r"^[A-Za-z0-9_-]+:[0-9]+:[0-9]+$")
            self.assertFalse(item_id.isdigit())

    def test_the_ids_are_what_they_are_documented_to_be(self):
        self.assertEqual(
            sorted(item["id"] for item in self.listed("INBOX")["check_email"]),
            ["INBOX:77:1", "INBOX:77:2", "INBOX:77:3"],
        )
        self.assertEqual(
            sorted(item["id"] for item in self.listed("Sent Messages")["check_email"]),
            ["Sent_20Messages:502:1", "Sent_20Messages:502:2"],
        )
        self.assertEqual(
            sorted(item["id"] for item in self.listed("Entw&APw-rfe")["check_email"]),
            ["Entw_26APw-rfe:503:1", "Entw_26APw-rfe:503:2"],
        )


class Format(unittest.TestCase):
    NAMES = [
        "INBOX", "Archive", "Sent Messages", "Entw&APw-rfe", "Entwürfe", "Work/2026", "a_b:c 1:2",
        "_", ":", "::", "_20", "5", "77:5", " leading and trailing ", "日本語", "x\\y\"z", "tab\there",
    ]

    def test_every_folder_name_survives_exactly(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                item_id = server.mail_id(name, "77", "5")
                self.assertRegex(item_id, r"^[A-Za-z0-9_-]+:77:5$")
                self.assertEqual(json.dumps(item_id), f'"{item_id}"')
                self.assertEqual(server.parse_mail_id(item_id), (name, "77", "5"))

    def test_two_folders_never_make_the_same_id(self):
        ids = {server.mail_id(name, "77", "5") for name in self.NAMES}
        self.assertEqual(len(ids), len(self.NAMES))

    def test_what_is_not_an_id_is_not_read_as_one(self):
        for text in (
            "5", "005", "77:5", "INBOX:77", "INBOX:77:", ":77:5", "INBOX::5", "INBOX:77:0", "INBOX:77:05",
            "INBOX:077:5", "INBOX:77:5:1", "INBOX:77:-5", "INBOX:x:5", "INBOX 77 5", "INBOX/77/5",
            "Sent Messages:502:1", "Sent%20Messages:502:1", "Sent_2Messages:502:1", "Sent_2fMessages:502:1",
            "Sent_:502:1", "A_41rchive:501:1", "Entw_C3rfe:503:1", "<offer-1@roofer.example>", "INBOX:77:5\n",
            "INBOX:77:٥", None, 5, ["INBOX:77:5"],
        ):
            with self.subTest(text=text):
                with self.assertRaises(server.ToolFailure) as raised:
                    server.parse_mail_id(text)
                self.assertEqual(raised.exception.code, "invalid_arguments")

    def test_an_id_is_written_in_one_way_only(self):
        for name in self.NAMES:
            item_id = server.mail_id(name, "77", "5")
            self.assertEqual(server.mail_id(*server.parse_mail_id(item_id)), item_id)


class NotAnotherMail(Account):
    NOT_AN_ID = (
        "invalid_arguments: email_id is not the id of an email. "
        "Pass the id of a check_email or search_emails item exactly as it was returned."
    )

    def test_a_bare_number_is_not_an_id_even_where_the_inbox_has_that_uid(self):
        for text in ("1", "2", 1, "001"):
            with self.subTest(text=text):
                self.assertEqual(self.error("get_email", email_id=text), self.NOT_AN_ID)

    def test_an_id_that_cannot_be_read_is_said(self):
        for text in ("Archive:1", "501:1", "Archive 501 1", "<folder-0-1@roofer.example>", "Sent Messages:502:1"):
            with self.subTest(text=text):
                self.assertEqual(self.error("get_email", email_id=text), self.NOT_AN_ID)
        self.assertEqual(self.error("get_email"), "invalid_arguments: An email id is required.")
        self.assertEqual(self.error("get_email", email_id=" "), "invalid_arguments: An email id is required.")
        # Nothing was asked of the mailbox for any of these.
        self.assertEqual(self.fake.logins, 0)

    def test_a_folder_in_the_id_that_does_not_exist_is_answered_with_the_folders_there_are(self):
        # The folders are named as a person reads them: "Entwürfe", not
        # the form IMAP writes it in.
        available = "INBOX, Archive, Sent Messages, Entwürfe, Work/2026, a_b:c 1:2"
        self.assertEqual(
            self.error("get_email", email_id="Nope:501:1"),
            f"unknown_folder: The mailbox folder 'Nope' does not exist. Available folders: {available}.",
        )
        self.assertEqual(
            self.error("check_email", folder="Entwurf"),
            f"unknown_folder: The mailbox folder 'Entwurf' does not exist. Available folders: {available}.",
        )

    def test_a_folder_with_an_umlaut_is_opened_by_the_name_a_person_reads(self):
        # German mailboxes have "Entwürfe" and "Gelöscht"; IMAP writes them
        # in a form of its own, which nobody types.
        listed = self.result("check_email", folder="Entwürfe")["emails"]
        self.assertEqual(len(listed), 2)
        for item in listed:
            mail = self.result("get_email", email_id=item["id"])
            self.assertTrue(mail["subject"].startswith("Entw"))
            self.assertEqual(mail["id"], item["id"])
        found = self.result("search_emails", folder="Entwürfe", subject="mail 2")["emails"]
        self.assertEqual(len(found), 1)

    def test_a_uid_that_is_only_in_another_folder_is_not_found(self):
        # The inbox has a mail with UID 3; the archive does not.
        self.assertEqual(
            self.error("get_email", email_id="Archive:501:3"),
            "email_not_found: No email with this id is in the folder 'Archive'. "
            "Use the id of a check_email or search_emails item.",
        )
        self.assertEqual(
            self.error("get_email", email_id="INBOX:77:9"),
            "email_not_found: No email with this id is in the folder 'INBOX'. "
            "Use the id of a check_email or search_emails item.",
        )

    def test_an_id_from_before_the_folder_was_rebuilt_opens_nothing(self):
        kept = self.listed("Archive")["check_email"][0]["id"]
        self.assertEqual(self.result("get_email", email_id=kept)["subject"][:12], "Archive mail")
        # The folder is deleted and made again: its UIDs start over and
        # mean other mails now.
        rebuilt = Mailbox(uid_validity=902)
        rebuilt.add("Someone else's mail")
        rebuilt.add("And another")
        self.fake.mailboxes["Archive"] = rebuilt
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)
        with self.assertLogs("pim", level="WARNING") as log:
            response = self.invoke("get_email", email_id=kept)
        self.assertFalse(response.result_json)
        self.assertEqual(
            response.error,
            "email_not_found: The folder 'Archive' was rebuilt since this id was handed out, "
            "so the id no longer points at an email. List the folder again with check_email or search_emails.",
        )
        self.assertIn("902", "\n".join(log.output))
        logging.disable(logging.CRITICAL)
        # Listed again, the mails that are there now are opened.
        for item in self.listed("Archive")["check_email"]:
            self.assertEqual(self.result("get_email", email_id=item["id"])["subject"], item["subject"])


class WatchingAnotherFolder(Account):
    def test_what_arrives_in_a_watched_folder_can_be_opened(self):
        folder = "Sent Messages"
        listening = Listening({"folder": folder})
        self.addCleanup(listening.close)
        self.assertEqual(listening.next(), {"items": [], "cursor": "502:2"})
        self.assertTrue(self.fake.idling.wait(5))
        self.folders[folder].add("Just sent", message_id="<just-sent@icloud.example>")
        chunk = listening.next()
        # The position is the listener's own and has not changed its form.
        self.assertEqual(chunk["cursor"], "502:3")
        item = chunk["items"][0]
        self.assertEqual(item["id"], "Sent_20Messages:502:3")
        mail = self.result("get_email", email_id=item["id"])
        self.assertEqual(mail["subject"], "Just sent")
        # The inbox has a mail with UID 3 too: it is not that one.
        self.assertEqual(self.result("get_email", email_id="INBOX:77:3")["subject"], "Inbox mail 3")

    def test_going_on_from_a_stored_position_reports_nothing_twice_and_misses_nothing(self):
        folder = "Archive"
        first = self.result("watch_inbox", folder=folder, cursor="501:0")
        self.assertEqual([item["subject"] for item in first["items"]], ["Archive mail 1", "Archive mail 2"])
        self.assertEqual(first["cursor"], "501:2")
        self.assertEqual(self.result("watch_inbox", folder=folder, cursor=first["cursor"])["items"], [])
        self.folders[folder].add("Archive mail 3")
        again = self.result("watch_inbox", folder=folder, cursor=first["cursor"])
        self.assertEqual([item["id"] for item in again["items"]], ["Archive:501:3"])

    def test_the_polling_watcher_and_the_listener_know_a_mail_by_the_same_keys(self):
        polled = self.result("check_email", since_date="2026-12-01T00:00:00Z", oldest_first=True, limit=50)
        heard = self.result("watch_inbox", cursor="77:0")
        by_key = lambda items: sorted((item["message_id"], item["id"]) for item in items)  # noqa: E731
        self.assertEqual(by_key(polled["emails"]), by_key(heard["items"]))
        # What Selu tells mails apart by is the mail's own id, as before.
        self.assertEqual(
            sorted(item["message_id"] for item in polled["emails"]),
            ["inbox-1@roofer.example", "inbox-2@roofer.example", "inbox-3@roofer.example"],
        )

    def test_items_stay_in_the_order_they_arrived_past_uid_9(self):
        folder = "Archive"
        for number in range(3, 12):
            self.folders[folder].add(f"Archive mail {number}")
        items = self.result("watch_inbox", folder=folder, cursor="501:7")["items"]
        self.assertEqual(
            [item["id"] for item in items],
            ["Archive:501:8", "Archive:501:9", "Archive:501:10", "Archive:501:11"],
        )


if __name__ == "__main__":
    unittest.main()
