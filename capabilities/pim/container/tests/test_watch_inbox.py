import concurrent.futures
import copy
import imaplib
import json
import os
import queue
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import grpc

import capability_pb2
import capability_pb2_grpc
from tests import CONFIG, contract, point_at, server
from tests.fake_imap import FakeImapServer, Mailbox
from tests import test_manifest
from tests.test_manifest import BLOCK, KIND, MANIFEST, value_of


class Listening:
    """watch_inbox running the way the server holds it: in the background,
    until it is told to stop."""

    def __init__(self, args=None, config=CONFIG):
        self.stop = threading.Event()
        self.chunks: queue.Queue = queue.Queue()
        self.error = None
        self.thread = threading.Thread(target=self._run, args=(args or {}, config), daemon=True)
        self.thread.start()

    def _run(self, args, config):
        try:
            for chunk in server.watch_inbox_chunks(args, config, self.stop.is_set):
                self.chunks.put(chunk)
        except Exception as error:  # noqa: BLE001 - handed to the test
            self.error = error

    def next(self, timeout=5):
        return self.chunks.get(timeout=timeout)

    def quiet(self, seconds=0.3):
        try:
            self.chunks.get(timeout=seconds)
        except queue.Empty:
            return True
        return False

    def close(self):
        self.stop.set()
        self.thread.join(5)
        return not self.thread.is_alive()

    def ended(self, timeout=5):
        self.thread.join(timeout)
        return not self.thread.is_alive()


def subjects(chunk):
    return [item["subject"] for item in chunk["items"]]


class ListenerTest(unittest.TestCase):
    idle = True

    def setUp(self):
        self.mailbox = Mailbox()
        self.fake = FakeImapServer(self.mailbox, idle=self.idle)
        self.addCleanup(self.fake.close)
        point_at(self.fake)
        self.open: list[Listening] = []
        self.addCleanup(lambda: [listening.close() for listening in self.open])
        # Tests do not wait as long as a real mailbox may.
        for name, value in [
            ("STOP_CHECK_SECONDS", 0.02),
            ("IDLE_REFRESH_SECONDS", 60),
            ("NO_IDLE_POLL_SECONDS", 0.05),
        ]:
            self.addCleanup(setattr, server, name, getattr(server, name))
            setattr(server, name, value)

    def listen(self, **args):
        listening = Listening(args)
        self.open.append(listening)
        return listening

    def wait_until(self, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.01)
        return False


class Arrivals(ListenerTest):
    def test_the_first_chunk_comes_at_once_and_old_mail_is_not_news(self):
        self.mailbox.add("Was here before")
        listening = self.listen()
        self.assertEqual(listening.next(), {"items": [], "cursor": "77:1"})
        self.assertTrue(listening.quiet())

    def test_a_mail_is_reported_the_moment_it_arrives(self):
        listening = self.listen()
        self.assertEqual(listening.next(), {"items": [], "cursor": "77:0"})
        self.assertTrue(self.fake.idling.wait(5))
        started = time.monotonic()
        self.mailbox.add("Offer for the roof", message_id="<offer@roofer.example>")
        chunk = listening.next()
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(chunk["cursor"], "77:1")
        item = chunk["items"][0]
        # The same item the list returns: one kind, read one way.
        self.assertEqual(item["message_id"], "offer@roofer.example")
        self.assertEqual(item["id"], "INBOX:77:1")
        for field in ("from_name", "from_address", "thread_id", "importance", "subject", "date"):
            self.assertIn(field, item)
        # And the next one too: the waiting was taken up again.
        self.assertTrue(self.fake.idling.wait(5))
        self.mailbox.add("Second")
        self.assertEqual(subjects(listening.next()), ["Second"])
        self.assertTrue(listening.quiet())

    def test_a_mail_that_arrives_just_as_the_waiting_starts_is_not_overlooked(self):
        # The server announces it in the same breath as its answer to IDLE.
        self.fake.on_idle_start = lambda: self.mailbox.add("In the gap")
        listening = self.listen()
        self.assertEqual(listening.next()["items"], [])
        self.assertEqual(subjects(listening.next()), ["In the gap"])

    def test_many_mails_come_in_small_chunks_each_with_its_position(self):
        self.addCleanup(setattr, server, "LISTEN_CHUNK_ITEMS", server.LISTEN_CHUNK_ITEMS)
        server.LISTEN_CHUNK_ITEMS = 2
        for number in range(5):
            self.mailbox.add(f"Mail {number}")
        listening = self.listen(cursor="77:0")
        chunks = [listening.next() for _ in range(3)]
        self.assertEqual([len(chunk["items"]) for chunk in chunks], [2, 2, 1])
        self.assertEqual([chunk["cursor"] for chunk in chunks], ["77:2", "77:4", "77:5"])
        self.assertEqual(subjects(chunks[0]), ["Mail 0", "Mail 1"])

    def test_the_mailbox_is_only_ever_opened_for_reading(self):
        self.mailbox.add("One")
        listening = self.listen(cursor="77:0")
        listening.next()
        self.assertIn("EXAMINE", self.fake.commands)
        self.assertNotIn("SELECT", self.fake.commands)


class Restarts(ListenerTest):
    def test_a_restart_neither_loses_nor_doubles_a_mail(self):
        listening = self.listen()
        cursor = listening.next()["cursor"]
        self.assertTrue(self.fake.idling.wait(5))
        self.mailbox.add("Before the restart")
        cursor = listening.next()["cursor"]
        self.assertTrue(listening.close())

        # Nobody listens: mail keeps arriving.
        self.mailbox.add("While nobody listened")
        self.mailbox.add("Read on the phone meanwhile", seen=True)

        again = self.listen(cursor=cursor)
        chunk = again.next()
        # Everything since the position, read or not - as the watcher
        # brings it; not the one already reported.
        self.assertEqual(
            subjects(chunk), ["While nobody listened", "Read on the phone meanwhile"]
        )
        self.assertEqual(chunk["cursor"], "77:3")
        self.assertTrue(again.quiet())
        # Neither turns up a second time later.
        self.assertTrue(self.fake.idling.wait(5))
        self.mailbox.add("After the restart")
        self.assertEqual(subjects(again.next()), ["After the restart"])

    def test_a_chunk_that_was_cut_off_is_sent_again_with_the_same_ids(self):
        self.mailbox.add("Sent twice", message_id="<twice@x.example>")
        first = self.listen(cursor="77:0").next()
        # The position was never written down: the same call again.
        second = self.listen(cursor="77:0").next()
        self.assertEqual(first, second)
        self.assertEqual(first["items"][0]["message_id"], "twice@x.example")

    def test_a_position_from_a_rebuilt_folder_starts_afresh(self):
        self.mailbox.add("Old")
        listening = self.listen(cursor="12:400")
        self.assertEqual(listening.next(), {"items": [], "cursor": "77:1"})

    def test_a_position_nobody_can_read_starts_afresh(self):
        for cursor in ("", "nonsense", "77:", ":5", "77:x"):
            self.assertEqual(server.parse_listen_cursor(cursor), ("", None), cursor)
        self.assertEqual(server.parse_listen_cursor("77:5"), ("77", 5))

    def test_without_a_next_uid_from_the_server_the_highest_one_is_looked_up(self):
        self.fake.send_uidnext = False
        self.mailbox.add("Old")
        self.mailbox.add("Older")
        listening = self.listen()
        self.assertEqual(listening.next(), {"items": [], "cursor": "77:2"})


class Endings(ListenerTest):
    def test_it_ends_cleanly_when_told_to_stop(self):
        listening = self.listen()
        listening.next()
        self.assertTrue(self.fake.idling.wait(5))
        self.assertTrue(listening.close(), "the listener is still running")
        self.assertIsNone(listening.error)
        # It said goodbye and left nothing open.
        self.assertTrue(self.wait_until(lambda: self.fake.logouts == 1))
        self.assertTrue(self.wait_until(lambda: self.fake.open_connections() == 0))
        self.assertIn("IDLE", self.fake.commands)

    def test_a_dropped_connection_is_repaired_without_losing_mail(self):
        listening = self.listen()
        listening.next()
        self.assertTrue(self.fake.idling.wait(5))
        # A healthy connection that is cut, as happens to idle ones.
        self.addCleanup(setattr, server, "LISTEN_HEALTHY_SECONDS", server.LISTEN_HEALTHY_SECONDS)
        server.LISTEN_HEALTHY_SECONDS = 0
        self.fake.drop_connections()
        self.mailbox.add("Arrived during the gap")
        self.assertEqual(subjects(listening.next(10)), ["Arrived during the gap"])
        self.assertIsNone(listening.error)
        self.assertEqual(self.fake.logins, 2)

    def test_a_mailbox_that_stays_unreachable_ends_the_stream_with_an_error(self):
        listening = self.listen()
        listening.next()
        self.assertTrue(self.fake.idling.wait(5))
        self.fake.close()
        self.assertTrue(listening.ended(15))
        self.assertIsInstance(listening.error, (OSError, server.imaplib.IMAP4.abort))

    def test_a_wrong_password_ends_the_stream_at_once(self):
        self.fake.refuse_login = True
        listening = self.listen()
        self.assertTrue(listening.ended())
        self.assertIsInstance(listening.error, server.ToolFailure)
        self.assertEqual(listening.error.code, "authentication_failed")
        self.assertTrue(self.wait_until(lambda: self.fake.open_connections() == 0))

    def test_missing_credentials_are_an_error_not_a_connection(self):
        listening = Listening(config={})
        self.assertTrue(listening.ended())
        self.assertIsInstance(listening.error, server.ToolFailure)
        self.assertEqual(listening.error.code, "missing_credentials")
        self.assertEqual(self.fake.logins, 0)

    def test_a_quiet_mailbox_still_says_it_is_alive(self):
        server.IDLE_REFRESH_SECONDS = 0.2
        listening = self.listen()
        first = listening.next()
        self.assertEqual(listening.next(), first)
        self.assertTrue(self.wait_until(lambda: self.fake.commands.count("IDLE") >= 2))


class WithoutIdle(ListenerTest):
    """A server that cannot wait is looked at on a timer instead."""

    idle = False

    def test_new_mail_is_still_reported(self):
        listening = self.listen()
        self.assertEqual(listening.next()["items"], [])
        self.mailbox.add("Found by looking")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            chunk = listening.next()
            if chunk["items"]:
                break
        self.assertEqual(subjects(chunk), ["Found by looking"])
        self.assertNotIn("IDLE", self.fake.commands)
        self.assertTrue(listening.close())


class Declared(test_manifest.MailDeclarationTest):
    """The listener as the manifest declares it."""

    def test_it_stands_in_for_the_inbox_watcher_and_brings_the_same_kind(self):
        listener = BLOCK["listeners"][0]
        self.assertEqual((listener["tool"], listener["emits"], listener["instead_of"]),
                         ("watch_inbox", "message", "inbox"))
        self.assertEqual(listener["emits"], BLOCK["watchers"][0]["emits"])

    def test_a_listener_that_names_no_watcher_of_its_kind_would_be_dropped(self):
        for change in ({"instead_of": "nope"}, {"emits": "nope"}, {"tool": "send_email"}):
            broken = copy.deepcopy(MANIFEST)
            broken["proactivity"]["listeners"][0].update(change)
            self.assertNotEqual(contract.problems(broken), [], change)

    def test_the_listener_brings_the_same_item_under_the_same_id(self):
        listener = BLOCK["listeners"][0]
        _, polled = self.poll({})

        def chunk_for(cursor):
            args = contract.render_args(listener["args"], {"cursor": cursor})
            chunks = server.watch_inbox_chunks(args, CONFIG, lambda: False)
            try:
                return args, next(chunks)
            finally:
                chunks.close()

        # Opened for the first time there is no position: old mail is the
        # watcher's, and the chunk says where the listener stands.
        args, chunk = chunk_for({})
        self.assertNotIn("cursor", args)
        self.assertEqual(contract.read(listener["items"], chunk), [[]])
        cursor = {name: contract.read(path, chunk)[0] for name, path in listener["cursor"].items()}
        self.assertEqual(cursor, {"position": "77:1"})

        # Opened again from an earlier position it brings what the watcher
        # brings, item for item: one id, so Selu knows it has it already.
        args, chunk = chunk_for({"position": "77:0"})
        self.assertEqual(args["cursor"], "77:0")
        items = contract.read(listener["items"], chunk)[0]
        self.assert_item_reads(items[0])
        self.assertEqual(value_of(KIND["item"]["id"], items[0]), value_of(KIND["item"]["id"], polled[0]))
        self.assertLessEqual(server.LISTEN_CHUNK_ITEMS, contract.MAX_ITEMS_PER_CHUNK)


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command for a certificate")
class OverTls(ListenerTest):
    """Encrypted, as the real mailbox is reached: what the server says may
    sit inside the encryption layer where the socket does not show it."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.folder, True)
        key, certificate = os.path.join(cls.folder, "key.pem"), os.path.join(cls.folder, "cert.pem")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=localhost", "-keyout", key, "-out", certificate],
            check=True, capture_output=True,
        )
        cls.server_side = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.server_side.load_cert_chain(certificate, key)

    def setUp(self):
        super().setUp()
        self.fake.close()
        self.fake = FakeImapServer(self.mailbox, tls=self.server_side)
        self.addCleanup(self.fake.close)
        # The certificate is made up for the test: it is not checked.
        trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        trusting.check_hostname = False
        trusting.verify_mode = ssl.CERT_NONE
        port = self.fake.port
        self.addCleanup(setattr, server.net, "open_imap", server.net.open_imap)
        server.net.open_imap = lambda host, _port, security=None: imaplib.IMAP4_SSL(
            "127.0.0.1", port, ssl_context=trusting, timeout=10
        )

    def test_mail_is_reported_as_it_arrives_and_the_stream_ends_cleanly(self):
        listening = self.listen()
        self.assertEqual(listening.next(), {"items": [], "cursor": "77:0"})
        for number in range(3):
            self.assertTrue(self.fake.idling.wait(5))
            self.mailbox.add(f"Mail {number}")
            self.assertEqual(subjects(listening.next()), [f"Mail {number}"])
        self.assertTrue(listening.quiet())
        self.assertTrue(listening.close())
        self.assertIsNone(listening.error)
        self.assertTrue(self.wait_until(lambda: self.fake.logouts == 1))

    def test_a_mail_that_arrives_just_as_the_waiting_starts_is_not_overlooked(self):
        self.fake.on_idle_start = lambda: self.mailbox.add("In the gap")
        listening = self.listen()
        self.assertEqual(listening.next()["items"], [])
        self.assertEqual(subjects(listening.next()), ["In the gap"])

    def test_a_dropped_connection_is_repaired(self):
        listening = self.listen()
        listening.next()
        self.assertTrue(self.fake.idling.wait(5))
        self.fake.drop_connections()
        self.mailbox.add("Arrived during the gap")
        self.assertEqual(subjects(listening.next(10)), ["Arrived during the gap"])
        self.assertIsNone(listening.error)


class OverGrpc(ListenerTest):
    """The whole way: the stream the server opens, and lets go of."""

    def setUp(self):
        super().setUp()
        self.servicer = server.PimCapabilityServicer()
        self.grpc_server = grpc.server(concurrent.futures.ThreadPoolExecutor(max_workers=4))
        capability_pb2_grpc.add_CapabilityServicer_to_server(self.servicer, self.grpc_server)
        port = self.grpc_server.add_insecure_port("127.0.0.1:0")
        self.grpc_server.start()
        self.addCleanup(self.grpc_server.stop, 0)
        self.channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        self.addCleanup(self.channel.close)
        self.stub = capability_pb2_grpc.CapabilityStub(self.channel)

    def request(self, tool="watch_inbox", **args):
        return capability_pb2.InvokeRequest(
            tool_name=tool,
            args_json=json.dumps(args).encode(),
            config_json=json.dumps(CONFIG).encode(),
            capability_id="pim",
        )

    def test_chunks_arrive_and_the_stream_ends_when_the_caller_lets_go(self):
        call = self.stub.StreamInvoke(self.request(folder="INBOX"))
        first = next(call)
        self.assertEqual(json.loads(first.data), {"items": [], "cursor": "77:0"})
        self.assertFalse(first.done)
        self.assertEqual(first.error, "")
        self.assertTrue(self.fake.idling.wait(5))
        self.mailbox.add("Over the wire")
        self.assertEqual(subjects(json.loads(next(call).data)), ["Over the wire"])

        call.cancel()
        # The capability notices, leaves the mailbox and holds nothing.
        self.assertTrue(self.wait_until(lambda: self.fake.logouts == 1))
        self.assertTrue(self.wait_until(lambda: self.fake.open_connections() == 0))
        self.assertTrue(self.wait_until(lambda: not self.servicer._listeners))

    def test_a_shutdown_ends_open_streams(self):
        call = self.stub.StreamInvoke(self.request())
        next(call)
        self.servicer.stop_listeners()
        self.assertEqual(list(call), [])
        self.assertTrue(self.wait_until(lambda: self.fake.logouts == 1))

    def test_a_refused_login_is_reported_as_an_error_chunk(self):
        self.fake.refuse_login = True
        chunks = list(self.stub.StreamInvoke(self.request()))
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].done)
        self.assertEqual(
            chunks[0].error,
            "authentication_failed: iCloud rejected the email address or app-specific password.",
        )
        # The password is nowhere in what goes back.
        self.assertNotIn(CONFIG["APP_PASSWORD"], chunks[0].error)

    def test_called_without_a_stream_it_answers_once(self):
        self.mailbox.add("Unread since")
        response = self.stub.Invoke(self.request(cursor="77:0"))
        result = json.loads(response.result_json)
        self.assertEqual(subjects(result), ["Unread since"])
        self.assertEqual(result["cursor"], "77:1")
        self.assertTrue(self.wait_until(lambda: self.fake.open_connections() == 0))

    def test_the_other_tools_still_answer_a_stream_with_one_chunk(self):
        self.mailbox.add("Listed")
        chunks = list(self.stub.StreamInvoke(self.request(tool="check_email")))
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].done)
        self.assertEqual(json.loads(chunks[0].data)["emails"][0]["subject"], "Listed")


if __name__ == "__main__":
    unittest.main()
