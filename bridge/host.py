#!/usr/bin/env python3
"""Bridge between Thunderbird and the Omarchy bar.

Thunderbird starts this script through native messaging when the
ThunderView Bridge extension loads, and keeps its stdin open for as long as it runs.
The extension sends the unread inbox state; the script cleans it and writes
it to $XDG_RUNTIME_DIR/kushpaffer-thunderview/state.json, which the bar widget
reads. When Thunderbird quits, stdin closes and the state says so.

The bar talks back through a Unix socket next to the state file, by running
this same script as a client:

    host.py open <message-id>     show that message in Thunderbird
    host.py read <message-id>     mark it read
    host.py readall               mark everything in the inboxes read
    host.py refresh               ask for a fresh count

Everything that crosses either boundary is treated as untrusted: sizes are
capped, strings are stripped of control and bidi characters and cut short,
and ids must be plain integers. Nothing is ever passed to a shell.
"""

import json
import os
import re
import socket
import struct
import sys
import threading
import time

MAX_NATIVE_MESSAGE = 1 << 20  # 1 MiB from Thunderbird is already far too much.
MAX_COMMAND = 256
MAX_MESSAGES = 15
MAX_SUBJECT = 200
MAX_AUTHOR = 80
MAX_ID = 2**53 - 1
COMMANDS = ("open", "read", "readall", "refresh")

# C0/C1 controls, zero-width and bidi overrides: none belong in a one-line label.
_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f​-‏ -‮⁠-⁩﻿]")
_ADDRESS = re.compile(r'^\s*"?(?P<name>[^"<]*?)"?\s*<(?P<addr>[^<>]*)>\s*$')


def runtime_dir():
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(base, "kushpaffer-thunderview")


def state_path():
    return os.path.join(runtime_dir(), "state.json")


def socket_path():
    return os.path.join(runtime_dir(), "ctl.sock")


def clean(value, limit):
    if not isinstance(value, str):
        return ""
    value = " ".join(_UNSAFE.sub(" ", value[: limit * 4]).split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def author_name(raw):
    """'"Jane Doe" <jane@example.org>' -> 'Jane Doe'; a bare address stays."""
    raw = clean(raw, 320)
    match = _ADDRESS.match(raw)
    if match:
        raw = match.group("name").strip() or match.group("addr").strip()
    return clean(raw, MAX_AUTHOR)


def valid_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID


def sanitize_state(payload, now=None):
    """Turns whatever the extension sent into the bar's state, or None."""
    if not isinstance(payload, dict) or payload.get("type") != "state":
        return None
    now = time.time() if now is None else now
    unread = payload.get("unread")
    unread = unread if isinstance(unread, int) and not isinstance(unread, bool) else 0
    messages = []
    raw_messages = payload.get("messages")
    for item in raw_messages[:MAX_MESSAGES] if isinstance(raw_messages, list) else []:
        if not isinstance(item, dict) or not valid_id(item.get("id")):
            continue
        date = item.get("date")
        date = int(date) if isinstance(date, (int, float)) and not isinstance(date, bool) else 0
        # Milliseconds, from 1970 to a day ahead of now (clock skew).
        date = date if 0 < date <= (now + 86400) * 1000 else 0
        messages.append({
            "id": item["id"],
            "subject": clean(item.get("subject"), MAX_SUBJECT),
            "author": author_name(item.get("author")),
            "date": date,
        })
    return {
        "version": 1,
        "running": True,
        "unread": max(0, min(unread, 999999)),
        "messages": messages,
        "updated": int(now),
        "pid": os.getpid(),
    }


def parse_command(data):
    """One JSON object from the bar: {"cmd": "open"|"read", "id": n} or {"cmd": "readall"|"refresh"}."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_COMMAND:
        return None
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(obj, dict) or obj.get("cmd") not in COMMANDS:
        return None
    if obj["cmd"] in ("refresh", "readall"):
        return {"cmd": obj["cmd"]}
    return {"cmd": obj["cmd"], "id": obj["id"]} if valid_id(obj.get("id")) else None


def write_state(state):
    directory = runtime_dir()
    os.makedirs(directory, mode=0o700, exist_ok=True)
    target = state_path()
    tmp = f"{target}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)
    os.replace(tmp, target)


def offline_state():
    return {"version": 1, "running": False, "unread": 0, "messages": [],
            "updated": int(time.time()), "pid": 0}


class Host:
    def __init__(self, stdin, stdout):
        self.stdin = stdin
        self.stdout = stdout
        self.lock = threading.Lock()
        self.server = None

    def read_message(self):
        header = self.stdin.read(4)
        if len(header) < 4:
            return None
        (length,) = struct.unpack("=I", header)
        if length > MAX_NATIVE_MESSAGE:
            raise ValueError("message too large")
        body = self.stdin.read(length)
        if len(body) < length:
            return None
        return json.loads(body.decode("utf-8"))

    def send(self, obj):
        data = json.dumps(obj).encode("utf-8")
        with self.lock:
            self.stdout.write(struct.pack("=I", len(data)) + data)
            self.stdout.flush()

    def serve_commands(self):
        path = socket_path()
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        os.chmod(path, 0o600)
        server.listen(4)
        self.server = server
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(1.0)
                try:
                    command = parse_command(conn.recv(MAX_COMMAND + 1))
                    if command:
                        self.send(command)
                    conn.sendall(b"ok\n" if command else b"bad\n")
                except OSError:
                    pass

    def run(self):
        os.umask(0o077)
        os.makedirs(runtime_dir(), mode=0o700, exist_ok=True)
        threading.Thread(target=self.serve_commands, daemon=True).start()
        try:
            while True:
                message = self.read_message()
                if message is None:
                    break
                state = sanitize_state(message)
                if state is not None:
                    write_state(state)
        except (ValueError, OSError) as error:
            print(f"kushpaffer-thunderview: {error}", file=sys.stderr)
        finally:
            write_state(offline_state())
            if self.server:
                self.server.close()
            try:
                os.unlink(socket_path())
            except FileNotFoundError:
                pass


def client(argv):
    if not argv or argv[0] not in COMMANDS:
        print("usage: host.py open|read <id> | readall | refresh", file=sys.stderr)
        return 64
    command = {"cmd": argv[0]}
    if argv[0] not in ("refresh", "readall"):
        try:
            command["id"] = int(argv[1])
        except (IndexError, ValueError):
            return 64
        if not valid_id(command["id"]):
            return 64
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(2.0)
            conn.connect(socket_path())
            conn.sendall(json.dumps(command).encode("utf-8"))
            return 0 if conn.recv(16).startswith(b"ok") else 65
    except OSError:
        return 2  # Thunderbird (or the extension) isn't running.


def main(argv):
    # Thunderbird starts a host with the manifest path and the extension id.
    if len(argv) > 1 and argv[1] in COMMANDS:
        return client(argv[1:])
    Host(sys.stdin.buffer, sys.stdout.buffer).run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
