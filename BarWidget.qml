// ThunderView: your inbox in the bar. A plain envelope like the other icons;
// it turns the urgent color (and gives a short bump) while there's unread
// mail, and is only an outline while nothing is watching. The count lives in
// the panel, not the bar.
//
// Two sources, whichever is live:
//  - Thunderbird, while it runs: its ThunderView Bridge extension reports
//    through bridge/host.py into $XDG_RUNTIME_DIR/kushpaffer-thunderview/
//    state.json; clicking a message shows that very message in Thunderbird.
//  - ThunderView's own IMAP watch (bridge/mailwatch.py, a child process of
//    Inbox.qml) for the accounts set up with bridge/accounts.py, so new mail
//    shows up and notifies even with Thunderbird closed.
//
// A left click opens the newest unread subjects; the check on a row marks it
// read. A right click opens (or focuses) Thunderbird, a middle click asks for
// a fresh count.

import QtQuick
import QtQuick.Controls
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

  // The mail state lives in the plugin's service (Inbox.qml), one for all
  // monitors: every bar shows the same, and one watcher is enough. A
  // replacement bar doesn't hand out the service; then this widget keeps its
  // own after a moment.
  readonly property var service: bar && bar.shell && typeof bar.shell.serviceFor === "function"
    ? bar.shell.serviceFor(moduleName) : null
  readonly property var inbox: service || ownInbox.item
  readonly property string bridgeDir: decodeURIComponent(String(Qt.resolvedUrl("bridge")).replace(/^file:\/\//, ""))

  readonly property string source: inbox ? inbox.source : "none"
  readonly property bool live: source !== "none"
  readonly property bool connecting: inbox ? inbox.connecting : false
  readonly property bool tbConnected: inbox ? inbox.tbConnected : false
  readonly property int accountCount: inbox ? inbox.accountCount : 0
  readonly property var imapOk: inbox ? inbox.imapOk : []
  readonly property var problems: inbox ? inbox.problems : []
  readonly property int unreadTotal: inbox ? inbox.unreadTotal : 0
  readonly property int unreadShown: inbox ? inbox.unreadShown : 0
  readonly property bool hasUnread: inbox ? inbox.hasUnread : false
  readonly property var visibleMessages: inbox ? inbox.visibleMessages : []

  property int cursor: -1
  // The message list's tallest: the card's cap (or the screen) minus the
  // hero, captions and spacing around it, but never under two rows.
  readonly property real listCap: Math.max(Style.space(110),
    Math.min(Style.space(560), panel.availableCardHeight > 0 ? panel.availableCardHeight : Style.space(560)) - Style.space(220))
  property int lastShown: 0
  property string lastSource: "none"
  // "Mark all read" takes two separate presses within four seconds, for the
  // same source: the first arms it for armedSource only.
  property bool allArmed: false
  property string armedSource: ""
  property int armedUnread: 0
  property var armedSnapshot: []    // per IMAP account: the generation and UID cutoff shown when armed
  property bool markKeyDown: false  // m held: repeats are not a second press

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

  // "14:32", "Gestern", "Mo." or "28.11.26": as short as the age allows.
  function when(ms) {
    if (!ms) return ""
    const d = new Date(ms), today = new Date(root.inbox ? root.inbox.now : Date.now())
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
    if (root.inbox) root.inbox.markAllRead(root.armedSnapshot)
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
    hoverGate.reset()
    root.allArmed = false
    root.markKeyDown = false
    Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
  }

  Timer {
    id: serviceWait
    interval: 3000
    running: !root.service
  }

  Loader {
    id: ownInbox
    active: !root.service && !serviceWait.running
    source: active ? Qt.resolvedUrl("Inbox.qml") : ""
  }

  PointerMoveGate { id: hoverGate }

  Timer {
    id: disarm
    interval: 4000
    onTriggered: root.allArmed = false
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
      else if (b === Qt.MiddleButton) { if (root.inbox) root.inbox.refresh() }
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
        root.inbox.markRead(root.visibleMessages[root.cursor])
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (t === "o" || t === "O") root.openThunderbird()
        else if (t === "r" || t === "R") { if (root.inbox) root.inbox.refresh() }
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

          // Up to 15 rows: past the cap the list scrolls inside the card
          // instead of running out of it. The cap leaves room for the hero
          // and the captions, also on a short screen.
          ListView {
            id: messageList
            width: parent.width
            height: Math.min(contentHeight, root.listCap)
            spacing: Style.space(4)
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            model: root.visibleMessages
            currentIndex: root.cursor
            highlightFollowsCurrentItem: false
            onCurrentIndexChanged: if (currentIndex >= 0) positionViewAtIndex(currentIndex, ListView.Contain)

            delegate: MessageRow {
              required property var modelData
              required property int index
              width: messageList.width
              message: modelData
              rowIndex: index
            }

            WheelScroll { flickable: messageList; gate: hoverGate }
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
      // Only a real pointer move picks the row: rows scrolling under a
      // resting pointer don't steal the keyboard cursor.
      onPositionChanged: function(mouse) { if (hoverGate.moved(area, mouse)) root.cursor = row.rowIndex }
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
        onClicked: root.inbox.markRead(row.message)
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
