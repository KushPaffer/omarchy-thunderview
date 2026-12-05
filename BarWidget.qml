// ThunderView: your inbox in the bar. A plain envelope like the other icons;
// it turns the urgent color (and gives a short bump) while there's unread
// mail, and is only an outline while nothing is watching. The count lives in
// the panel, not the bar.
//
// Two sources, whichever is live:
//  - Thunderbird, while it runs: its ThunderView Bridge extension reports
//    through bridge/host.py into $XDG_RUNTIME_DIR/kushpaffer-thunderview/
//    state.json; clicking a message shows that very message in Thunderbird.
//  - ThunderView's own IMAP watch (bridge/mailwatch.py, run here as a child
//    process) for the accounts set up with bridge/accounts.py, so new mail
//    shows up and notifies even with Thunderbird closed.
//
// A left click opens the newest unread subjects; the check on a row marks it
// read. A right click opens (or focuses) Thunderbird, a middle click asks for
// a fresh count.

import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Ui
import qs.Commons
import qs.Commons as Commons

Panel {
  id: root
  moduleName: "kushpaffer.thunderview"
  ipcTarget: "kushpaffer.thunderview"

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
  property int cursor: -1
  property int lastShown: 0
  property string lastSource: "none"
  // The last text read from each source; the same text again changes nothing,
  // so the list isn't rebuilt every two seconds.
  property string lastBridgeText: ""
  property string lastWatchLine: ""
  // "Mark all read": the first click arms the button, a second one within
  // four seconds does it. Until the source reports fewer unread (or 30 s
  // pass), the panel already shows everything read.
  // "Mark all read" takes two separate presses within four seconds, for the
  // same source: the first arms it for armedSource only.
  property bool allArmed: false
  property string armedSource: ""
  property int armedUnread: 0
  property var armedSnapshot: []    // per IMAP account: the generation and UID cutoff shown when armed
  property bool markKeyDown: false  // m held: repeats are not a second press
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

  readonly property color fg: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property color dim: Qt.darker(fg, 1.55)
  readonly property color urgent: root.bar ? root.bar.urgent : Commons.Color.urgent
  readonly property string fontFamily: root.bar ? root.bar.fontFamily : Style.font.family

  readonly property string glyphMail: String.fromCodePoint(0xF01EE)
  readonly property string glyphOutline: String.fromCodePoint(0xF01F0)
  readonly property string glyphOff: String.fromCodePoint(0xF13E4)
  readonly property string glyphCheck: String.fromCodePoint(0xF012C)
  readonly property string glyphOpen: String.fromCodePoint(0xF03CC)
  readonly property string glyphAccounts: String.fromCodePoint(0xF1371)
  readonly property string glyphCheckAll: String.fromCodePoint(0xF012D)

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function num(v) { return Commons.I18n.formatNumber(v, 0) }

  // Bump when the count goes up, not when Thunderbird opening or closing just
  // hands over to the other source.
  onUnreadShownChanged: {
    if (root.hasUnread && root.unreadShown > root.lastShown && root.source === root.lastSource) bump.restart()
    root.lastShown = root.hasUnread ? root.unreadShown : 0
    root.lastSource = root.source
  }
  onSourceChanged: {
    root.lastSource = root.source
    root.allArmed = false  // the confirmation was for the other source
  }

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

  // "14:32", "Gestern", "Mo." or "28.11.26": as short as the age allows.
  function when(ms) {
    if (!ms) return ""
    const d = new Date(ms), today = new Date(root.now)
    const loc = Qt.locale(Commons.I18n.formatLocale)
    const day = 86400000
    const midnight = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime()
    if (ms >= midnight) return d.toLocaleTimeString(loc, Locale.ShortFormat)
    if (ms >= midnight - day) return strings.t("yesterday")
    if (ms >= midnight - 6 * day) return d.toLocaleDateString(loc, "ddd")
    return d.toLocaleDateString(loc, Locale.ShortFormat)
  }

  function problemText(a) {
    const key = a.status === "auth" ? "problem.auth" : a.status === "nopassword" ? "problem.nopassword" : "problem.offline"
    return strings.t(key).arg(a.label)
  }

  function openThunderbird() {
    root.close()
    Quickshell.execDetached(["omarchy-launch-or-focus", "thunderbird", "uwsm-app -- thunderbird"])
  }

  function manageAccounts() {
    root.close()
    Quickshell.execDetached(["uwsm-app", "--", "xdg-terminal-exec", "--app-id=org.omarchy.thunderview",
                             "-e", "python3", root.bridgeDir + "/accounts.py"])
  }

  // From Thunderbird: show that message. From IMAP: Thunderbird isn't
  // running, so start it; once it runs, its extension takes over.
  function openMessage(m) {
    if (m.via !== "tb") { root.openThunderbird(); return }
    if (opener.running) return
    root.close()
    opener.command = ["python3", root.bridgeDir + "/host.py", "open", String(m.id)]
    opener.running = true
  }

  function markRead(m) {
    const p = Object.assign({}, root.pendingRead)
    p[m.key] = Date.now()
    root.pendingRead = p
    if (m.via === "tb")
      Quickshell.execDetached(["python3", root.bridgeDir + "/host.py", "read", String(m.id)])
    else if (watcher.running)
      watcher.write(JSON.stringify({ cmd: "read", account: m.account, uid: m.uid, uidvalidity: m.uidvalidity }) + "\n")
  }

  // A positive 32-bit IMAP number, or 0.
  function uid32(v) { return Number.isSafeInteger(v) && v > 0 && v < 4294967296 ? v : 0 }

  function markAllRead() {
    if (!root.live || root.unreadShown === 0) return
    // Arm, or arm again if the source changed or more mail came in since:
    // the confirmation is for what was on screen at the first press.
    if (!root.allArmed || root.armedSource !== root.source || root.unreadTotal > root.armedUnread) {
      root.allArmed = true
      root.armedSource = root.source
      root.armedUnread = root.unreadTotal
      root.armedSnapshot = root.imapOk.filter(function(a) {
        return a.unread > 0 && a.uidvalidity > 0 && a.upto > 0
      }).map(function(a) { return { account: a.id, uidvalidity: a.uidvalidity, upto: a.upto } })
      disarm.restart()
      return
    }
    root.allArmed = false
    root.pendingAll = { source: root.source, at: Date.now(), unread: root.unreadTotal }
    root.now = Date.now()
    if (root.source === "tb") {
      Quickshell.execDetached(["python3", root.bridgeDir + "/host.py", "readall"])
    } else if (watcher.running) {
      root.armedSnapshot.forEach(function(snap) {
        watcher.write(JSON.stringify({ cmd: "readall", account: snap.account,
                                       uidvalidity: snap.uidvalidity, upto: snap.upto }) + "\n")
      })
    }
  }

  function refresh() {
    stateFile.reload()
    accountsFile.reload()
    if (root.tbLive) Quickshell.execDetached(["python3", root.bridgeDir + "/host.py", "refresh"])
  }

  function moveCursor(dy) {
    const n = root.visibleMessages.length
    if (n === 0) return
    root.cursor = root.cursor < 0 ? (dy > 0 ? 0 : n - 1) : Math.max(0, Math.min(n - 1, root.cursor + dy))
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: if (opened) {
    root.cursor = -1
    root.allArmed = false
    root.markKeyDown = false
    Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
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
    id: disarm
    interval: 4000
    onTriggered: root.allArmed = false
  }

  Timer {
    id: restartWatch
    onTriggered: if (root.accountCount > 0 && !watcher.running) watcher.running = true
  }

  // Ask the bridge to show the message, then bring Thunderbird forward.
  Process {
    id: opener
    onExited: function(code) {
      Quickshell.execDetached(["omarchy-launch-or-focus", "thunderbird", "uwsm-app -- thunderbird"])
    }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    slotSize: Style.bar.statusSlot
    text: root.live ? root.glyphMail : root.glyphOutline
    active: root.hasUnread
    activeColor: root.urgent
    tooltipText: ""
    transformOrigin: Item.Center

    onPressed: function(b) {
      if (b === Qt.RightButton) root.openThunderbird()
      else if (b === Qt.MiddleButton) root.refresh()
      else root.toggle()
    }

    SequentialAnimation {
      id: bump
      NumberAnimation { target: button; property: "scale"; to: 1.18; duration: Style.duration(140); easing.type: Easing.OutCubic }
      NumberAnimation { target: button; property: "scale"; to: 1; duration: Style.duration(200); easing.type: Easing.OutCubic }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(380))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(560))

    content: PanelKeyCatcher {
      implicitHeight: column.implicitHeight
      anchors.fill: parent
      onMoveRequested: function(dx, dy) { root.moveCursor(dy) }
      onActivateRequested: {
        if (root.cursor >= 0 && root.cursor < root.visibleMessages.length)
          root.openMessage(root.visibleMessages[root.cursor])
        else
          root.openThunderbird()
      }
      onDeleteRequested: if (root.cursor >= 0 && root.cursor < root.visibleMessages.length)
        root.markRead(root.visibleMessages[root.cursor])
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (t === "o" || t === "O") root.openThunderbird()
        else if (t === "r" || t === "R") root.refresh()
        else if (t === "a" || t === "A") root.manageAccounts()
        else if (t === "m" || t === "M") {
          if (root.markKeyDown) return  // held down: auto-repeat, not a new press
          root.markKeyDown = true
          root.markAllRead()
        }
      }
      Keys.onReleased: function(event) {
        if (event.key === Qt.Key_M && !event.isAutoRepeat) root.markKeyDown = false
      }

      Column {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(12)

        PanelHero {
          id: hero
          width: parent.width
          title: root.live ? (root.unreadShown > 0 ? strings.tn("unread", root.unreadShown).arg(root.num(root.unreadShown))
                                                   : strings.t("allRead"))
               : root.connecting ? strings.t("connecting")
               : root.accountCount > 0 ? strings.t("offline")
               : root.tbConnected ? strings.t("notRunning")
               : strings.t("notConnected")
          meta: root.allArmed ? strings.tn("markAllConfirm", root.unreadShown).arg(root.num(root.unreadShown))
              : root.live ? (root.unreadShown === 0 ? strings.t("allReadDetail")
                             : root.source === "tb" ? strings.t("viaThunderbird") : strings.t("title"))
              : root.accountCount > 0 ? ""
              : strings.t("setupDetail")
          foreground: root.fg
          fontFamily: root.fontFamily
          iconOpacity: root.live ? 1 : 0.5
          iconComponent: Component {
            Text {
              textFormat: Text.PlainText
              text: root.live ? root.glyphMail : root.accountCount > 0 || root.tbConnected ? root.glyphOutline : root.glyphOff
              color: root.hasUnread ? root.urgent : root.fg
              font.family: root.fontFamily
              font.pixelSize: Style.font.display
            }
          }
          trailingControl: Component {
            Row {
              spacing: Style.space(4)
              PanelActionButton {
                visible: root.live && root.unreadShown > 0
                iconText: root.glyphCheckAll
                tooltipText: root.allArmed ? strings.tn("markAllConfirm", root.unreadShown).arg(root.num(root.unreadShown))
                                           : strings.t("markAllRead")
                foreground: root.allArmed ? root.urgent : root.fg
                hoverColor: root.allArmed ? root.urgent : root.fg
                fontFamily: root.fontFamily
                onClicked: root.markAllRead()
              }
              PanelActionButton {
                iconText: root.glyphAccounts
                tooltipText: strings.t("manageAccounts")
                foreground: root.fg
                fontFamily: root.fontFamily
                onClicked: root.manageAccounts()
              }
              PanelActionButton {
                iconText: root.glyphOpen
                tooltipText: strings.t("openThunderbird")
                foreground: root.fg
                fontFamily: root.fontFamily
                onClicked: root.openThunderbird()
              }
            }
          }
        }

        Column {
          visible: root.problems.length > 0
          width: parent.width
          spacing: Style.space(4)
          Repeater {
            model: root.problems
            Caption {
              required property var modelData
              color: modelData.status === "offline" ? root.dim : root.urgent
              text: root.problemText(modelData)
            }
          }
        }

        Column {
          id: list
          visible: root.live && root.visibleMessages.length > 0
          width: parent.width
          spacing: Style.space(4)

          PanelSeparator { foreground: root.fg }

          Repeater {
            model: root.visibleMessages
            MessageRow {
              required property var modelData
              required property int index
              width: list.width
              message: modelData
              rowIndex: index
            }
          }

          Caption {
            visible: root.unreadShown > root.visibleMessages.length
            topPadding: Style.space(4)
            horizontalAlignment: Text.AlignHCenter
            text: strings.tn("more", root.unreadShown - root.visibleMessages.length)
                    .arg(root.num(root.unreadShown - root.visibleMessages.length))
          }
        }

        Caption {
          visible: root.live && root.visibleMessages.length > 0
          text: root.source === "tb" ? strings.t("hint") : strings.t("hintImap")
        }
      }
    }
  }

  component MessageRow: CursorSurface {
    id: row
    property var message: null
    property int rowIndex: 0
    readonly property bool hot: hasCursor || area.containsMouse || check.containsMouse

    hasCursor: root.cursor === rowIndex
    foreground: root.fg
    implicitHeight: texts.implicitHeight + Style.spacing.rowPaddingX

    MouseArea {
      id: area
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: root.cursor = row.rowIndex
      onClicked: root.openMessage(row.message)
    }

    RowLayout {
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(6)
      spacing: Style.space(10)

      Rectangle {
        Layout.alignment: Qt.AlignVCenter
        width: Style.space(7)
        height: width
        radius: width / 2
        color: root.urgent
      }

      ColumnLayout {
        id: texts
        Layout.fillWidth: true
        spacing: Style.space(1)

        RowLayout {
          Layout.fillWidth: true
          spacing: Style.space(8)
          Text {
            Layout.fillWidth: true
            textFormat: Text.PlainText
            text: row.message.author || ""
            color: root.fg
            opacity: 0.7
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            elide: Text.ElideRight
          }
          Text {
            visible: row.message.label !== ""
            textFormat: Text.PlainText
            text: row.message.label
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
          Text {
            textFormat: Text.PlainText
            text: root.when(row.message.date)
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }

        Text {
          Layout.fillWidth: true
          textFormat: Text.PlainText
          text: row.message.subject || strings.t("noSubject")
          color: root.fg
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          font.weight: Font.DemiBold
          elide: Text.ElideRight
        }
      }

      PanelActionButton {
        id: check
        readonly property bool containsMouse: _hot
        Layout.alignment: Qt.AlignVCenter
        opacity: row.hot ? 1 : 0
        iconText: root.glyphCheck
        tooltipText: strings.t("markRead")
        foreground: root.fg
        fontFamily: root.fontFamily
        onClicked: root.markRead(row.message)
      }
    }
  }

  component Caption: Text {
    width: parent ? parent.width : 0
    textFormat: Text.PlainText
    color: root.dim
    font.family: root.fontFamily
    font.pixelSize: Style.font.caption
    wrapMode: Text.WordWrap
  }
}
