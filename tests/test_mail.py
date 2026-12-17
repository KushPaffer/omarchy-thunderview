"""Tests for bridge/mailcore.py and bridge/mailwatch.py, against a tiny fake
IMAP server (plain TCP on localhost; the real code only does TLS/STARTTLS).
Run: python3 -m unittest discover -s tests"""

import imaplib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bridge"))
import mailcore  # noqa: E402
import mailwatch  # noqa: E402


def header(subject, sender, date="Thu, 03 Dec 2026 20:00:00 +0100"):
    return f"Subject: {subject}\r\nFrom: {sender}\r\nDate: {date}\r\n\r\n".encode()


class FakeImap(threading.Thread):
    """Just enough IMAP4rev1 + IDLE for the watcher; one client at a time."""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.password = "secret"
        self.messages = {}  # uid -> [header bytes, seen]
        self.uidnext = 1
        self.idlers = []
        self.lock = threading.Lock()
        self.stored = []
        self.flood = 0  # untagged lines to send before answering STATUS
        self.uidvalidity = 7

    def add(self, raw, seen=False):
        with self.lock:
            uid = self.uidnext
            self.uidnext += 1
            self.messages[uid] = [raw, seen]
            idlers = list(self.idlers)
        for conn in idlers:
            try:
                conn.sendall(f"* {len(self.messages)} EXISTS\r\n".encode())
            except OSError:
                pass
        return uid

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        f = conn.makefile("rb")
        send = lambda s: conn.sendall(s.encode() if isinstance(s, str) else s)  # noqa: E731
        send("* OK fake ready\r\n")
        try:
            while True:
                line = f.readline()
                if not line:
                    return
                tag, _, rest = line.decode().strip().partition(" ")
                cmd, _, args = rest.partition(" ")
                cmd = cmd.upper()
                if cmd == "CAPABILITY":
                    send("* CAPABILITY IMAP4rev1 IDLE\r\n" + f"{tag} OK done\r\n")
                elif cmd == "LOGIN":
                    if args.split()[-1].strip('"') == self.password:
                        send(f"{tag} OK logged in\r\n")
                    else:
                        send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials\r\n")
                elif cmd == "SELECT":
                    send(f"* {len(self.messages)} EXISTS\r\n* OK [UIDVALIDITY {self.uidvalidity}] ok\r\n"
                         f"{tag} OK [READ-WRITE] done\r\n")
                elif cmd == "STATUS":
                    if self.flood:
                        send("* OK x\r\n" * self.flood)
                    with self.lock:
                        unseen = sum(1 for m in self.messages.values() if not m[1])
                        send(f'* STATUS "INBOX" (UNSEEN {unseen} UIDNEXT {self.uidnext} UIDVALIDITY {self.uidvalidity})\r\n{tag} OK done\r\n')
                elif cmd == "UID":
                    sub, _, a = args.partition(" ")
                    sub = sub.upper()
                    if sub == "SEARCH":
                        with self.lock:
                            uids = [str(u) for u, m in self.messages.items() if not m[1]]
                        send(f"* SEARCH {' '.join(uids)}\r\n{tag} OK done\r\n")
                    elif sub == "FETCH":
                        wanted = [int(x) for x in a.split(" ")[0].split(",")]
                        for seq, uid in enumerate(wanted, 1):
                            raw = self.messages[uid][0]
                            send(f"* {seq} FETCH (UID {uid} BODY[HEADER.FIELDS (SUBJECT FROM DATE)] {{{len(raw)}}}\r\n".encode() + raw + b")\r\n")
                        send(f"{tag} OK done\r\n")
                    elif sub == "STORE":
                        target = a.split(" ")[0]
                        if ":" in target:
                            lo, hi = (int(x) for x in target.split(":"))
                            uids = [u for u in self.messages if lo <= u <= hi]
                            stored = target
                        else:
                            uids = [int(target)]
                            stored = int(target)
                        with self.lock:
                            for uid in uids:
                                self.messages[uid][1] = True
                            self.stored.append(stored)
                        send(f"{tag} OK done\r\n")
                elif cmd == "IDLE":
                    send("+ idling\r\n")
                    with self.lock:
                        self.idlers.append(conn)
                    done = f.readline()
                    with self.lock:
                        self.idlers.remove(conn)
                    if not done:
                        return
                    send(f"{tag} OK idle done\r\n")
                elif cmd == "NOOP":
                    send(f"{tag} OK done\r\n")
                elif cmd == "LOGOUT":
                    send(f"* BYE\r\n{tag} OK bye\r\n")
                    return
                else:
                    send(f"{tag} BAD unknown\r\n")
        except OSError:
            return


def plain_connect(acct, timeout=30):
    return mailcore.BoundedIMAP4(acct["host"], acct["port"], timeout=timeout)


class HeaderTests(unittest.TestCase):
    def test_decodes_encoded_words_and_names(self):
        row = mailcore.parse_header_block(header("=?UTF-8?B?R3LDvMOfZSDwn5GL?=", '"Jane Doe" <jane@example.org>'))
        self.assertEqual(row["subject"], "Grüße 👋")
        self.assertEqual(row["author"], "Jane Doe")
        self.assertGreater(row["date"], 0)

    def test_markup_shaped_subject_stays_text(self):
        evil = '<img src="https://example.invalid/t"><b>x</b>'
        row = mailcore.parse_header_block(header(evil, evil))
        self.assertEqual(row["subject"], evil)

    def test_broken_headers_never_raise(self):
        row = mailcore.parse_header_block(b"\xff\xfe garbage\r\nDate: not a date\r\n\r\n")
        self.assertEqual(row["date"], 0)
        row = mailcore.parse_header_block(b"Subject: " + b"a" * 50000 + b"\r\n\r\n")
        self.assertLessEqual(len(row["subject"]), mailcore.MAX_SUBJECT)


class ProviderTests(unittest.TestCase):
    def test_known_and_microsoft(self):
        self.assertEqual(mailcore.provider_for("a@gmail.com")[1], "imap.gmail.com")
        self.assertEqual(mailcore.provider_for("a@ICLOUD.com")[1], "imap.mail.me.com")
        self.assertEqual(mailcore.provider_for("a@hotmail.de"), "microsoft")
        self.assertEqual(mailcore.provider_for("a@outlook.com"), "microsoft")
        self.assertIsNone(mailcore.provider_for("a@example.org"))

    def test_account_validation(self):
        ok = {"id": "a@h", "user": "a", "host": "imap.example.org", "port": 993, "security": "ssl"}
        self.assertTrue(mailcore.valid_account(ok))
        for bad in [dict(ok, security="plain"), dict(ok, host="evil host;rm"), dict(ok, port=0), dict(ok, port="993")]:
            self.assertFalse(mailcore.valid_account(bad))

    def test_accounts_file_roundtrip_is_private(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            acct = {"id": "a@h", "label": "<b>Mail</b>", "user": "a", "host": "h", "port": 993, "security": "ssl"}
            mailcore.save_accounts([acct, {"id": 5}])
            self.assertEqual(oct(os.stat(mailcore.accounts_path()).st_mode & 0o777), "0o600")
            self.assertEqual([a["id"] for a in mailcore.load_accounts()], ["a@h"])

    def test_reads_thunderbird_imap_accounts(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            prof = os.path.join(home, ".config", "thunderbird", "x.default")
            os.makedirs(prof)
            with open(os.path.join(home, ".config", "thunderbird", "profiles.ini"), "w") as f:
                f.write("[General]\n")
            with open(os.path.join(prof, "prefs.js"), "w") as f:
                f.write(
                'user_pref("mail.server.server2.hostname", "imap.gmail.com");\n'
                'user_pref("mail.server.server2.port", 993);\n'
                'user_pref("mail.server.server2.socketType", 3);\n'
                'user_pref("mail.server.server2.type", "imap");\n'
                'user_pref("mail.server.server2.userName", "me@gmail.com");\n'
                'user_pref("mail.server.server4.hostname", "plain.example");\n'
                'user_pref("mail.server.server4.socketType", 0);\n'
                'user_pref("mail.server.server4.type", "imap");\n'
                    'user_pref("mail.server.server4.userName", "x");\n')
            self.assertEqual(mailcore.thunderbird_accounts(),
                             [{"user": "me@gmail.com", "host": "imap.gmail.com", "port": 993, "security": "ssl"}])


class RunBoundedTests(unittest.TestCase):
    def test_output_and_exit_code(self):
        self.assertEqual(mailcore.run_bounded(["printf", "secret"], 100, 5), (0, b"secret"))

    def test_deadline_covers_a_silent_child(self):
        start = time.monotonic()
        self.assertEqual(mailcore.run_bounded(["sleep", "10"], 100, 0.5), (None, b""))
        self.assertLess(time.monotonic() - start, 3)

    def test_deadline_covers_a_child_that_keeps_its_pipe_open(self):
        start = time.monotonic()
        code, _ = mailcore.run_bounded(["sh", "-c", "printf x; exec sleep 10"], 100, 0.5)
        self.assertIsNone(code)
        self.assertLess(time.monotonic() - start, 3)

    def test_too_much_output_is_refused(self):
        self.assertEqual(mailcore.run_bounded(["yes"], 4096, 5), (None, b""))

    def test_missing_program(self):
        self.assertEqual(mailcore.run_bounded(["/nonexistent/secret-tool"], 10, 1), (None, b""))


class PasswordTests(unittest.TestCase):
    def test_pasted_app_password_is_cleaned(self):
        self.assertEqual(mailcore.normalize_password("\u00a0abcd efgh ijkl mnop\u200b\n", spaces=True), "abcdefghijklmnop")
        # Elsewhere a space inside can be part of the password; only the edges go.
        self.assertEqual(mailcore.normalize_password(" my pass\u00a0", spaces=False), "my pass")
        self.assertEqual(mailcore.normalize_password("abcd-efgh-ijkl-mnop"), "abcd-efgh-ijkl-mnop")

    def test_server_reply_is_printable(self):
        err = imaplib.IMAP4.error(b"[ALERT] Application-specific password required\x1b[31m")
        self.assertEqual(mailcore.server_reply(err), "[ALERT] Application-specific password required [31m")

    def test_non_ascii_password_uses_authenticate_plain(self):
        conn = mock.Mock()
        conn.select.return_value = ("OK", [b"1"])
        mailcore.login(conn, {"user": "me@gmx.de"}, "Pässwört")
        conn.login.assert_not_called()
        mech, answer = conn.authenticate.call_args[0]
        self.assertEqual(mech, "PLAIN")
        self.assertEqual(answer(b""), "\0me@gmx.de\0Pässwört".encode())
        conn2 = mock.Mock()
        conn2.select.return_value = ("OK", [b"1"])
        mailcore.login(conn2, {"user": "me@x"}, "plain")
        conn2.login.assert_called_once_with("me@x", "plain")


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeImap()
        self.server.start()
        self.acct = {"id": "me@fake", "label": "Fake", "user": "me", "host": "127.0.0.1",
                     "port": self.server.port, "security": "ssl"}
        self.out = []
        self.patches = [
            mock.patch.object(mailcore, "connect", plain_connect),
            mock.patch.object(mailcore, "get_password", lambda _id: self.server.password_given),
            mock.patch.object(mailwatch, "emit", self.out.append),
        ]
        self.server.password_given = "secret"
        for p in self.patches:
            p.start()
        mailwatch.stop.clear()

    def tearDown(self):
        mailwatch.stop.set()
        for p in self.patches:
            p.stop()
        self.server.sock.close()

    def wait_for(self, predicate, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def states(self):
        return [o for o in self.out if o["type"] == "state"]

    def test_counts_announces_new_mail_and_marks_read(self):
        self.server.add(header("old read", "a@x"), seen=True)
        self.server.add(header("old unread", "Bob <b@x>"))
        mailwatch.Watcher(self.acct, mailwatch.Board([self.acct])).start()

        self.assertTrue(self.wait_for(lambda: any(s["accounts"][0]["status"] == "ok" for s in self.states())))
        first = [s for s in self.states() if s["accounts"][0]["status"] == "ok"][-1]["accounts"][0]
        self.assertEqual(first["unread"], 1)
        self.assertEqual(first["messages"][0]["subject"], "old unread")
        self.assertFalse([o for o in self.out if o["type"] == "new"], "mail already there is not news")

        time.sleep(0.2)  # let it enter IDLE
        uid = self.server.add(header("<b>Neu</b>", '"Eve" <e@x>'))
        self.assertTrue(self.wait_for(lambda: [o for o in self.out if o["type"] == "new"]))
        news = [o for o in self.out if o["type"] == "new"][0]
        self.assertEqual(news["count"], 1)
        self.assertEqual(news["messages"][0]["subject"], "<b>Neu</b>")
        self.assertEqual(news["messages"][0]["author"], "Eve")

        mailwatch.mark_read({self.acct["id"]: self.acct}, {"cmd": "read", "account": self.acct["id"], "uid": uid, "uidvalidity": 7})
        self.assertIn(uid, self.server.stored)

    def test_mark_all_read_stops_at_the_shown_cutoff(self):
        for i in range(3):
            self.server.add(header(f"m{i}", "a@x"))
        board = mailwatch.Board([self.acct])
        mailwatch.Watcher(self.acct, board).start()
        self.assertTrue(self.wait_for(lambda: any(s["accounts"][0]["upto"] == 3 for s in self.states())))
        shown = [s for s in self.states() if s["accounts"][0]["upto"] == 3][-1]["accounts"][0]
        # Mail arrives (and the watcher may already have seen it) before the
        # user confirms: the command still carries the cutoff that was shown.
        late = self.server.add(header("arrived after the look", "b@x"))
        self.assertTrue(self.wait_for(lambda: any(s["accounts"][0]["upto"] == 4 for s in self.states())))
        mailwatch.mark_read({self.acct["id"]: self.acct},
                            {"cmd": "readall", "account": self.acct["id"],
                             "uidvalidity": shown["uidvalidity"], "upto": shown["upto"]})
        self.assertEqual(self.server.stored, ["1:3"])
        self.assertFalse(self.server.messages[late][1])

    def test_marking_read_reports_the_new_count_itself(self):
        # No watcher here: a server that never mentions flag changes to the
        # idling connection must not leave the old count standing.
        for i in range(3):
            self.server.add(header(f"m{i}", "a@x"))
        board = mailwatch.Board([self.acct])
        accounts = {self.acct["id"]: self.acct}
        command = {"cmd": "read", "account": self.acct["id"], "uid": 2, "uidvalidity": 7}
        mailwatch.mark_read(accounts, command, board)
        last = self.states()[-1]["accounts"][0]
        self.assertEqual((last["status"], last["unread"], last["uidvalidity"], last["upto"]), ("ok", 2, 7, 3))
        self.assertNotIn(2, [m["uid"] for m in last["messages"]])
        self.assertFalse([o for o in self.out if o["type"] == "new"])
        # Nothing written, nothing to report.
        count = len(self.out)
        mailwatch.mark_read(accounts, {**command, "uid": 3, "uidvalidity": 8}, board)
        self.assertEqual(len(self.out), count)

    def test_state_carries_the_mailbox_generation(self):
        for i in range(2):
            self.server.add(header(f"m{i}", "a@x"))
        mailwatch.Watcher(self.acct, mailwatch.Board([self.acct])).start()
        self.assertTrue(self.wait_for(lambda: any(
            (s["accounts"][0]["uidvalidity"], s["accounts"][0]["upto"]) == (7, 2) for s in self.states())))

    def test_nothing_is_marked_in_a_recreated_mailbox(self):
        for i in range(3):
            self.server.add(header(f"m{i}", "a@x"))
        # The panel showed generation 7; the server now has generation 8
        # (mailbox recreated or resynchronized), where UIDs 1..3 are other mail.
        self.server.uidvalidity = 8
        accounts = {self.acct["id"]: self.acct}
        mailwatch.mark_read(accounts, {"cmd": "readall", "account": self.acct["id"], "uidvalidity": 7, "upto": 3})
        mailwatch.mark_read(accounts, {"cmd": "read", "account": self.acct["id"], "uidvalidity": 7, "uid": 2})
        self.assertEqual(self.server.stored, [])
        self.assertFalse(any(m[1] for m in self.server.messages.values()))

    def test_wrong_password_reports_auth(self):
        self.server.password_given = "wrong"
        with mock.patch.object(mailwatch, "AUTH_RETRY", 60):
            mailwatch.Watcher(self.acct, mailwatch.Board([self.acct])).start()
            self.assertTrue(self.wait_for(lambda: any(s["accounts"][0]["status"] == "auth" for s in self.states())))

    def test_huge_literal_is_refused_before_reading(self):
        self.server.add(b"Subject: x\r\n" + b"a" * (mailcore.MAX_LITERAL + 10) + b"\r\n\r\n")
        conn = plain_connect(self.acct)
        mailcore.login(conn, self.acct, "secret")
        with self.assertRaises(imaplib.IMAP4.abort):
            mailcore.fetch_headers(conn, [1])
        conn.shutdown()

    def test_many_small_replies_hit_the_command_budget(self):
        conn = plain_connect(self.acct)
        mailcore.login(conn, self.acct, "secret")
        self.server.flood = mailcore.MAX_REPLY_LINES + 10
        with self.assertRaises(imaplib.IMAP4.abort):
            mailcore.status(conn)
        conn.shutdown()

    def test_budget_resets_for_each_command(self):
        conn = plain_connect(self.acct)
        mailcore.login(conn, self.acct, "secret")
        self.server.flood = mailcore.MAX_REPLY_LINES // 2
        for _ in range(3):  # three commands, each under budget, together over it
            mailcore.status(conn)
            conn.forget()
        conn.logout()

    def test_config_reads_refuse_symlinks_fifos_and_big_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = os.path.join(tmp, "real")
            with open(real, "wb") as f:
                f.write(b"x" * 10)
            link = os.path.join(tmp, "link")
            os.symlink(real, link)
            fifo = os.path.join(tmp, "fifo")
            os.mkfifo(fifo)
            self.assertEqual(mailcore.read_small_file(real, 10), b"x" * 10)
            self.assertIsNone(mailcore.read_small_file(real, 9))
            self.assertIsNone(mailcore.read_small_file(link, 100))
            self.assertIsNone(mailcore.read_small_file(fifo, 100))

    def test_mark_read_rejects_bad_input(self):
        with mock.patch.object(mailcore, "connect") as connect:
            ok = {"account": "me@fake", "uidvalidity": 7}
            for cmd in [{"account": "nope", "uid": 1, "uidvalidity": 7},
                        {**ok, "uid": "1"}, {**ok, "uid": True}, {**ok, "uid": 2**40},
                        {"account": "me@fake", "uid": 1},                     # no generation
                        {"account": "me@fake", "uid": 1, "uidvalidity": 0},
                        {"account": "me@fake", "uid": 1, "uidvalidity": "7"},
                        {**ok, "cmd": "readall"},                             # no cutoff
                        {**ok, "cmd": "readall", "upto": -1}]:
                mailwatch.mark_read({self.acct["id"]: self.acct}, cmd)
            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
