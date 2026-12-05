#!/usr/bin/env python3
"""ThunderView's own watch on the inboxes, for when Thunderbird is closed.

The bar widget runs this as a child process. One thread per account keeps an
IMAP connection open and waits with IDLE, so the server says when something
changes; servers without IDLE are asked every two minutes. Headers are read
with BODY.PEEK, so watching never marks anything read.

stdout, one JSON object per line:
  {"type":"state","accounts":[{"id","label","status","unread","messages":[...]}]}
  {"type":"new","account":label,"count":n,"messages":[up to 3 rows]}
status is ok, connecting, offline, auth (wrong password) or nopassword.

stdin, one JSON object per line (at most 512 bytes):
  {"cmd":"read","account":"<id>","uid":n}   mark that message read
  {"cmd":"readall","account":"<id>"}        mark all read, up to the last look
Both only write if the INBOX still has the UIDVALIDITY of the last look.

The process ends when stdin closes, i.e. when the widget goes away.
"""

import imaplib
import json
import queue
import ssl
import sys
import threading
import time

import mailcore

IDLE_SECONDS = 5 * 60   # renew IDLE often, so a connection dead after suspend is noticed
POLL_SECONDS = 120      # for servers without IDLE
AUTH_RETRY = 30 * 60    # a wrong password won't fix itself quickly
BACKOFF_MAX = 5 * 60
CHANGE_EVENTS = {"EXISTS", "EXPUNGE", "FETCH", "RECENT"}

out_lock = threading.Lock()
stop = threading.Event()
# Per account, (UIDVALIDITY, highest UID) from the last refresh: "mark all
# read" stops at that UID, so mail that came in since stays unread, and any
# marking only happens if the mailbox still has that UIDVALIDITY.
last_seen = {}
last_seen_lock = threading.Lock()


def emit(obj):
    line = json.dumps(obj, ensure_ascii=False)
    with out_lock:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, ValueError):
            stop.set()


class Watcher(threading.Thread):
    def __init__(self, acct, board):
        super().__init__(daemon=True)
        self.acct = acct
        self.board = board
        self.seen_max = None  # highest unread UID already announced
        self.uidvalidity = None

    def publish(self, status, unread=None, messages=None):
        self.board.update(self.acct, status, unread, messages)

    def refresh(self, conn):
        unread, uidnext, uidvalidity = mailcore.status(conn)
        if uidvalidity != self.uidvalidity:
            # A new mailbox generation: old UIDs mean nothing now, so treat
            # it like the first look instead of announcing everything.
            self.uidvalidity = uidvalidity
            self.seen_max = None
        uids = mailcore.newest_unseen_uids(conn, uidnext) if unread else []
        rows = mailcore.fetch_headers(conn, uids)
        # Whatever was there at the first look is old news; after that, an
        # unread UID above everything seen so far is new mail.
        if self.seen_max is not None:
            fresh = [r for r in rows if r["uid"] > self.seen_max]
            if fresh:
                emit({"type": "new", "account": self.acct["label"], "count": len(fresh), "messages": fresh[:3]})
        self.seen_max = max([self.seen_max or 0, uidnext - 1] + uids)
        with last_seen_lock:
            if uidvalidity:
                last_seen[self.acct["id"]] = (uidvalidity, max(0, uidnext - 1))
            else:
                last_seen.pop(self.acct["id"], None)  # can't check the generation: don't write
        self.publish("ok", unread, rows)

    def wait_for_change(self, conn):
        if "IDLE" in conn.capabilities and hasattr(conn, "idle"):
            with conn.idle(duration=IDLE_SECONDS) as idler:
                for typ, _ in idler:
                    if stop.is_set():
                        break
                    if str(typ).upper() in CHANGE_EVENTS:
                        break
        else:
            stop.wait(POLL_SECONDS)
            conn.noop()

    def run(self):
        backoff = 5
        while not stop.is_set():
            password = mailcore.get_password(self.acct["id"])
            if not password:
                self.publish("nopassword")
                stop.wait(AUTH_RETRY)
                continue
            conn = None
            phase = "connect"
            try:
                self.publish("connecting")
                conn = mailcore.connect(self.acct)
                phase = "login"
                mailcore.login(conn, self.acct, password)
                phase = "watch"
                backoff = 5
                while not stop.is_set():
                    self.refresh(conn)
                    self.wait_for_change(conn)
                    if hasattr(conn, "forget"):
                        conn.forget()
            except imaplib.IMAP4.error as error:
                if phase == "login" and mailcore.is_auth_error(error):
                    self.publish("auth")
                    stop.wait(AUTH_RETRY)
                    continue
                self.publish("offline")
            except (OSError, ssl.SSLError, EOFError, ValueError):
                self.publish("offline")
            finally:
                password = None
                if conn is not None:
                    try:
                        conn.logout()
                    except Exception:  # noqa: BLE001 - it's going away either way
                        pass
            stop.wait(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)


class Board:
    """The combined state of all accounts, emitted whenever one changes."""

    def __init__(self, accounts):
        self.lock = threading.Lock()
        self.state = {a["id"]: {"id": a["id"], "label": a["label"], "status": "connecting",
                                "unread": 0, "messages": []} for a in accounts}
        self.order = [a["id"] for a in accounts]

    def update(self, acct, status, unread, messages):
        with self.lock:
            entry = self.state[acct["id"]]
            entry["status"] = status
            if unread is not None:
                entry["unread"] = unread
                entry["messages"] = messages or []
            snapshot = [dict(self.state[i]) for i in self.order]
        emit({"type": "state", "accounts": snapshot})


def mark_read(accounts, command):
    acct = accounts.get(command.get("account"))
    if not acct:
        return
    with last_seen_lock:
        uidvalidity, upto = last_seen.get(acct["id"], (0, 0))
    if not uidvalidity:
        return
    if command.get("cmd") == "readall":
        uid = upto
        if not 0 < uid < 2**32:
            return
    else:
        uid = command.get("uid")
        if not isinstance(uid, int) or isinstance(uid, bool) or not 0 < uid < 2**32:
            return
    password = mailcore.get_password(acct["id"])
    if not password:
        return
    conn = None
    try:
        conn = mailcore.connect(acct, timeout=20)
        mailcore.login(conn, acct, password)
        if command.get("cmd") == "readall":
            mailcore.mark_all_seen(conn, uid, uidvalidity)
        else:
            mailcore.mark_seen(conn, uid, uidvalidity)
    except (imaplib.IMAP4.error, OSError, ssl.SSLError, EOFError):
        pass
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass


def command_worker(accounts, jobs):
    while not stop.is_set():
        command = jobs.get()
        if command is None:
            return
        mark_read(accounts, command)


def main():
    accounts = mailcore.load_accounts()
    if not accounts:
        emit({"type": "state", "accounts": []})
        return 0
    board = Board(accounts)
    for acct in accounts:
        Watcher(acct, board).start()
    jobs = queue.Queue(maxsize=32)
    threading.Thread(target=command_worker, args=({a["id"]: a for a in accounts}, jobs), daemon=True).start()

    for line in sys.stdin.buffer:
        if len(line) > 512:
            continue
        try:
            command = json.loads(line)
        except ValueError:
            continue
        if isinstance(command, dict) and command.get("cmd") in ("read", "readall"):
            try:
                jobs.put_nowait(command)
            except queue.Full:
                pass
    stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
