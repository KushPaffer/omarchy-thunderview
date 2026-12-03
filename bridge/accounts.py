#!/usr/bin/env python3
"""ThunderView accounts: let the bar watch inboxes while Thunderbird is closed.

    accounts.py            menu: list, add, remove
    accounts.py add        add an account
    accounts.py list       show accounts and whether their password is stored
    accounts.py remove ID  forget an account and its stored password

The password is checked against the server, then kept in the desktop keyring,
never in a file. It must be what the provider allows for mail apps; for most
big providers that's an app password (the assistant says where to make one).
"""

import getpass
import imaplib
import os
import ssl
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mailcore  # noqa: E402

TEXT = {
    "en": {
        "title": "ThunderView accounts",
        "none": "No accounts yet.",
        "menu": "[a] add  [r] remove  [q] quit: ",
        "fromTb": "Thunderbird knows these accounts:",
        "other": "another address",
        "pick": "Pick one [1]: ",
        "address": "Email address: ",
        "microsoft": "Outlook, Hotmail and Live only allow sign-in through Microsoft's own login page (OAuth) since 2024, not with a password. ThunderView doesn't support that yet; Thunderbird does.",
        "unknown": "Unknown provider; please enter the IMAP server (your provider's help pages list it).",
        "host": "IMAP server [{0}]: ",
        "port": "Port [993]: ",
        "user": "User name [{0}]: ",
        "label": "Display name in the panel and notifications, Enter keeps it [{0}]: ",
        "exists": "That account is already set up.",
        "password": "Password for {0}: ",
        "checking": "Checking with {0} …",
        "authFail": "The server refused the password.",
        "serverSaid": "Server reply:",
        "needAppPassword": "This is your normal Google password; Gmail wants an app password here (16 letters) from https://myaccount.google.com/apppasswords",
        "netFail": "Couldn't reach {0}: {1}",
        "retry": "Try again? [Y/n]: ",
        "stored": "Saved. The bar starts watching {0} within a few seconds.",
        "keyringFail": "Couldn't store the password in the keyring (is gnome-keyring running?).",
        "removeWhich": "Remove which? Number: ",
        "removed": "Removed {0}.",
        "passOk": "password stored",
        "passMissing": "no password stored",
        "enter": "Press Enter to close.",
        "hint.google": "Gmail needs an app password: turn on 2-Step Verification, then create one at https://myaccount.google.com/apppasswords",
        "hint.apple": "iCloud needs an app-specific password: https://account.apple.com → Sign-In and Security → App-Specific Passwords. Use your full iCloud address as user name.",
        "hint.yahoo": "Yahoo needs an app password: Account Info → Account Security → Generate app password.",
        "hint.aol": "AOL needs an app password: Account Info → Account Security → Generate app password.",
        "hint.gmx": "GMX: allow IMAP first (Settings → POP3 & IMAP → allow access). With two-factor sign-in, use an app password.",
        "hint.webde": "WEB.DE: allow IMAP first (Settings → POP3/IMAP → allow access). With two-factor sign-in, use an app password.",
        "hint.tonline": "T-Online wants its separate email password from the Customer Center, not your login password.",
        "hint.proton": "Proton works only through Proton Mail Bridge running on this computer; use the password Bridge shows you.",
    },
    "de": {
        "title": "ThunderView-Konten",
        "none": "Noch keine Konten.",
        "menu": "[a] hinzufügen  [r] entfernen  [q] beenden: ",
        "fromTb": "Diese Konten kennt Thunderbird:",
        "other": "andere Adresse",
        "pick": "Auswahl [1]: ",
        "address": "E-Mail-Adresse: ",
        "microsoft": "Outlook, Hotmail und Live lassen seit 2024 keine Anmeldung per Passwort mehr zu, nur über Microsofts eigene Login-Seite (OAuth). Das kann ThunderView noch nicht; Thunderbird schon.",
        "unknown": "Unbekannter Anbieter; bitte den IMAP-Server angeben (steht in der Hilfe deines Anbieters).",
        "host": "IMAP-Server [{0}]: ",
        "port": "Port [993]: ",
        "user": "Benutzername [{0}]: ",
        "label": "Anzeigename in Panel und Benachrichtigungen, Enter übernimmt [{0}]: ",
        "exists": "Dieses Konto ist schon eingerichtet.",
        "password": "Passwort für {0}: ",
        "checking": "Prüfe bei {0} …",
        "authFail": "Der Server hat das Passwort abgelehnt.",
        "serverSaid": "Antwort des Servers:",
        "needAppPassword": "Das ist dein normales Google-Passwort; Gmail will hier ein App-Passwort (16 Buchstaben) von https://myaccount.google.com/apppasswords",
        "netFail": "{0} nicht erreichbar: {1}",
        "retry": "Nochmal versuchen? [J/n]: ",
        "stored": "Gespeichert. Die Leiste beobachtet {0} in ein paar Sekunden.",
        "keyringFail": "Passwort konnte nicht im Schlüsselbund gespeichert werden (läuft gnome-keyring?).",
        "removeWhich": "Welches entfernen? Nummer: ",
        "removed": "{0} entfernt.",
        "passOk": "Passwort gespeichert",
        "passMissing": "kein Passwort gespeichert",
        "enter": "Enter zum Schließen.",
        "hint.google": "Gmail braucht ein App-Passwort: Bestätigung in zwei Schritten einschalten, dann eins anlegen unter https://myaccount.google.com/apppasswords",
        "hint.apple": "iCloud braucht ein app-spezifisches Passwort: https://account.apple.com → Anmeldung und Sicherheit → App-spezifische Passwörter. Als Benutzername die volle iCloud-Adresse.",
        "hint.yahoo": "Yahoo braucht ein App-Passwort: Kontoinformationen → Kontosicherheit → App-Passwort generieren.",
        "hint.aol": "AOL braucht ein App-Passwort: Kontoinformationen → Kontosicherheit → App-Passwort generieren.",
        "hint.gmx": "GMX: erst IMAP erlauben (Einstellungen → POP3 & IMAP → Zugriff erlauben). Mit Zwei-Faktor-Anmeldung ein App-Passwort nehmen.",
        "hint.webde": "WEB.DE: erst IMAP erlauben (Einstellungen → POP3/IMAP → Zugriff erlauben). Mit Zwei-Faktor-Anmeldung ein App-Passwort nehmen.",
        "hint.tonline": "T-Online will das separate E-Mail-Passwort aus dem Kundencenter, nicht das Login-Passwort.",
        "hint.proton": "Proton geht nur über die Proton Mail Bridge auf diesem Rechner; nimm das Passwort, das die Bridge anzeigt.",
    },
}


def language():
    try:
        with open(os.path.expanduser("~/.config/omarchy/language"), encoding="utf-8") as handle:
            code = handle.read().strip()
    except OSError:
        code = os.environ.get("LANG", "en")
    return "de" if code.lower().startswith("de") else "en"


L = TEXT[language()]


def ask(prompt, default=""):
    try:
        answer = input(prompt).strip()
    except EOFError:
        raise SystemExit(1)
    return answer or default


def yes(prompt):
    return ask(prompt, "y").lower()[:1] in ("y", "j")


def describe(acct):
    stored = L["passOk"] if mailcore.get_password(acct["id"]) else L["passMissing"]
    return f'{acct["label"]}  ·  {mailcore.clean(acct["user"], 80)}  ·  {acct["host"]}:{acct["port"]}  ({stored})'


def list_accounts():
    accounts = mailcore.load_accounts()
    if not accounts:
        print(L["none"])
    for i, acct in enumerate(accounts, 1):
        print(f"  {i}. {describe(acct)}")
    return accounts


def check_login(acct, password):
    """None when the server accepts the password, else a message."""
    print(L["checking"].format(acct["host"]))
    try:
        conn = mailcore.connect(acct, timeout=20)
    except (OSError, ssl.SSLError, imaplib.IMAP4.error) as error:
        return L["netFail"].format(acct["host"], error)
    try:
        mailcore.login(conn, acct, password)
        return None
    except imaplib.IMAP4.error as error:
        reply = mailcore.server_reply(error)
        message = L["authFail"] + (f"\n{L['serverSaid']} {reply}" if reply else "")
        if "application-specific password" in reply.lower():
            message += "\n" + L["needAppPassword"]
        return message
    except (OSError, ssl.SSLError) as error:
        return L["netFail"].format(acct["host"], error)
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass


def choose_account():
    existing = {(a["user"], a["host"]) for a in mailcore.load_accounts()}
    known = [a for a in mailcore.thunderbird_accounts() if (a["user"], a["host"]) not in existing]
    if known:
        print(L["fromTb"])
        for i, acct in enumerate(known, 1):
            print(f'  {i}. {mailcore.clean(acct["user"], 80)}  ({mailcore.clean(acct["host"], 80)})')
        print(f"  {len(known) + 1}. {L['other']}")
        pick = ask(L["pick"], "1")
        if pick.isdigit() and 1 <= int(pick) <= len(known):
            acct = dict(known[int(pick) - 1])
            provider = mailcore.provider_for(acct["user"]) if "@" in acct["user"] else None
            label = provider[0] if isinstance(provider, tuple) else acct["host"].split(".")[-2].capitalize()
            hint = provider[4] if isinstance(provider, tuple) else ""
            return acct, label, hint

    address = ask(L["address"])
    if "@" not in address:
        raise SystemExit(1)
    provider = mailcore.provider_for(address)
    if provider == "microsoft":
        print(L["microsoft"])
        raise SystemExit(1)
    if provider:
        label, host, port, security, hint = provider
        return {"user": address, "host": host, "port": port, "security": security}, label, hint
    print(L["unknown"])
    domain = address.rpartition("@")[2]
    host = ask(L["host"].format("imap." + domain), "imap." + domain)
    port = ask(L["port"], "993")
    port = int(port) if port.isdigit() else 993
    user = ask(L["user"].format(address), address)
    return {"user": user, "host": host, "port": port, "security": "ssl" if port == 993 else "starttls"}, domain, ""


def add():
    acct, label, hint = choose_account()
    acct["id"] = f'{acct["user"]}@{acct["host"]}'
    acct["label"] = ask(L["label"].format(label), label)
    if not mailcore.valid_account(acct):
        raise SystemExit(1)
    accounts = mailcore.load_accounts()
    if any(a["id"] == acct["id"] for a in accounts):
        print(L["exists"])
        return
    if len(accounts) >= mailcore.MAX_ACCOUNTS:
        raise SystemExit(1)
    if hint:
        print()
        print(L["hint." + hint])
        print()
    while True:
        password = mailcore.normalize_password(getpass.getpass(L["password"].format(acct["user"])),
                                               spaces=(hint == "google"))
        if not password:
            return
        problem = check_login(acct, password)
        if problem is None:
            break
        print(problem)
        if not yes(L["retry"]):
            return
    if not mailcore.store_password(acct["id"], password):
        print(L["keyringFail"])
        return
    password = None
    accounts.append({k: acct[k] for k in ("id", "label", "user", "host", "port", "security")})
    mailcore.save_accounts(accounts)
    print(L["stored"].format(acct["label"]))


def remove(target=None):
    accounts = list_accounts()
    if not accounts:
        return
    if target is None:
        pick = ask(L["removeWhich"])
        if not pick.isdigit() or not 1 <= int(pick) <= len(accounts):
            return
        target = accounts[int(pick) - 1]["id"]
    keep = [a for a in accounts if a["id"] != target]
    if len(keep) == len(accounts):
        return
    mailcore.clear_password(target)
    mailcore.save_accounts(keep)
    print(L["removed"].format(target))


def menu():
    print(L["title"])
    print()
    while True:
        list_accounts()
        print()
        choice = ask(L["menu"], "q").lower()[:1]
        if choice == "a":
            add()
        elif choice == "r":
            remove()
        else:
            return
        print()


def main(argv):
    try:
        if len(argv) > 1 and argv[1] == "add":
            add()
        elif len(argv) > 1 and argv[1] == "list":
            list_accounts()
        elif len(argv) > 1 and argv[1] == "remove":
            remove(argv[2] if len(argv) > 2 else None)
        else:
            menu()
    except KeyboardInterrupt:
        print()
    if "--pause" in argv:
        try:
            input(L["enter"])
        except (EOFError, KeyboardInterrupt):
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
