"""Mail goes through Selu's proxy, to the servers the manifest names.

Each case runs the tools as Selu calls them (over the capability's own
`Invoke`), with the capability's own connection code, against stand-ins
that sit where iCloud's servers would: reached through a stand-in proxy
under iCloud's server names, encrypted as iCloud's are.  The proxy lets
through exactly what the manifest's `network` list names, as Selu's does
(1.0.1 and 1.1.0 alike).  No server outside this machine is contacted.
"""

import email
import json
import os
import unittest

import capability_pb2
import yaml

from tests import LEFT_THE_MACHINE, server
from tests.standins import HAS_OPENSSL, NEEDS_OPENSSL, World

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
ADDRESS = "me@icloud.example"
PASSWORD = "abcd-efgh-ijkl-mnop"


def manifest_hosts() -> list[str]:
    with open(os.path.join(REPO, "capabilities", "pim", "manifest.yaml"), encoding="utf-8") as handle:
        return yaml.safe_load(handle)["network"]["hosts"]


def allowed_by_the_manifest() -> set:
    """What Selu's proxy lets this skill reach: the manifest's entries
    that name one host and one port."""
    allowed = set()
    for entry in manifest_hosts():
        host, _, port = entry.rpartition(":")
        if "*" not in host:
            allowed.add((host, int(port)))
    return allowed


def call(tool: str, config: dict, **args):
    """A tool as Selu calls it: (result, error)."""
    response = server.PimCapabilityServicer().Invoke(
        capability_pb2.InvokeRequest(
            tool_name=tool,
            capability_id="pim",
            args_json=json.dumps(args).encode(),
            config_json=json.dumps(config).encode(),
        ),
        None,
    )
    return (json.loads(response.result_json) if response.result_json else None), response.error


@unittest.skipUnless(HAS_OPENSSL, NEEDS_OPENSSL)
class ThroughTheProxy(unittest.TestCase):
    def setUp(self):
        self.left_before = len(LEFT_THE_MACHINE)

    def tearDown(self):
        self.assertEqual(LEFT_THE_MACHINE[self.left_before:], [])

    def world(self, password: str = PASSWORD, **settings) -> World:
        world = World(self, {"EMAIL_ADDRESS": ADDRESS, "APP_PASSWORD": password, **settings})
        world.imap.password = world.smtp.password = password
        # Only what the manifest names gets through, whatever has a stand-in.
        world.proxy.allowed = allowed_by_the_manifest()
        world.mailbox.add("Offer for the roof")
        return world

    def test_the_manifest_names_the_mail_servers_with_their_ports(self):
        self.assertIn(f"{server.DEFAULT_IMAP_SERVER}:{server.DEFAULT_IMAP_PORT}", manifest_hosts())
        self.assertIn(f"{server.DEFAULT_SMTP_SERVER}:{server.DEFAULT_SMTP_PORT}", manifest_hosts())
        self.assertEqual(
            (server.DEFAULT_IMAP_SERVER, server.DEFAULT_IMAP_PORT, server.DEFAULT_SMTP_SERVER,
             server.DEFAULT_SMTP_PORT),
            ("imap.mail.me.com", 993, "smtp.mail.me.com", 587),
        )

    def test_mail_is_read_through_the_proxy_encrypted_and_signed_in_once(self):
        world = self.world()
        for tool, args in (
            ("check_email", {}),
            ("search_emails", {"query": "roof"}),
            ("get_email", {"email_id": "INBOX:77:1"}),
        ):
            with self.subTest(tool=tool):
                before = len(world.proxy.asked)
                result, error = call(tool, world.config, **args)
                self.assertEqual(error, "")
                self.assertIn("Offer for the roof", json.dumps(result))
                # Asked of the proxy, by iCloud's own server name and port.
                self.assertEqual(world.proxy.asked[before:], [("imap.mail.me.com", 993)])
        # The password went over an encrypted connection only.
        self.assertEqual(world.imap.signed_in_encrypted, [True, True, True])
        self.assertEqual(world.imap.sign_ins[0], ("LOGIN", ADDRESS, PASSWORD))

    def test_the_inbox_is_watched_through_the_proxy(self):
        world = self.world()
        result, error = call("watch_inbox", world.config, folder="INBOX")
        self.assertEqual(error, "")
        self.assertIn("cursor", result)
        self.assertEqual(world.proxy.asked, [("imap.mail.me.com", 993)])
        self.assertEqual(world.imap.signed_in_encrypted, [True])

    def test_a_mail_is_sent_through_the_proxy_and_its_copy_is_kept(self):
        world = self.world()
        world.imap.listing = [
            '(\\HasNoChildren) "/" INBOX', '(\\HasNoChildren \\Sent) "/" "Sent Messages"',
        ]
        result, error = call(
            "send_email", world.config, to="anna@roofer.example", subject="Grüße", body="Bis Dienstag."
        )
        self.assertEqual(error, "")
        self.assertEqual(result["delivery_status"], "accepted")
        self.assertEqual(sorted(set(world.proxy.asked)), [("imap.mail.me.com", 993), ("smtp.mail.me.com", 587)])
        # Signed in only after the connection was encrypted (STARTTLS).
        self.assertEqual(world.smtp.sign_ins, [(ADDRESS, PASSWORD, True)])
        sender, recipients, raw = world.smtp.messages[0]
        self.assertEqual((sender, recipients), (ADDRESS, ["anna@roofer.example"]))
        self.assertEqual(result["sent_copy_status"], "saved")
        self.assertEqual(result["sent_mailbox"], "Sent Messages")
        self.assertEqual([folder for folder, _ in world.imap.appended], ["Sent Messages"])
        copy = email.message_from_bytes(world.imap.appended[0][1])
        self.assertEqual(copy["Message-ID"], email.message_from_bytes(raw)["Message-ID"])

    def test_a_password_with_an_umlaut_signs_in_for_reading_and_for_sending(self):
        world = self.world(password="Grüße-Straße-1!")
        result, error = call("check_email", world.config)
        self.assertEqual(error, "")
        self.assertEqual(world.imap.sign_ins, [("AUTHENTICATE", ADDRESS, "Grüße-Straße-1!")])
        result, error = call("send_email", world.config, to="anna@roofer.example", subject="Hallo", body="Hi")
        self.assertEqual(error, "")
        self.assertEqual(result["delivery_status"], "accepted")
        self.assertEqual(world.smtp.sign_ins, [(ADDRESS, "Grüße-Straße-1!", True)])

    def test_a_wrong_password_with_an_umlaut_is_a_refusal_like_any_other(self):
        world = self.world(password="Grüße-Straße-1!")
        world.imap.password = world.smtp.password = "another"
        _, error = call("check_email", world.config)
        self.assertEqual(
            error, "authentication_failed: iCloud rejected the email address or app-specific password."
        )
        _, error = call("send_email", world.config, to="anna@roofer.example", subject="Hallo", body="Hi")
        self.assertEqual(
            error, "authentication_failed: iCloud rejected the email address or app-specific password."
        )
        self.assertEqual(world.smtp.messages, [])

    def test_a_folder_for_sent_mail_whose_name_comes_as_bytes_of_its_own_is_found(self):
        # Some servers send a folder name as a literal; the copy still
        # goes to the folder the server marks for sent mail.
        world = self.world()
        world.imap.listing = [
            '(\\HasNoChildren) "/" INBOX',
            '(\\HasNoChildren \\Sent) "/" {13}\r\nSent Messages',
        ]
        result, error = call("send_email", world.config, to="anna@roofer.example", subject="Hallo", body="Hi")
        self.assertEqual(error, "")
        self.assertEqual(result["sent_copy_status"], "saved")
        self.assertEqual(result["sent_mailbox"], "Sent Messages")
        self.assertEqual([folder for folder, _ in world.imap.appended], ["Sent Messages"])

    def test_a_server_an_administrator_entered_is_asked_of_the_proxy_and_not_reached_around_it(self):
        # IMAP_SERVER and SMTP_SERVER are system settings.  A server the
        # manifest does not name has to be allowed for the skill in Selu;
        # until then the answer says exactly that, and nothing is tried
        # around the proxy.
        world = self.world(IMAP_SERVER="mail.example.org", SMTP_SERVER="smtp.example.org")
        _, error = call("check_email", world.config)
        self.assertEqual(
            error,
            "host_not_allowed: Selu does not let this skill reach mail.example.org:993. An "
            "administrator opens System → Skills → iCloud Assistant → 'Advanced: addresses this "
            "skill may reach' and adds mail.example.org. If it is listed there, 'May use the "
            "internet' is switched off for the skill.",
        )
        self.assertEqual(world.proxy.asked, [("mail.example.org", 993)])
        self.assertEqual(world.imap.sign_ins, [])
        _, error = call("send_email", world.config, to="anna@roofer.example", subject="Hallo", body="Hi")
        self.assertTrue(error.startswith("host_not_allowed: Selu does not let this skill reach smtp.example.org:587."))
        self.assertEqual(world.smtp.sign_ins, [])
        # Once it is allowed there, it works.
        world.proxy.allowed |= {("mail.example.org", 993), ("smtp.example.org", 587)}
        result, error = call("check_email", world.config)
        self.assertEqual(error, "")
        self.assertEqual(len(result["emails"]), 1)

    def test_a_proxy_that_cannot_be_used_is_not_worked_around(self):
        world = self.world()
        world.proxy.close()
        _, error = call("check_email", world.config)
        self.assertEqual(error, "imap_unavailable: The iCloud mailbox could not be reached. Try again later.")
        _, error = call("send_email", world.config, to="anna@roofer.example", subject="Hallo", body="Hi")
        self.assertEqual(error, "smtp_unavailable: The iCloud mail server could not be reached.")
        self.assertEqual(world.imap.sign_ins + world.smtp.sign_ins, [])

    def test_a_certificate_that_is_not_icloud_s_ends_it_before_the_password(self):
        import ssl
        from tests.standins import trusting

        world = self.world()
        # The capability trusts only the public authorities: the stand-in's
        # certificate is one nobody stands behind.
        with trusting(ssl.create_default_context()):
            _, error = call("check_email", world.config)
            self.assertEqual(
                error,
                "certificate_not_trusted: The certificate of the iCloud mail server could not be "
                "verified, so no connection was made and no password was sent.",
            )
            _, error = call("send_email", world.config, to="anna@roofer.example", subject="Hallo", body="Hi")
            self.assertTrue(error.startswith("certificate_not_trusted: "))
        self.assertEqual(world.imap.sign_ins + world.smtp.sign_ins, [])


if __name__ == "__main__":
    unittest.main()
