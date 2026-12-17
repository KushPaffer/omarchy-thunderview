# ThunderView

Your inbox in the Omarchy bar, with Thunderbird open or closed.

![The panel with Thunderbird running (sample messages)](preview.png)

## Install

```sh
omarchy plugin add https://github.com/KushPaffer/omarchy-thunderview --enable
```

Then set it up one or both ways (details under [Setup](#setup)):

- **Watch your accounts directly**, also with Thunderbird closed: click the envelope, then the accounts button, and add an account.
- **Thunderbird extension**, to open a message straight from the panel: run `~/.config/omarchy/plugins/kushpaffer.thunderview/bridge/install.sh`, restart Thunderbird, and allow *ThunderView Bridge*.

- **Bar:** an envelope like the other icons. It turns the urgent color, with a short bump, while there's unread mail, and is only an outline while nothing is watching.
- **Left click:** the newest unread messages (sender, time, subject). The check on a row marks it read; the double check at the top marks everything in the inbox read (click it twice: the first click arms it for four seconds, for what was shown at that moment; if more mail comes in, it asks again).
- **Right click:** opens Thunderbird, or focuses it if it's already open.
- **Middle click:** asks for a fresh count.
- **Notifications:** a desktop notification for new mail while Thunderbird is closed (while it runs, Thunderbird notifies itself, so nothing comes twice).
- **Keyboard in the panel:** ↑/↓ choose, Enter opens, Delete marks read, `m` marks all read (press twice; holding the key counts once), `a` accounts, `o` opens Thunderbird, `r` refreshes.

## Requirements

Python 3 (3.14+ for IMAP IDLE; older versions check every two minutes instead), `secret-tool` from libsecret with a running keyring (gnome-keyring on Omarchy), and `zip` for installing the Thunderbird extension. No other packages.

## Two sources

**Thunderbird, while it runs.** A small Thunderbird extension reports the unread messages in your inboxes. Clicking a message shows that very message in Thunderbird.

**ThunderView's own watch, for when Thunderbird is closed.** For the accounts you add, ThunderView keeps one IMAP connection per account open and waits with IDLE, so the server says when mail arrives. It only reads sender, subject and date (with `BODY.PEEK`, so nothing gets marked read by watching), and needs about 25–30 MB of RAM (one Python process for all accounts). Clicking a message then starts Thunderbird.

Use either or both.

## Setup

### Accounts (works with Thunderbird closed)

Click the accounts button in the panel (or run `python3 bridge/accounts.py`). The assistant offers the IMAP accounts Thunderbird already knows, or takes an address; checks the password against the server; and stores it in the desktop keyring (Secret Service via `secret-tool`). The account list in `~/.config/thunderview/accounts.json` holds no passwords.

Use the password your provider allows for mail apps:

| Provider | Password |
|---|---|
| Gmail | app password (needs 2-Step Verification): https://myaccount.google.com/apppasswords |
| iCloud | app-specific password: account.apple.com → Sign-In and Security |
| Yahoo, AOL | app password: Account Security → Generate app password |
| GMX, WEB.DE | your password, after allowing IMAP in the mail settings (app password with two-factor sign-in) |
| T-Online | the separate email password from the Customer Center |
| Posteo, mailbox.org, most others | your password |
| Proton | the password Proton Mail Bridge shows |
| Outlook, Hotmail, Live | not supported: Microsoft only allows OAuth sign-in for IMAP since 2024 |

ThunderView only uses the credentials you give it. It never reads Thunderbird's saved passwords or sign-in tokens, and it never uses anyone else's OAuth client. Connections are always encrypted (TLS on 993 or STARTTLS).

### Thunderbird extension (optional, for opening a message directly)

```bash
~/.config/omarchy/plugins/kushpaffer.thunderview/bridge/install.sh
```

Then restart Thunderbird and allow **ThunderView Bridge**. If it doesn't ask, enable it under *Add-ons and Themes → Extensions*. `install.sh --uninstall` removes it again.

## How it fits together

```
Thunderbird ─ ThunderView Bridge ─(native messaging)─ bridge/host.py ─ $XDG_RUNTIME_DIR/kushpaffer-thunderview/state.json ─┐
IMAP servers ─(TLS, IDLE)─ bridge/mailwatch.py (child process of Inbox.qml) ─ JSON lines on stdout ───────────────────────┤
                                  BarWidget.qml (one per monitor) ◄─ Inbox.qml (one service for all monitors) ◄────────────┘
```

## What it runs

- **The service** (`Inbox.qml`, one per session however many monitors show the widget) reads `$XDG_RUNTIME_DIR/kushpaffer-thunderview/state.json` and `~/.config/thunderview/accounts.json` every 2 seconds (and on change), and keeps `bridge/mailwatch.py` running as its child while at least one account is set up. Clicks run `bridge/host.py open|read <id>|readall|refresh`, `notify-send` and `omarchy-launch-or-focus thunderbird`, all with argv, never through a shell. Mark-read for IMAP accounts goes to the watcher's stdin as one JSON line (at most 512 bytes) carrying the account, the mailbox's `uidvalidity` and the UID (or the `upto` cutoff) from the snapshot the panel showed.
- **mailwatch.py** keeps one TLS connection per account (at most 10) and waits with IDLE, renewed every 5 minutes; without IDLE it checks every 2 minutes. Each check is STATUS, a UID SEARCH over the newest 5000 UIDs, and a FETCH of the newest 15 unread headers (subject, from, date; at most 8 KiB each, with `BODY.PEEK`). Server literals over 64 KiB are refused before reading, and everything the server sends for one command is capped at 1 MiB / 10,000 lines. After a mark-read it looks once more on that same connection, so the new count shows at once. "Mark all read" is one `UID STORE 1:<cutoff> +FLAGS.SILENT (\Seen)` on a short second connection. The cutoff and the mailbox's UIDVALIDITY come from the state the panel showed when you armed the button, so mail that arrived after that stays unread. Before any STORE (also for a single message) it selects the INBOX again and compares its UIDVALIDITY with the one shown; if the mailbox was recreated in between, nothing is marked. Reconnects back off from 5 seconds to 5 minutes; a refused password waits 30 minutes. About 25–30 MB of RAM.
- **The Thunderbird extension** (only if you install it) reads the inbox folders' unread count and the newest 15 unread headers (scanning at most 400), on mail events and every 5 minutes, and sends them to `host.py` over native messaging. It never reads message bodies. `host.py` caps each message at 1 MiB, cleans and shortens every string, and accepts only `open` and `read` with a numeric id, `readall`, and `refresh` over a 0600 Unix socket. For `readall` the extension marks the inbox folders' unread messages read, at most 5000 per click, one run at a time; a message list it stops early (or after an error) is closed again.
- Nothing is sent anywhere except to your own mail servers, and nothing outside `~/.config/thunderview/`, the keyring entries `app=thunderview`, and (with the extension) `~/.mozilla/native-messaging-hosts/kushpaffer_thunderview.json` plus the extension file in your Thunderbird profile is changed.

## Remove

```sh
~/.config/omarchy/plugins/kushpaffer.thunderview/bridge/install.sh --uninstall   # if you installed the extension
python3 ~/.config/omarchy/plugins/kushpaffer.thunderview/bridge/accounts.py      # [r] to remove each account and its stored password
omarchy plugin remove kushpaffer.thunderview
rm -rf ~/.config/thunderview
```

## Tests

```bash
python3 -m unittest discover -s tests
```

The IMAP tests run against a small fake server on localhost.
