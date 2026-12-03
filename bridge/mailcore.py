"""Shared pieces for ThunderView's own IMAP access: the account list, the
keyring, known providers, connecting, and turning headers into list rows.

Accounts live in $XDG_CONFIG_HOME/thunderview/accounts.json, without
passwords. Passwords live in the desktop keyring (Secret Service, through
secret-tool), under app=thunderview account=<account id>.

Only encrypted connections: implicit TLS (993) or STARTTLS; never plain text.
Only username and password (or the provider's app password): no OAuth, and no
borrowing of Thunderbird's credentials or client ids.
"""

import email.parser
import email.policy
import email.utils
import imaplib
import json
import os
import re
import ssl
import stat
import subprocess

from host import author_name, clean

MAX_SUBJECT = 200
LIST_LIMIT = 15
CONNECT_TIMEOUT = 30
MAX_ACCOUNTS = 10
MAX_CONFIG_BYTES = 64 * 1024
MAX_PREFS_BYTES = 8 * 1024 * 1024
MAX_LITERAL = 64 * 1024      # one IMAP literal; headers we ask for are ~1 KiB
MAX_SECRET = 4096

_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


def config_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "thunderview")


def accounts_path():
    return os.path.join(config_dir(), "accounts.json")


# Domain -> (label, host, port, security, hint key). The hint says where to
# get the password the provider wants for mail apps.
PROVIDERS = {
    "gmail.com": ("Gmail", "imap.gmail.com", 993, "ssl", "google"),
    "googlemail.com": ("Gmail", "imap.gmail.com", 993, "ssl", "google"),
    "icloud.com": ("iCloud", "imap.mail.me.com", 993, "ssl", "apple"),
    "me.com": ("iCloud", "imap.mail.me.com", 993, "ssl", "apple"),
    "mac.com": ("iCloud", "imap.mail.me.com", 993, "ssl", "apple"),
    "yahoo.com": ("Yahoo", "imap.mail.yahoo.com", 993, "ssl", "yahoo"),
    "yahoo.de": ("Yahoo", "imap.mail.yahoo.com", 993, "ssl", "yahoo"),
    "ymail.com": ("Yahoo", "imap.mail.yahoo.com", 993, "ssl", "yahoo"),
    "aol.com": ("AOL", "imap.aol.com", 993, "ssl", "aol"),
    "aol.de": ("AOL", "imap.aol.com", 993, "ssl", "aol"),
    "gmx.de": ("GMX", "imap.gmx.net", 993, "ssl", "gmx"),
    "gmx.net": ("GMX", "imap.gmx.net", 993, "ssl", "gmx"),
    "gmx.at": ("GMX", "imap.gmx.net", 993, "ssl", "gmx"),
    "gmx.ch": ("GMX", "imap.gmx.net", 993, "ssl", "gmx"),
    "web.de": ("WEB.DE", "imap.web.de", 993, "ssl", "webde"),
    "t-online.de": ("T-Online", "secureimap.t-online.de", 993, "ssl", "tonline"),
    "posteo.de": ("Posteo", "posteo.de", 993, "ssl", ""),
    "posteo.net": ("Posteo", "posteo.de", 993, "ssl", ""),
    "mailbox.org": ("mailbox.org", "imap.mailbox.org", 993, "ssl", ""),
    "proton.me": ("Proton", "127.0.0.1", 1143, "starttls", "proton"),
    "protonmail.com": ("Proton", "127.0.0.1", 1143, "starttls", "proton"),
}

# Microsoft turned off passwords for IMAP in 2024; only OAuth works there.
MICROSOFT = re.compile(r"^(outlook|hotmail|live|msn)\.[a-z.]+$")


def provider_for(address):
    domain = address.rpartition("@")[2].lower()
    if MICROSOFT.match(domain):
        return "microsoft"
    return PROVIDERS.get(domain)


def valid_account(acct):
    return (isinstance(acct, dict)
            and isinstance(acct.get("id"), str) and 0 < len(acct["id"]) <= 320
            and isinstance(acct.get("user"), str) and 0 < len(acct["user"]) <= 320
            and isinstance(acct.get("host"), str) and _HOST.match(acct["host"]) is not None
            and isinstance(acct.get("port"), int) and 0 < acct["port"] < 65536
            and acct.get("security") in ("ssl", "starttls"))


def read_small_file(path, limit):
    """A regular file's bytes, at most limit; None for anything else (missing,
    a symlink, a FIFO, too big). Never blocks on a pipe."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        data = os.read(fd, limit + 1)
        return data if len(data) <= limit else None
    except OSError:
        return None
    finally:
        os.close(fd)


def load_accounts():
    raw = read_small_file(accounts_path(), MAX_CONFIG_BYTES)
    try:
        data = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError):
        return []
    items = data.get("accounts") if isinstance(data, dict) else None
    accounts = []
    for acct in items if isinstance(items, list) else []:
        if len(accounts) >= MAX_ACCOUNTS:
            break
        if valid_account(acct):
            acct["label"] = clean(acct.get("label") or acct["host"], 24)
            accounts.append(acct)
    return accounts


def save_accounts(accounts):
    os.makedirs(config_dir(), mode=0o700, exist_ok=True)
    target = accounts_path()
    tmp = f"{target}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "accounts": accounts}, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(tmp, target)


# The keyring: argv only, the password over stdin, never on a command line.

def _secret_attrs(acct_id):
    return ["app", "thunderview", "account", acct_id]


def get_password(acct_id):
    try:
        proc = subprocess.Popen(["secret-tool", "lookup", *_secret_attrs(acct_id)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    try:
        secret = proc.stdout.read(MAX_SECRET + 1)
        proc.stdout.close()
        proc.wait(timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
        proc.wait()
        return None
    if proc.returncode != 0 or not secret or len(secret) > MAX_SECRET:
        return None
    return secret.decode("utf-8", "replace")


def store_password(acct_id, password):
    try:
        result = subprocess.run(["secret-tool", "store", f"--label=ThunderView: {acct_id}", *_secret_attrs(acct_id)],
                                input=password.encode("utf-8"), stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def clear_password(acct_id):
    try:
        subprocess.run(["secret-tool", "clear", *_secret_attrs(acct_id)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


class _Bounded:
    """imaplib reads a server literal ({n}) of any size the server announces;
    refuse big ones before reading, so a broken or hostile server can't fill
    memory. Untagged responses we never ask for pile up in imaplib over a long
    session; forget() drops them."""

    def read(self, size):
        if size > MAX_LITERAL:
            raise self.abort(f"literal of {size} bytes refused")
        return super().read(size)

    def forget(self):
        self.untagged_responses.clear()


class BoundedIMAP4(_Bounded, imaplib.IMAP4):
    pass


class BoundedIMAP4_SSL(_Bounded, imaplib.IMAP4_SSL):
    pass


def connect(acct, timeout=CONNECT_TIMEOUT):
    """Logged-in IMAP connection with INBOX selected; raises on failure."""
    context = ssl.create_default_context()
    if acct["security"] == "ssl":
        conn = BoundedIMAP4_SSL(acct["host"], acct["port"], ssl_context=context, timeout=timeout)
    else:
        conn = BoundedIMAP4(acct["host"], acct["port"], timeout=timeout)
        conn.starttls(ssl_context=context)
    return conn


def login(conn, acct, password):
    if acct["user"].isascii() and password.isascii():
        conn.login(acct["user"], password)
    else:
        # LOGIN is ASCII-only; AUTHENTICATE PLAIN carries UTF-8 (umlauts etc.).
        credentials = f"\0{acct['user']}\0{password}".encode("utf-8")
        conn.authenticate("PLAIN", lambda _challenge: credentials)
    typ, _ = conn.select("INBOX")
    if typ != "OK":
        raise imaplib.IMAP4.error("cannot open INBOX")


_INVISIBLE = re.compile("[\u00a0\u2000-\u200f\u2028-\u202f\u205f-\u2064\u3000\ufeff]")


def normalize_password(password, spaces=False):
    """Undo what copying from a web page adds: invisible and non-breaking
    spaces, and surrounding whitespace. With spaces=True (Google shows app
    passwords as four groups of four), drop the spaces inside too."""
    password = _INVISIBLE.sub(" ", password or "").strip()
    return "".join(password.split()) if spaces else password


def server_reply(error):
    """The server's own words from a failed command, safe to print."""
    text = error.args[0] if error.args else ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return clean(str(text), 300)


def is_auth_error(error):
    text = str(error).lower()
    return any(word in text for word in ("authenticationfailed", "authentication failed", "invalid credentials",
                                         "login failed", "auth", "password", "web login required"))


# Reading the inbox: the unread count, and the newest few unread headers.

_UID = re.compile(rb"UID (\d+)")
_STATUS = re.compile(rb"\((.*)\)")
SEARCH_WINDOW = 5000  # look for the newest unread among the last N UIDs only


def status(conn):
    typ, data = conn.status("INBOX", "(UNSEEN UIDNEXT)")
    if typ != "OK" or not data or not data[0]:
        raise imaplib.IMAP4.error("STATUS failed")
    match = _STATUS.search(data[0])
    fields = match.group(1).split() if match else []
    values = dict(zip(fields[::2], fields[1::2]))
    return int(values.get(b"UNSEEN", 0)), int(values.get(b"UIDNEXT", 0))


def newest_unseen_uids(conn, uidnext, limit=LIST_LIMIT):
    low = max(1, uidnext - SEARCH_WINDOW)
    typ, data = conn.uid("SEARCH", None, "UNSEEN", f"UID {low}:*")
    if typ != "OK":
        return []
    uids = sorted({int(x) for x in (data[0] or b"").split() if x.isdigit()})
    return uids[-limit:]


_parser = email.parser.BytesHeaderParser(policy=email.policy.default)


def parse_header_block(raw):
    """Subject, sender name and date (ms) from raw header bytes; never raises."""
    try:
        msg = _parser.parsebytes(raw[:16384])
        subject = str(msg.get("subject", "") or "")
        sender = str(msg.get("from", "") or "")
        date = msg.get("date")
        stamp = int(email.utils.parsedate_to_datetime(str(date)).timestamp() * 1000) if date else 0
    except Exception:  # noqa: BLE001 - a broken header just shows less
        subject, sender, stamp = "", "", 0
    name, addr = email.utils.parseaddr(sender)
    return {
        "subject": clean(subject, MAX_SUBJECT),
        "author": author_name(name or addr or sender),
        "date": max(0, stamp),
    }


def fetch_headers(conn, uids):
    if not uids:
        return []
    typ, data = conn.uid("FETCH", ",".join(str(u) for u in uids),
                         "(UID BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)]<0.8192>)")
    if typ != "OK":
        return []
    rows = []
    for part in data or []:
        if not isinstance(part, tuple) or len(part) < 2:
            continue
        match = _UID.search(part[0])
        if not match:
            continue
        row = parse_header_block(part[1])
        row["uid"] = int(match.group(1))
        rows.append(row)
    rows.sort(key=lambda r: r["date"], reverse=True)
    return rows[:LIST_LIMIT]


def mark_seen(conn, uid):
    typ, _ = conn.uid("STORE", str(int(uid)), "+FLAGS.SILENT", r"(\Seen)")
    return typ == "OK"


_PREF = re.compile(r'user_pref\("mail\.server\.(server\d+)\.(type|hostname|port|socketType|userName)",\s*"?([^")]*)"?\);')


def thunderbird_accounts():
    """IMAP accounts Thunderbird knows, to offer during setup (no passwords)."""
    roots = [os.path.expanduser("~/.config/thunderbird"), os.path.expanduser("~/.thunderbird")]
    found = []
    for root in roots:
        ini = os.path.join(root, "profiles.ini")
        if not os.path.isfile(ini):
            continue
        for entry in os.listdir(root):
            prefs = os.path.join(root, entry, "prefs.js")
            if not os.path.isfile(prefs):
                continue
            raw = read_small_file(prefs, MAX_PREFS_BYTES)
            if raw is None:
                continue
            servers = {}
            for line in raw.decode("utf-8", "replace").splitlines():
                m = _PREF.match(line)
                if m and (m.group(1) in servers or len(servers) < 64):
                    servers.setdefault(m.group(1), {})[m.group(2)] = m.group(3)[:320]
            for server in servers.values():
                if server.get("type") != "imap" or not server.get("hostname") or not server.get("userName"):
                    continue
                socket_type = server.get("socketType", "3")
                if socket_type not in ("2", "3"):
                    continue  # plain-text servers aren't offered
                port = int(server["port"]) if server.get("port", "").isdigit() else (993 if socket_type == "3" else 143)
                found.append({"user": server["userName"], "host": server["hostname"], "port": port,
                              "security": "ssl" if socket_type == "3" else "starttls"})
    unique = {}
    for acct in found:
        unique.setdefault((acct["user"], acct["host"]), acct)
    return list(unique.values())
