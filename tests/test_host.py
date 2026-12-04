"""Tests for bridge/host.py. Run: python3 -m unittest discover -s tests"""

import io
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bridge"))
import host  # noqa: E402

NOW = 1_800_000_000


def state(**overrides):
    payload = {"type": "state", "unread": 2, "messages": [
        {"id": 7, "subject": "Hallo", "author": '"Jane Doe" <jane@example.org>', "date": NOW * 1000},
    ]}
    payload.update(overrides)
    return payload


class SanitizeTests(unittest.TestCase):
    def test_keeps_a_normal_message(self):
        s = host.sanitize_state(state(), now=NOW)
        self.assertEqual(s["unread"], 2)
        self.assertEqual(s["messages"], [{"id": 7, "subject": "Hallo", "author": "Jane Doe", "date": NOW * 1000}])
        self.assertTrue(s["running"])

    def test_markup_shaped_subject_stays_literal_text(self):
        # The bar renders PlainText; the bridge must not mangle or drop it either.
        evil = '<img src="https://example.invalid/tracker"><b>Gewinn</b>'
        s = host.sanitize_state(state(messages=[{"id": 1, "subject": evil, "author": evil, "date": 0}]), now=NOW)
        self.assertEqual(s["messages"][0]["subject"], evil)
        self.assertNotIn("\n", s["messages"][0]["author"])

    def test_strips_control_and_bidi_characters(self):
        s = host.sanitize_state(state(messages=[{"id": 1, "subject": "a\x00b\nc‮d​e", "author": "x", "date": 0}]), now=NOW)
        self.assertEqual(s["messages"][0]["subject"], "a b c d e")

    def test_caps_lengths_and_counts(self):
        many = [{"id": i, "subject": "s" * 5000, "author": "a" * 5000, "date": 0} for i in range(1, 100)]
        s = host.sanitize_state(state(unread=10**9, messages=many), now=NOW)
        self.assertEqual(len(s["messages"]), host.MAX_MESSAGES)
        self.assertLessEqual(len(s["messages"][0]["subject"]), host.MAX_SUBJECT)
        self.assertLessEqual(len(s["messages"][0]["author"]), host.MAX_AUTHOR)
        self.assertEqual(s["unread"], 999999)

    def test_rejects_bad_ids_and_types(self):
        bad = [{"id": "7"}, {"id": -1}, {"id": True}, {"id": 2**60}, "x", None]
        s = host.sanitize_state(state(unread="lots", messages=bad), now=NOW)
        self.assertEqual(s["messages"], [])
        self.assertEqual(s["unread"], 0)
        self.assertIsNone(host.sanitize_state({"type": "other"}))
        self.assertIsNone(host.sanitize_state([]))

    def test_far_future_dates_are_dropped(self):
        s = host.sanitize_state(state(messages=[{"id": 1, "subject": "", "author": "", "date": (NOW + 10**6) * 1000}]), now=NOW)
        self.assertEqual(s["messages"][0]["date"], 0)

    def test_author_forms(self):
        self.assertEqual(host.author_name("bob@example.org"), "bob@example.org")
        self.assertEqual(host.author_name("<bob@example.org>"), "bob@example.org")
        self.assertEqual(host.author_name("Bob Smith <bob@example.org>"), "Bob Smith")
        self.assertEqual(host.author_name(None), "")


class CommandTests(unittest.TestCase):
    def test_accepts_known_commands(self):
        self.assertEqual(host.parse_command(b'{"cmd":"open","id":5}'), {"cmd": "open", "id": 5})
        self.assertEqual(host.parse_command(b'{"cmd":"refresh","id":"x"}'), {"cmd": "refresh"})
        self.assertEqual(host.parse_command(b'{"cmd":"readall","id":"rm -rf"}'), {"cmd": "readall"})

    def test_rejects_everything_else(self):
        for raw in [b'{"cmd":"delete","id":5}', b'{"cmd":"open","id":"5"}', b'{"cmd":"open"}',
                    b"not json", b"\xff\xfe", b"[]", b'{"cmd":"open","id":5,"x":"' + b"a" * 300 + b'"}']:
            self.assertIsNone(host.parse_command(raw), raw)


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name

    def tearDown(self):
        if self.old is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old
        self.tmp.cleanup()

    def test_state_commands_and_shutdown(self):
        r_in, w_in = os.pipe()
        stdout = io.BytesIO()
        h = host.Host(os.fdopen(r_in, "rb"), stdout)
        thread = threading.Thread(target=h.run)
        thread.start()
        writer = os.fdopen(w_in, "wb")
        body = json.dumps(state()).encode()
        writer.write(struct.pack("=I", len(body)) + body)
        writer.flush()

        deadline = time.time() + 3
        while time.time() < deadline and not (os.path.exists(host.state_path()) and os.path.exists(host.socket_path())):
            time.sleep(0.02)
        with open(host.state_path()) as f:
            self.assertEqual(json.load(f)["unread"], 2)

        self.assertEqual(host.client(["open", "7"]), 0)
        self.assertEqual(host.client(["open", "abc"]), 64)
        self.assertEqual(oct(os.stat(host.socket_path()).st_mode & 0o777), "0o600")

        writer.close()  # Thunderbird quits.
        thread.join(3)
        self.assertFalse(thread.is_alive())
        with open(host.state_path()) as f:
            self.assertFalse(json.load(f)["running"])
        self.assertFalse(os.path.exists(host.socket_path()))
        self.assertEqual(host.client(["refresh"]), 2)

        out = stdout.getvalue()
        (length,) = struct.unpack("=I", out[:4])
        self.assertEqual(json.loads(out[4:4 + length]), {"cmd": "open", "id": 7})

    def test_oversized_native_message_ends_cleanly(self):
        r_in, w_in = os.pipe()
        h = host.Host(os.fdopen(r_in, "rb"), io.BytesIO())
        os.write(w_in, struct.pack("=I", host.MAX_NATIVE_MESSAGE + 1))
        os.close(w_in)
        h.run()
        with open(host.state_path()) as f:
            self.assertFalse(json.load(f)["running"])


if __name__ == "__main__":
    unittest.main()
