"""How a mail server is reached: through Selu's proxy, encrypted before
anything is said, with the server's certificate checked.

The capability's own connection code runs here against stand-ins on this
machine: a proxy that takes CONNECT, and IMAP and SMTP servers that show a
certificate made out to iCloud's server names.
"""

import base64
import imaplib
import smtplib
import ssl
import unittest
from unittest import mock

import net
from tests import LEFT_THE_MACHINE, REAL_OPEN_IMAP, REAL_OPEN_SMTP
from tests.fake_imap import FakeImapServer, Mailbox
from tests.standins import (
    HAS_OPENSSL, NEEDS_OPENSSL, FakeProxy, FakeSmtpServer, certificate, proxy_in_environment, trusting,
)


@unittest.skipUnless(HAS_OPENSSL, NEEDS_OPENSSL)
class Reaching(unittest.TestCase):
    def setUp(self):
        self.shown, self.trusted = certificate()
        self.proxy = FakeProxy()
        self.addCleanup(self.proxy.close)
        for entered in (trusting(self.trusted), proxy_in_environment(self.proxy)):
            entered.__enter__()
            self.addCleanup(entered.__exit__, None, None, None)
        self.left_before = len(LEFT_THE_MACHINE)

    def tearDown(self):
        # Whatever happened: nothing was tried outside this machine.
        self.assertEqual(LEFT_THE_MACHINE[self.left_before:], [])

    def imap(self, host="imap.mail.me.com", port=993, **options) -> FakeImapServer:
        fake = FakeImapServer(Mailbox(), **options)
        self.addCleanup(fake.close)
        self.proxy.route(host, port, fake.port)
        return fake

    def smtp(self, host="smtp.mail.me.com", port=587, **options) -> FakeSmtpServer:
        fake = FakeSmtpServer(**options)
        self.addCleanup(fake.close)
        self.proxy.route(host, port, fake.port)
        return fake


class IncomingMail(Reaching):
    def test_imap_goes_through_the_proxy_and_is_encrypted_from_the_first_byte(self):
        fake = self.imap(tls=self.shown)
        conn = REAL_OPEN_IMAP("imap.mail.me.com", 993, net.TLS)
        self.addCleanup(conn.shutdown)
        net.imap_login(conn, "me@icloud.example", "secret")
        self.assertEqual(self.proxy.asked, [("imap.mail.me.com", 993)])
        self.assertEqual(fake.sign_ins, [("LOGIN", "me@icloud.example", "secret")])
        self.assertEqual(fake.signed_in_encrypted, [True])
        self.assertIsInstance(conn.sock, ssl.SSLSocket)

    def test_a_certificate_for_another_name_ends_it_before_anything_is_said(self):
        # The stand-in shows a certificate for iCloud's names; asked
        # for under a name that is not on it, it is not trusted.
        fake = self.imap(host="imap.elsewhere.example", tls=self.shown)
        with self.assertRaises(ssl.SSLCertVerificationError):
            REAL_OPEN_IMAP("imap.elsewhere.example", 993, net.TLS)
        self.assertEqual(fake.sign_ins, [])

    def test_a_certificate_no_authority_stands_behind_is_not_trusted(self):
        fake = self.imap(tls=self.shown)
        with trusting(ssl.create_default_context()):
            with self.assertRaises(ssl.SSLCertVerificationError):
                REAL_OPEN_IMAP("imap.mail.me.com", 993, net.TLS)
        self.assertEqual(fake.sign_ins, [])

    def test_a_host_the_proxy_does_not_allow_is_said_and_not_worked_around(self):
        with self.assertRaises(net.NotAllowed) as raised:
            REAL_OPEN_IMAP("mail.example.org", 993, net.TLS)
        self.assertEqual((raised.exception.host, raised.exception.port), ("mail.example.org", 993))
        self.assertEqual(self.proxy.asked, [("mail.example.org", 993)])

    def test_a_proxy_that_does_not_know_the_container_is_not_worked_around(self):
        self.imap(tls=self.shown)
        self.proxy.token = "another-token"
        with self.assertRaises(OSError) as raised:
            REAL_OPEN_IMAP("imap.mail.me.com", 993, net.TLS)
        self.assertNotIsInstance(raised.exception, net.NotAllowed)
        self.assertIn("407", str(raised.exception))

    def test_a_proxy_that_is_not_there_is_not_worked_around(self):
        self.imap(tls=self.shown)
        self.proxy.close()
        with self.assertRaises(OSError):
            REAL_OPEN_IMAP("imap.mail.me.com", 993, net.TLS)

    def test_a_server_that_cannot_be_reached_behind_the_proxy(self):
        # Selu's proxy confirms the tunnel and says inside it that the far
        # side did not answer.
        self.proxy.allowed = {("imap.mail.me.com", 993)}
        with self.assertRaises(OSError) as raised:
            REAL_OPEN_IMAP("imap.mail.me.com", 993, net.TLS)
        self.assertNotIsInstance(raised.exception, (net.NotAllowed, ssl.SSLCertVerificationError))

    def test_port_143_is_upgraded_before_the_sign_in(self):
        fake = self.imap(host="mail.example.org", port=143)
        fake.starttls = self.shown
        conn = REAL_OPEN_IMAP("mail.example.org", 143, net.STARTTLS)
        self.addCleanup(conn.shutdown)
        net.imap_login(conn, "me@example.org", "secret")
        self.assertEqual(fake.commands[:2], ["CAPABILITY", "STARTTLS"])
        self.assertEqual(fake.signed_in_encrypted, [True])

    def test_a_server_without_encryption_is_not_talked_to(self):
        fake = self.imap(host="mail.example.org", port=143)
        with self.assertRaises(net.NoEncryption):
            REAL_OPEN_IMAP("mail.example.org", 143, net.STARTTLS)
        self.assertEqual(fake.sign_ins, [])

    def test_a_password_with_an_umlaut_is_sent_as_it_is(self):
        fake = self.imap(tls=self.shown)
        fake.password = "Grüße-1!"
        conn = REAL_OPEN_IMAP("imap.mail.me.com", 993, net.TLS)
        self.addCleanup(conn.shutdown)
        net.imap_login(conn, "me@icloud.example", "Grüße-1!")
        self.assertEqual(fake.sign_ins, [("AUTHENTICATE", "me@icloud.example", "Grüße-1!")])
        self.assertEqual(fake.logins, 1)

    def test_a_wrong_password_with_an_umlaut_is_a_refusal_like_any_other(self):
        fake = self.imap(tls=self.shown)
        fake.password = "right"
        conn = REAL_OPEN_IMAP("imap.mail.me.com", 993, net.TLS)
        self.addCleanup(conn.shutdown)
        with self.assertRaises(imaplib.IMAP4.error):
            net.imap_login(conn, "me@icloud.example", "fälsch")

    def test_without_a_proxy_the_server_is_reached_directly(self):
        shown, trusted = certificate("localhost")
        fake = FakeImapServer(Mailbox(), tls=shown)
        self.addCleanup(fake.close)
        with proxy_in_environment(None), trusting(trusted):
            conn = REAL_OPEN_IMAP("localhost", fake.port, net.TLS)
            self.addCleanup(conn.shutdown)
            net.imap_login(conn, "me@example.org", "secret")
        self.assertEqual(self.proxy.asked, [])
        self.assertEqual(fake.logins, 1)


class OutgoingMail(Reaching):
    def test_port_587_is_upgraded_before_the_sign_in(self):
        fake = self.smtp(tls=self.shown)
        server = REAL_OPEN_SMTP("smtp.mail.me.com", 587, net.STARTTLS)
        self.addCleanup(server.close)
        net.smtp_login(server, "me@icloud.example", "secret")
        server.quit()
        self.assertEqual(self.proxy.asked, [("smtp.mail.me.com", 587)])
        self.assertEqual(fake.sign_ins, [("me@icloud.example", "secret", True)])

    def test_port_465_is_encrypted_from_the_first_byte(self):
        fake = self.smtp(host="smtp.example.org", port=465, tls=self.shown, implicit=True)
        server = REAL_OPEN_SMTP("smtp.example.org", 465, net.TLS)
        self.addCleanup(server.close)
        net.smtp_login(server, "me@example.org", "secret")
        server.quit()
        self.assertEqual(self.proxy.asked, [("smtp.example.org", 465)])
        self.assertEqual(fake.sign_ins, [("me@example.org", "secret", True)])

    def test_a_server_that_offers_no_starttls_gets_no_password(self):
        fake = self.smtp(tls=self.shown)
        fake.offer_starttls = False
        with self.assertRaises(net.NoEncryption):
            REAL_OPEN_SMTP("smtp.mail.me.com", 587, net.STARTTLS)
        self.assertEqual(fake.sign_ins, [])

    def test_a_certificate_for_another_name_ends_it_before_the_sign_in(self):
        for host, port, security, implicit in (
            ("smtp.elsewhere.example", 587, net.STARTTLS, False),
            ("smtp.elsewhere.example", 465, net.TLS, True),
        ):
            with self.subTest(port=port):
                fake = self.smtp(host=host, port=port, tls=self.shown, implicit=implicit)
                with self.assertRaises(ssl.SSLCertVerificationError):
                    REAL_OPEN_SMTP(host, port, security)
                self.assertEqual(fake.sign_ins, [])

    def test_a_host_the_proxy_does_not_allow_is_said(self):
        with self.assertRaises(net.NotAllowed):
            REAL_OPEN_SMTP("mail.example.org", 465, net.TLS)
        with self.assertRaises(net.NotAllowed):
            REAL_OPEN_SMTP("mail.example.org", 587, net.STARTTLS)

    def test_a_server_that_cannot_be_reached_behind_the_proxy(self):
        self.proxy.allowed = {("smtp.mail.me.com", 587), ("smtp.example.org", 465)}
        for host, port, security in (("smtp.mail.me.com", 587, net.STARTTLS), ("smtp.example.org", 465, net.TLS)):
            with self.subTest(port=port):
                with self.assertRaises((OSError, smtplib.SMTPException)) as raised:
                    REAL_OPEN_SMTP(host, port, security)
                self.assertNotIsInstance(raised.exception, net.NotAllowed)

    def test_a_password_with_an_umlaut_is_sent_as_it_is(self):
        fake = self.smtp(tls=self.shown)
        fake.password = "Grüße-1!"
        server = REAL_OPEN_SMTP("smtp.mail.me.com", 587, net.STARTTLS)
        self.addCleanup(server.close)
        net.smtp_login(server, "me@icloud.example", "Grüße-1!")
        self.assertEqual(fake.sign_ins, [("me@icloud.example", "Grüße-1!", True)])
        with self.assertRaises(smtplib.SMTPAuthenticationError):
            other = REAL_OPEN_SMTP("smtp.mail.me.com", 587, net.STARTTLS)
            self.addCleanup(other.close)
            net.smtp_login(other, "me@icloud.example", "fälsch")


class TheProxyInTheEnvironment(unittest.TestCase):
    def test_the_proxy_and_the_container_s_token_are_read_from_the_environment(self):
        proxy = FakeProxy(token="tok/en with space")
        self.addCleanup(proxy.close)
        with proxy_in_environment(None):
            self.assertIsNone(net.proxy_from_env())
        with mock.patch.dict(
            "os.environ", {"HTTPS_PROXY": "http://selu:tok%2Fen%20with%20space@127.0.0.1:3128"}
        ):
            host, port, authorization = net.proxy_from_env()
        self.assertEqual((host, port), ("127.0.0.1", 3128))
        self.assertEqual(base64.b64decode(authorization.split(" ")[1]), b"selu:tok/en with space")


if __name__ == "__main__":
    unittest.main()
