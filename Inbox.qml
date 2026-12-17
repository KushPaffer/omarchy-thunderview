// The mail state behind the envelope. The shell runs this once per session as
// the plugin's service, however many bars (monitors) show the widget, so they
// all agree on what is read and only one watcher and one notification exist.
//
// It reads both sources (see BarWidget.qml), runs bridge/mailwatch.py as its
// child, sends the mark-read commands and the new-mail notifications.

import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons as Commons

Item {
  id: root
  visible: false

  readonly property string runtimeDir: Quickshell.env("XDG_RUNTIME_DIR") || ""
  readonly property string statePath: runtimeDir !== "" ? runtimeDir + "/kushpaffer-thunderview/state.json" : ""
  readonly property string accountsPath: (Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")) + "/thunderview/accounts.json"
  readonly property string bridgeDir: decodeURIComponent(String(Qt.resolvedUrl("bridge")).replace(/^file:\/\//, ""))

  // Thunderbird, through the extension.
  property bool tbConnected: false   // the bridge has written at least once
  property bool tbRunning: false
  property int tbUnread: 0
  property var tbMessages: []
  property real tbUpdated: 0

  // ThunderView's own IMAP watch.
  property int accountCount: 0
  property string accountsSignature: ""
  property var imapAccounts: []

  property real now: Date.now()
  // Rows marked read here (key -> when), hidden until the source no longer
  // lists them, or for 30 s if it never confirms.
  property var pendingRead: ({})
  // The last text read from each source; the same text again changes nothing,
  // so the list isn't rebuilt every two seconds.
  property string lastBridgeText: ""
  property string lastWatchLine: ""
  // "Mark all read" was sent: until the source reports fewer unread (or 30 s
  // pass), everything already shows as read.
  property var pendingAll: null

  // The extension reports at least every five minutes; silence for longer
  // means Thunderbird hung or the bridge died without saying so.
  readonly property bool tbLive: tbRunning && (now / 1000 - tbUpdated) < 11 * 60
  readonly property var imapOk: imapAccounts.filter(function(a) { return a.status === "ok" })
  readonly property bool imapLive: imapOk.length > 0
  readonly property string source: tbLive ? "tb" : imapLive ? "imap" : "none"
  readonly property bool live: source !== "none"
  readonly property var problems: imapAccounts.filter(function(a) {
    return a.status === "auth" || a.status === "nopassword" || a.status === "offline"
  })
  readonly property bool connecting: !live && imapAccounts.some(function(a) { return a.status === "connecting" })

  readonly property var allMessages: {
    if (source === "tb")
      return tbMessages.map(function(m) {
        return { key: "tb:" + m.id, via: "tb", id: m.id, subject: m.subject, author: m.author, date: m.date, label: "" }
      })
    if (source !== "imap") return []
    const many = imapOk.length > 1
    let rows = []
    imapOk.forEach(function(a) {
      (a.messages || []).forEach(function(m) {
        rows.push({ key: "imap:" + a.id + ":" + m.uid, via: "imap", account: a.id, uid: m.uid, uidvalidity: a.uidvalidity,
                    subject: m.subject, author: m.author, date: m.date, label: many ? a.label : "" })
      })
    })
    rows.sort(function(x, y) { return y.date - x.date })
    return rows.slice(0, 15)
  }
  readonly property int unreadTotal: source === "tb" ? tbUnread
    : imapOk.reduce(function(sum, a) { return sum + (a.unread || 0) }, 0)
  readonly property bool allPending: pendingAll !== null && pendingAll.source === source && now - pendingAll.at < 30000
  readonly property var visibleMessages: allPending ? [] : allMessages.filter(function(m) {
    const since = root.pendingRead[m.key]
    return !(since && root.now - since < 30000)
  })
  readonly property int unreadShown: allPending ? 0 : Math.max(0, unreadTotal - (allMessages.length - visibleMessages.length))
  readonly property bool hasUnread: live && unreadShown > 0

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function num(v) { return Commons.I18n.formatNumber(v, 0) }

  // Keep a pending row hidden while the fresh list still has it; forget it
  // once the source dropped it (confirmed) or it's old.
  function prunePending(keysNow) {
    const next = ({})
    let changed = false
    for (const key in root.pendingRead) {
      if (keysNow.indexOf(key) !== -1 && Date.now() - root.pendingRead[key] < 30000) next[key] = root.pendingRead[key]
      else changed = true
    }
    if (changed) root.pendingRead = next
  }

  // The source now counts fewer unread than when "mark all read" was sent:
  // it's done, show the real list again.
  function settleAll(src, unread) {
    if (root.pendingAll && root.pendingAll.source === src && unread < root.pendingAll.unread)
      root.pendingAll = null
  }

  function loadBridge(text) {
    if (text === root.lastBridgeText || text.length > 262144) return
    root.lastBridgeText = text
    let s = null
    try { s = JSON.parse(text) } catch (e) { return }
    if (!s || typeof s !== "object" || s.version !== 1) return
    root.tbConnected = true
    root.tbRunning = s.running === true
    root.tbUnread = Number.isInteger(s.unread) ? Math.max(0, s.unread) : 0
    root.tbUpdated = Number(s.updated) || 0
    root.tbMessages = Array.isArray(s.messages) ? s.messages.slice(0, 15).filter(function(m) {
      return m && Number.isSafeInteger(m.id)
    }) : []
    root.now = Date.now()
    root.prunePending(root.tbMessages.map(function(m) { return "tb:" + m.id }))
    root.settleAll("tb", root.tbUnread)
  }

  function loadAccounts(text) {
    let list = []
    if (text.length <= 65536) try {
      const data = JSON.parse(text)
      if (data && Array.isArray(data.accounts)) list = data.accounts
    } catch (e) {}
    const signature = JSON.stringify(list)
    root.accountCount = Math.min(list.length, 10)
    if (signature === root.accountsSignature) return
    root.accountsSignature = signature
    // New or changed accounts: start the watch over with them.
    watcher.running = false
    root.imapAccounts = []
    root.lastWatchLine = ""
    if (root.accountCount > 0) { restartWatch.interval = 500; restartWatch.restart() }
  }

  function onWatchLine(line) {
    // A state line is at most ~100 KB (10 accounts × 15 rows); the same line
    // again (a quiet five-minute check) changes nothing.
    if (line.length > 262144 || line === root.lastWatchLine) return
    let msg = null
    try { msg = JSON.parse(line) } catch (e) { return }
    if (!msg || typeof msg !== "object") return
    if (msg.type === "state" && Array.isArray(msg.accounts)) {
      root.lastWatchLine = line
      root.imapAccounts = msg.accounts.slice(0, 10).filter(function(a) {
        return a && typeof a.id === "string" && typeof a.status === "string"
      }).map(function(a) {
        return { id: a.id, label: String(a.label || ""), status: a.status,
                 unread: Number.isInteger(a.unread) ? Math.max(0, a.unread) : 0,
                 uidvalidity: root.uid32(a.uidvalidity), upto: root.uid32(a.upto),
                 messages: Array.isArray(a.messages) ? a.messages.slice(0, 15).filter(function(m) {
                   return m && Number.isSafeInteger(m.uid)
                 }) : [] }
      })
      let keys = []
      root.imapAccounts.forEach(function(a) {
        a.messages.forEach(function(m) { keys.push("imap:" + a.id + ":" + m.uid) })
      })
      root.prunePending(keys)
      root.settleAll("imap", root.imapAccounts.reduce(function(sum, a) {
        return sum + (a.status === "ok" ? a.unread : 0)
      }, 0))
    } else if (msg.type === "new" && !root.tbLive) {
      root.notifyNew(msg)
    }
  }

  // Notification bodies are markup by spec: escape, so a subject is only text.
  function escapeMarkup(s) {
    return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
  }

  function notifyNew(msg) {
    const rows = Array.isArray(msg.messages) ? msg.messages.slice(0, 3) : []
    const count = Number.isInteger(msg.count) ? Math.max(1, Math.min(msg.count, 999)) : rows.length
    if (rows.length === 0) return
    let summary, body
    if (count === 1) {
      summary = String(rows[0].author || msg.account || "ThunderView")
      body = root.escapeMarkup(rows[0].subject || strings.t("noSubject"))
    } else {
      summary = strings.tn("newMail", count).arg(root.num(count))
      body = rows.map(function(r) {
        return root.escapeMarkup((r.author ? r.author + ": " : "") + (r.subject || strings.t("noSubject")))
      }).join("\n")
    }
    if (root.imapOk.length > 1 && msg.account) summary += " · " + String(msg.account)
    // "--" ends the options: a sender like "-u critical" stays text.
    Quickshell.execDetached(["notify-send", "--app-name=ThunderView", "--icon=mail-unread", "--", summary, body])
  }

  // Hidden at once on every bar; the source confirms a moment later.
  function markRead(m) {
    const p = Object.assign({}, root.pendingRead)
    p[m.key] = Date.now()
    root.pendingRead = p
    if (m.via === "tb")
      Quickshell.execDetached(["python3", root.bridgeDir + "/host.py", "read", String(m.id)])
    else if (watcher.running)
      watcher.write(JSON.stringify({ cmd: "read", account: m.account, uid: m.uid, uidvalidity: m.uidvalidity }) + "\n")
  }

  // snapshot: per IMAP account the generation and UID cutoff that were on
  // screen when the user armed the button.
  function markAllRead(snapshot) {
    root.pendingAll = { source: root.source, at: Date.now(), unread: root.unreadTotal }
    root.now = Date.now()
    if (root.source === "tb") {
      Quickshell.execDetached(["python3", root.bridgeDir + "/host.py", "readall"])
    } else if (watcher.running) {
      snapshot.forEach(function(snap) {
        watcher.write(JSON.stringify({ cmd: "readall", account: snap.account,
                                       uidvalidity: snap.uidvalidity, upto: snap.upto }) + "\n")
      })
    }
  }

  // A positive 32-bit IMAP number, or 0.
  function uid32(v) { return Number.isSafeInteger(v) && v > 0 && v < 4294967296 ? v : 0 }

  function refresh() {
    stateFile.reload()
    accountsFile.reload()
    if (root.tbLive) Quickshell.execDetached(["python3", root.bridgeDir + "/host.py", "refresh"])
  }

  FileView {
    id: stateFile
    path: root.statePath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.loadBridge(text())
    // Gone (logout, tmpfs cleared): whatever was shown is no longer true.
    onLoadFailed: function(error) { root.tbRunning = false }
  }

  FileView {
    id: accountsFile
    path: root.accountsPath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.loadAccounts(text())
    onLoadFailed: function(error) { root.loadAccounts("") }
  }

  // Both files are replaced atomically, which a watch can miss; reading a few
  // hundred bytes every two seconds is the safety net.
  Timer {
    interval: 2000
    running: true
    repeat: true
    onTriggered: {
      root.now = Date.now()
      stateFile.reload()
      accountsFile.reload()
    }
  }

  Process {
    id: watcher
    command: ["python3", root.bridgeDir + "/mailwatch.py"]
    stdinEnabled: true
    stdout: SplitParser { onRead: function(line) { root.onWatchLine(line) } }
    // It only ends on its own after a crash; try again, but calmly.
    onExited: function(code) {
      root.imapAccounts = []
      root.lastWatchLine = ""
      if (root.accountCount > 0) { restartWatch.interval = 30000; restartWatch.restart() }
    }
  }

  Timer {
    id: restartWatch
    onTriggered: if (root.accountCount > 0 && !watcher.running) watcher.running = true
  }
}
