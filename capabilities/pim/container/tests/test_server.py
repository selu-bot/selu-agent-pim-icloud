import json
import threading
import unittest
from unittest import mock

import capability_pb2
import server


class FakeSmtp:
    refused = {}
    send_exception = None
    login_exception = None
    quit_exception = None
    last = None

    def __init__(self, host, port, security):
        # What the capability asked for: the server for outgoing mail, its
        # port, and how the connection is encrypted.
        self.host = host
        self.port = port
        self.security = security
        self.message = None
        self.recipients = None
        self.login_name = None
        FakeSmtp.last = self

    def login(self, email_address, password):
        self.login_name = email_address
        if self.login_exception:
            raise self.login_exception

    def send_message(self, message, from_addr, to_addrs):
        self.message = message
        self.recipients = list(to_addrs)
        if self.send_exception:
            raise self.send_exception
        return dict(self.refused)

    def quit(self):
        if self.quit_exception:
            raise self.quit_exception

    def close(self):
        return None


class FakeImapConnection:
    def __init__(self):
        self.list_status = "OK"
        self.list_data = [b'(\\HasNoChildren \\Sent) "/" "Sent Messages"']
        self.append_status_by_mailbox = {}
        self.append_calls = []

    def list(self):
        return self.list_status, self.list_data

    def append(self, mailbox, flags, internal_date, raw_message):
        self.append_calls.append(
            {
                "mailbox": mailbox,
                "flags": flags,
                "internal_date": internal_date,
                "raw_message": raw_message,
            }
        )
        return self.append_status_by_mailbox.get(mailbox, "OK"), [b"1"]


class FakeImapManager:
    def __init__(self):
        self.connection = FakeImapConnection()

    def run(self, _operation_name, fn):
        return fn(self.connection)


class SendEmailTests(unittest.TestCase):
    def setUp(self):
        FakeSmtp.refused = {}
        FakeSmtp.send_exception = None
        FakeSmtp.login_exception = None
        FakeSmtp.quit_exception = None
        FakeSmtp.last = None
        self.config = {
            "EMAIL_ADDRESS": "sender@icloud.com",
            "APP_PASSWORD": "app-password",
        }
        self.args = {
            "to": '"Doe, Jane" <jane@example.com>, john@example.com',
            "subject": "Status",
            "body": "Hello",
        }
        self.artifacts = {}
        self.lock = threading.Lock()
        self.imap = FakeImapManager()
        # The connection to the server for outgoing mail is a stand-in; how
        # the real one is made and encrypted is tried in test_net.
        self.smtp_patch = mock.patch.object(server.net, "open_smtp", FakeSmtp)
        self.smtp_patch.start()

    def tearDown(self):
        self.smtp_patch.stop()

    def send(self, args=None):
        return json.loads(
            server.handle_send_email(
                args or self.args,
                self.config,
                self.artifacts,
                self.lock,
                self.imap,
            )
        )

    def test_full_acceptance_has_stable_headers_and_goes_to_icloud_s_server(self):
        result = self.send()

        self.assertTrue(result["ok"])
        self.assertEqual(result["delivery_status"], "accepted")
        self.assertFalse(result["retry_safe"])
        self.assertEqual(
            result["accepted_recipients"],
            ["jane@example.com", "john@example.com"],
        )
        self.assertRegex(result["message_id"], r"^<[^<>]+@icloud\.com>$")
        self.assertEqual(
            (FakeSmtp.last.host, FakeSmtp.last.port, FakeSmtp.last.security),
            ("smtp.mail.me.com", 587, server.net.STARTTLS),
        )
        self.assertEqual(FakeSmtp.last.login_name, "sender@icloud.com")
        self.assertEqual(FakeSmtp.last.message["Message-ID"], result["message_id"])
        self.assertTrue(FakeSmtp.last.message["Date"])

        self.assertEqual(result["sent_copy_status"], "saved")
        self.assertEqual(result["sent_mailbox"], "Sent Messages")
        self.assertEqual(len(self.imap.connection.append_calls), 1)
        append_call = self.imap.connection.append_calls[0]
        self.assertEqual(append_call["mailbox"], '"Sent Messages"')
        self.assertEqual(append_call["flags"], r"(\Seen)")
        self.assertIn(result["message_id"].encode(), append_call["raw_message"])
        self.assertIn(b"Subject: Status", append_call["raw_message"])
        saved_message = server.email.message_from_bytes(append_call["raw_message"])
        saved_text, _ = server.get_email_body(saved_message)
        self.assertEqual(saved_text, "Hello")

    def test_partial_refusal_is_not_reported_as_success(self):
        FakeSmtp.refused = {"john@example.com": (550, b"rejected")}

        result = self.send()

        self.assertFalse(result["ok"])
        self.assertEqual(result["delivery_status"], "partial")
        self.assertEqual(result["accepted_recipients"], ["jane@example.com"])
        self.assertEqual(result["refused_recipients"], ["john@example.com"])
        self.assertFalse(result["retry_safe"])
        self.assertEqual(result["sent_copy_status"], "saved")
        self.assertEqual(len(self.imap.connection.append_calls), 1)

    def test_unknown_delivery_is_not_safe_to_retry_and_consumes_attachment(self):
        self.artifacts["artifact-1"] = {
            "filename": "report.pdf",
            "mime_type": "application/pdf",
            "data": b"pdf",
        }
        args = dict(self.args)
        args["attachments"] = [{"artifact_id": "artifact-1"}]
        FakeSmtp.send_exception = server.smtplib.SMTPServerDisconnected("lost")

        result = self.send(args)

        self.assertEqual(result["delivery_status"], "unknown")
        self.assertFalse(result["retry_safe"])
        self.assertNotIn("artifact-1", self.artifacts)
        self.assertEqual(result["sent_copy_status"], "not_attempted")
        self.assertEqual(self.imap.connection.append_calls, [])

    def test_definite_auth_failure_preserves_attachment(self):
        self.artifacts["artifact-1"] = {
            "filename": "report.pdf",
            "mime_type": "application/pdf",
            "data": b"pdf",
        }
        args = dict(self.args)
        args["attachments"] = [{"capability_artifact_id": "artifact-1"}]
        FakeSmtp.login_exception = server.smtplib.SMTPAuthenticationError(535, b"bad")

        with self.assertRaises(server.ToolFailure) as raised:
            self.send(args)

        self.assertEqual(raised.exception.code, "authentication_failed")
        self.assertIn("artifact-1", self.artifacts)
        self.assertEqual(self.imap.connection.append_calls, [])

    def test_all_recipients_refused_is_a_definite_failure(self):
        FakeSmtp.send_exception = server.smtplib.SMTPRecipientsRefused(
            {"jane@example.com": (550, b"no"), "john@example.com": (550, b"no")}
        )

        with self.assertRaises(server.ToolFailure) as raised:
            self.send()

        self.assertEqual(raised.exception.code, "recipients_refused")

    def test_quit_failure_does_not_overturn_acceptance(self):
        FakeSmtp.quit_exception = server.smtplib.SMTPServerDisconnected("quit failed")

        result = self.send()

        self.assertEqual(result["delivery_status"], "accepted")

    def test_reply_requires_rfc_message_id(self):
        args = dict(self.args)
        args["reply_to_email_id"] = "12345"

        with self.assertRaises(server.ToolFailure) as raised:
            self.send(args)

        self.assertEqual(raised.exception.code, "invalid_reply_message_id")

    def test_reply_takes_the_message_id_of_a_check_email_item(self):
        # check_email items carry the id without angle brackets.
        args = dict(self.args)
        args["reply_to_message_id"] = "original@example.com"

        self.send(args)

        self.assertEqual(FakeSmtp.last.message["In-Reply-To"], "<original@example.com>")
        self.assertEqual(FakeSmtp.last.message["References"], "<original@example.com>")

    def test_sent_mailbox_falls_back_when_server_has_no_special_use_flag(self):
        self.imap.connection.list_data = [b'(\\HasNoChildren) "/" "Archive"']

        result = self.send()

        self.assertEqual(result["sent_copy_status"], "saved")
        self.assertEqual(result["sent_mailbox"], "Sent Messages")
        self.assertEqual(
            self.imap.connection.append_calls[0]["mailbox"],
            '"Sent Messages"',
        )

    def test_sent_copy_failure_does_not_turn_smtp_acceptance_into_retry(self):
        self.imap.connection.append_status_by_mailbox = {
            '"Sent Messages"': "NO",
            '"Sent"': "NO",
        }

        result = self.send()

        self.assertTrue(result["ok"])
        self.assertEqual(result["delivery_status"], "accepted")
        self.assertFalse(result["retry_safe"])
        self.assertEqual(result["sent_copy_status"], "failed")
        self.assertNotIn("sent_mailbox", result)
        self.assertEqual(
            [call["mailbox"] for call in self.imap.connection.append_calls],
            ['"Sent Messages"', '"Sent"'],
        )


class InvokeContractTests(unittest.TestCase):
    def setUp(self):
        self.servicer = server.PimCapabilityServicer()
        self.config = json.dumps(
            {"EMAIL_ADDRESS": "sender@icloud.com", "APP_PASSWORD": "secret"}
        ).encode()

    def request(self, tool_name="check_email", args=b"{}"):
        return capability_pb2.InvokeRequest(
            tool_name=tool_name,
            capability_id="pim",
            args_json=args,
            config_json=self.config,
        )

    def test_legacy_handler_error_uses_protobuf_error_without_leaking_details(self):
        with mock.patch.object(
            server,
            "handle_check_email",
            return_value=json.dumps({"error": "backend secret detail"}),
        ):
            response = self.servicer.Invoke(self.request(), None)

        self.assertFalse(response.result_json)
        self.assertIn("check_email_failed", response.error)
        self.assertNotIn("backend secret detail", response.error)
        self.assertNotIn("secret", response.error)

    def test_malformed_or_non_object_arguments_are_rejected(self):
        for args in [b"{", b"[]", b'"query"']:
            with self.subTest(args=args):
                response = self.servicer.Invoke(self.request(args=args), None)
                self.assertFalse(response.result_json)
                self.assertIn("invalid_arguments", response.error)

    def test_streaming_mirrors_invoke_errors(self):
        chunks = list(self.servicer.StreamInvoke(self.request(tool_name="unknown"), None))

        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].done)
        self.assertIn("unknown_tool", chunks[0].error)
        self.assertFalse(chunks[0].data)


if __name__ == "__main__":
    unittest.main()
