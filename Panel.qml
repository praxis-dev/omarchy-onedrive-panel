import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Panel {
  id: root
  moduleName: "praxis-dev.onedrive-panel"
  ipcTarget: "praxis-dev.onedrive-panel"
  manageIpc: false

  readonly property Item panelFlick: panel.loadedContent ? panel.loadedContent.panelFlick : null
  readonly property Item activityColumn: panel.loadedContent ? panel.loadedContent.activityColumn : null

  // Keyboard cursor over one flat list: the sign-in row when signed out,
  // otherwise the switch, the two actions, then each activity row.
  property bool cursorActive: false
  property int cursorIndex: 0
  readonly property int fixedTargets: onedrive.authenticated ? 3 : 1
  readonly property int targetCount: onedrive.authenticated ? 3 + onedrive.activity.length : 1

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property bool problem: onedrive.syncState === "error"
  readonly property bool showProgress: onedrive.authenticated && onedrive.active && onedrive.syncState === "syncing"
  readonly property real fraction: Model.syncFraction(onedrive.progress)
  readonly property var activeStep: {
    for (var i = 0; i < onedrive.steps.length; i++) if (onedrive.steps[i].state === "active") return onedrive.steps[i]
    return null
  }

  function clock(ts) {
    return new Date(ts * 1000).toLocaleTimeString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }
  readonly property string stateText: strings.t("state." + onedrive.syncState)
  readonly property string stateNote: onedrive.syncState === "offline" || onedrive.syncState === "reconnecting" ? strings.t("note." + onedrive.syncState) : ""
  readonly property string lastSyncText: onedrive.lastSyncTs > 0
    ? strings.t("lastSync").arg(Model.relativeTime(onedrive.lastSyncTs, onedrive.nowTs, strings.t, Commons.I18n.formatNumber))
    : strings.t("neverSynced")

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function hasCursorAt(index) { return cursorActive && cursorIndex === index }

  function setCursor(index) {
    cursorActive = true
    cursorIndex = Math.max(0, Math.min(targetCount - 1, index))
    scrollCursorIntoView()
  }

  function moveCursor(dy) {
    if (!cursorActive) { setCursor(cursorIndex); return }
    if (dy !== 0) setCursor(cursorIndex + dy)
  }

  function activateCursor() {
    if (!onedrive.authenticated) { onedrive.login(); return }
    if (cursorIndex === 0) onedrive.toggleActive()
    else if (cursorIndex === 1) onedrive.syncNow()
    else if (cursorIndex === 2) openFolder()
    else openItem(onedrive.activity[cursorIndex - fixedTargets])
  }

  // The open panel holds keyboard focus, and a window that opens without
  // focus stays hidden behind a fullscreen app. Close first.
  function openFolder() {
    root.close()
    onedrive.openFolder()
  }

  function openItem(row) {
    root.close()
    onedrive.openItem(row)
  }

  function scrollCursorIntoView() {
    if (!panelFlick) return
    var row = cursorIndex - fixedTargets
    if (row < 0 || !activityColumn || row >= activityColumn.children.length) {
      panelFlick.contentY = 0
      return
    }
    var item = activityColumn.children[row]
    Qt.callLater(function() {
      if (!item || !root.panelFlick) return
      var flick = root.panelFlick
      var margin = Style.space(6)
      var top = item.mapToItem(flick.contentItem, 0, 0).y
      var bottom = top + item.height
      var maxY = Math.max(0, flick.contentHeight - flick.height)
      if (top < flick.contentY + margin) flick.contentY = Math.max(0, top - margin)
      else if (bottom > flick.contentY + flick.height - margin) flick.contentY = Math.min(maxY, bottom + margin - flick.height)
    })
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onTargetCountChanged: if (cursorIndex >= targetCount) cursorIndex = Math.max(0, targetCount - 1)
  onOpenedChanged: if (opened) {
    cursorActive = false
    cursorIndex = 0
    if (panelFlick) panelFlick.contentY = 0
    onedrive.refresh()
    onedrive.refreshFolders()
    Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
  }

  Service {
    id: onedrive
    settings: root.settings
    catalog: strings
  }

  ShellIpc {
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): string { onedrive.refresh(); return "ok" }
    function sync(): string { onedrive.syncNow(); return "ok" }
    function status(): string { return onedrive.syncState }
    function progress(): string { return Model.progressText(onedrive.progress) + " eta " + onedrive.etaSec + " step " + (root.activeStep ? root.activeStep.key : "none") }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: Model.stateGlyph(onedrive.syncState)
    active: root.problem
    dimmed: !onedrive.active
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton) root.openFolder()
      else if (buttonCode === Qt.MiddleButton) onedrive.syncNow()
      else root.toggle()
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
      property alias panelFlick: panelFlick
      property alias activityColumn: activityColumn
      implicitHeight: column.implicitHeight
      anchors.fill: parent
      onMoveRequested: function(dx, dy) { root.moveCursor(dy) }
      onActivateRequested: if (root.cursorActive) root.activateCursor()
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (t === "r" || t === "R") onedrive.refresh()
        else if (t === "s" || t === "S") onedrive.syncNow()
        else if (t === "o" || t === "O") root.openFolder()
        else if (t === "p" || t === "P") onedrive.toggleActive()
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          width: panelFlick.width
          spacing: Style.space(12)

          Item {
            id: header
            visible: onedrive.authenticated
            width: parent.width
            implicitHeight: hero.implicitHeight
            // The hero's trailingControl resolves `root` to PanelHero, so it
            // reaches panel state through this item instead.
            readonly property bool ringVisible: root.hasCursorAt(0)
            readonly property string toggleHint: onedrive.active ? strings.t("turnOff") : strings.t("turnOn")
            readonly property string lastSync: root.lastSyncText
            function focusSwitch() { root.setCursor(0) }
            function toggle() { onedrive.toggleActive() }

            PanelHero {
              id: hero
              width: parent.width
              title: strings.t("title")
              meta: root.stateText
              foreground: root.foreground
              fontFamily: root.fontFamily
              iconOpacity: onedrive.active ? 1.0 : 0.5
              iconComponent: Component {
                Text {
                  textFormat: Text.PlainText
                  text: Model.stateGlyph(onedrive.syncState)
                  color: root.problem ? root.urgent : root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.display
                }
              }

              // The last-sync pill sits beside the switch, as tall as its
              // track, so the two read as one centered group.
              trailingControl: Component {
                Row {
                  spacing: Style.space(6)

                  BorderSurface {
                    visible: header.lastSync !== ""
                    anchors.verticalCenter: parent.verticalCenter
                    implicitWidth: lastSyncLabel.implicitWidth + Style.space(16)
                    implicitHeight: powerSwitch.trackHeight
                    color: "transparent"
                    borderSpec: Border.controlSpec("normal", hero.foreground, Commons.Color.accent)
                    radius: Style.cornerRadius

                    Text {
                      textFormat: Text.PlainText
                      id: lastSyncLabel
                      anchors.centerIn: parent
                      text: header.lastSync
                      color: hero.dim
                      font.family: hero.fontFamily
                      font.pixelSize: Style.font.caption
                      font.bold: true
                    }
                  }

                  ToggleSwitch {
                    id: powerSwitch
                    anchors.verticalCenter: parent.verticalCenter
                    checked: onedrive.active
                    busy: onedrive.busy
                    hasCursor: header.ringVisible
                    foreground: hero.foreground
                    onHovered: function(on) { if (on) header.focusSwitch() }
                    onToggled: header.toggle()

                    PanelToolTip {
                      visible: powerSwitch.containsMouse
                      text: header.toggleHint
                      fontFamily: hero.fontFamily
                    }
                  }
                }
              }
            }
          }

          Column {
            visible: root.showProgress
            width: parent.width
            spacing: Style.space(6)

            Rectangle {
              id: progressTrack
              width: parent.width
              height: Math.max(3, Style.space(4))
              color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.18)
              clip: true

              Rectangle {
                visible: root.fraction >= 0
                height: parent.height
                width: Math.round(progressTrack.width * Math.max(0, root.fraction))
                color: root.foreground
                Behavior on width { NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic } }
              }

              // No total yet: a segment that keeps moving shows the client is at work.
              Rectangle {
                id: busySegment
                visible: root.fraction < 0
                height: parent.height
                width: Math.round(progressTrack.width * 0.3)
                color: root.foreground
                x: Style.duration(1) > 0 ? -width : Math.round((progressTrack.width - width) / 2)

                NumberAnimation on x {
                  running: busySegment.visible && root.opened && Style.duration(1) > 0
                  loops: Animation.Infinite
                  from: -busySegment.width
                  to: progressTrack.width
                  duration: 1600
                  easing.type: Easing.Linear
                }
              }
            }

            RowLayout {
              width: parent.width
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                text: {
                  var known = Model.progressText(onedrive.progress, strings.t, Commons.I18n.formatNumber)
                  if (onedrive.filesTotal > 0 || onedrive.bytesTotal > 0 || !root.activeStep) return known
                  return Model.stepLabel(root.activeStep, strings.t, Commons.I18n.formatNumber)
                }
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
              }

              Text {
                textFormat: Text.PlainText
                visible: text !== ""
                text: onedrive.etaSec > 0
                  ? Model.timeLeft(onedrive.etaSec, strings.t, Commons.I18n.formatNumber)
                  : (root.activeStep && onedrive.filesTotal <= 0 ? Model.stepDetail(root.activeStep, onedrive.nowTs, strings.t, Commons.I18n.formatNumber, root.clock) : "")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
            }
          }

          Text {
            textFormat: Text.PlainText
            visible: text !== ""
            width: parent.width
            text: onedrive.actionStatus !== "" ? onedrive.actionStatus : (onedrive.lastError !== "" ? onedrive.lastError : root.stateNote)
            color: onedrive.actionStatus === "" && onedrive.lastError !== "" ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
          }

          ActionRow {
            visible: !onedrive.authenticated
            width: parent.width
            targetIndex: 0
            glyph: Model.GLYPHS.login
            label: onedrive.installed || !onedrive.loaded ? strings.t("signIn") : strings.t("notInstalled")
            hint: onedrive.installed || !onedrive.loaded ? strings.t("signInHelp") : strings.t("installHelp")
            enabled: onedrive.installed
            onActivated: onedrive.login()
          }

          Column {
            visible: onedrive.authenticated
            width: parent.width
            spacing: Style.space(6)

            ActionRow {
              width: parent.width
              targetIndex: 1
              glyph: Model.GLYPHS.sync
              label: strings.t("syncNow")
              hint: strings.t("syncNowHelp")
              enabled: !onedrive.busy
              onActivated: onedrive.syncNow()
            }

            ActionRow {
              width: parent.width
              targetIndex: 2
              glyph: Model.GLYPHS.folder
              label: strings.t("openFolder")
              hint: onedrive.syncDir
              onActivated: root.openFolder()
            }
          }

          PanelSeparator {
            visible: onedrive.authenticated && onedrive.steps.length > 0
            foreground: root.foreground
          }

          Column {
            visible: onedrive.authenticated && onedrive.steps.length > 0
            width: parent.width
            spacing: Style.space(6)

            PanelSectionHeader {
              text: strings.t("status.title")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Repeater {
              model: onedrive.steps
              RowLayout {
                id: stepRow
                required property var modelData
                width: parent.width
                spacing: Style.space(8)
                opacity: modelData.state === "todo" ? 0.5 : 1.0

                Text {
                  textFormat: Text.PlainText
                  text: Model.stepGlyph(stepRow.modelData)
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.icon
                  // Icon glyphs are drawn wider or narrower than their advance,
                  // so give them one fixed column and center them in it.
                  Layout.preferredWidth: Style.font.icon
                  horizontalAlignment: Text.AlignHCenter
                }

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: Model.stepLabel(stepRow.modelData, strings.t, Commons.I18n.formatNumber)
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  font.bold: stepRow.modelData.state === "active"
                  elide: Text.ElideRight
                }

                Text {
                  textFormat: Text.PlainText
                  text: Model.stepDetail(stepRow.modelData, onedrive.nowTs, strings.t, Commons.I18n.formatNumber, root.clock)
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }
            }
          }

          PanelSeparator {
            visible: onedrive.authenticated
            foreground: root.foreground
          }

          Column {
            visible: onedrive.authenticated
            width: parent.width
            spacing: Style.space(6)

            PanelSectionHeader {
              text: strings.t("folders.title")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: onedrive.customRules ? strings.t("folders.custom") : strings.t("folders.help")
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Column {
              id: folderColumn
              width: parent.width
              spacing: Style.space(2)

              Repeater {
                model: onedrive.folderRows
                FolderRow {
                  required property var modelData
                  width: folderColumn.width
                  row: modelData
                }
              }
            }

            Text {
              textFormat: Text.PlainText
              visible: onedrive.foldersUnavailable
              width: parent.width
              text: strings.t("folders.unavailable")
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Row {
              visible: onedrive.foldersDirty || onedrive.applying
              spacing: Style.space(8)
              topPadding: Style.space(4)

              Button {
                text: strings.t("folders.apply")
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                enabled: !onedrive.applying
                onClicked: onedrive.applyFolders()
              }

              Button {
                text: strings.t("folders.discard")
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                enabled: !onedrive.applying
                onClicked: onedrive.discardFolders()
              }
            }

            Text {
              textFormat: Text.PlainText
              visible: onedrive.foldersDirty && !onedrive.applying
              width: parent.width
              text: strings.t("folders.applyHelp")
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          PanelSeparator {
            visible: onedrive.authenticated
            foreground: root.foreground
          }

          Column {
            visible: onedrive.authenticated
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              text: strings.t("recentActivity")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Text {
              textFormat: Text.PlainText
              visible: onedrive.activity.length === 0
              width: parent.width
              text: strings.t("noActivity")
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              horizontalAlignment: Text.AlignHCenter
            }

            Column {
              id: activityColumn
              visible: onedrive.activity.length > 0
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                model: onedrive.activity
                ActionRow {
                  required property var modelData
                  required property int index
                  width: activityColumn.width
                  targetIndex: root.fixedTargets + index
                  glyph: Model.actionGlyph(modelData)
                  glyphColor: modelData.ok === false ? root.urgent : root.foreground
                  label: modelData.name || strings.t("untitled")
                  hint: Model.activityMeta(modelData, onedrive.nowTs, strings.t, Commons.I18n.formatNumber)
                  onActivated: root.openItem(modelData)
                }
              }
            }
          }
        }
      }
    }
  }

  // One folder or file in the tree: an arrow to open a folder, a tick box, the
  // name, and its size in OneDrive. A row with `more` only says how much is not listed.
  component FolderRow: Item {
    id: folderRow
    property var row: ({})
    readonly property string check: Model.checkState(onedrive.pending, row.path || "")
    readonly property bool locked: row.selectable === false || onedrive.customRules || onedrive.applying
    readonly property bool note: (row.more || 0) > 0

    implicitHeight: Math.max(Style.space(26), folderName.implicitHeight + Style.space(8))

    Rectangle {
      anchors.fill: parent
      visible: folderHover.containsMouse && !folderRow.note
      color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.08)
    }

    MouseArea {
      id: folderHover
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: folderRow.row.hasChildren ? Qt.PointingHandCursor : Qt.ArrowCursor
      // The name opens or closes the folder; the box alone changes the selection.
      onClicked: onedrive.toggleExpanded(folderRow.row)
    }

    RowLayout {
      anchors.fill: parent
      anchors.leftMargin: Style.space(6) + Style.space(18) * (folderRow.row.depth || 0)
      anchors.rightMargin: Style.space(6)
      spacing: Style.space(6)

      Text {
        textFormat: Text.PlainText
        text: folderRow.row.open ? Model.GLYPHS.expanded : Model.GLYPHS.collapsed
        opacity: folderRow.row.hasChildren ? 1.0 : 0.0
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.icon
      }

      Text {
        textFormat: Text.PlainText
        text: Model.checkGlyph(folderRow.check)
        color: root.foreground
        opacity: folderRow.note ? 0.0 : (folderRow.locked ? 0.4 : 1.0)
        font.family: root.fontFamily
        font.pixelSize: Style.font.icon

        MouseArea {
          anchors.fill: parent
          anchors.margins: -Style.space(5)
          enabled: !folderRow.note
          cursorShape: Qt.PointingHandCursor
          onClicked: onedrive.toggleFolder(folderRow.row)
        }
      }

      Text {
        textFormat: Text.PlainText
        id: folderName
        Layout.fillWidth: true
        text: folderRow.note
          ? strings.t("folders.more").replace("%1", Commons.I18n.formatNumber(folderRow.row.more))
          : (folderRow.row.name || "")
        color: folderRow.note || folderRow.check === "unchecked" ? root.dim : root.foreground
        font.family: root.fontFamily
        font.pixelSize: folderRow.note ? Style.font.caption : Style.font.body
        elide: Text.ElideMiddle
      }

      Text {
        textFormat: Text.PlainText
        visible: !folderRow.note && (folderRow.row.file === true || (folderRow.row.size || 0) > 0)
        text: Model.formatBytes(folderRow.row.size || 0, Commons.I18n.formatNumber)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }
    }
  }

  // One clickable, cursor-able row: glyph, a label, and a dim line under it.
  component ActionRow: CursorSurface {
    id: row
    property int targetIndex: 0
    property string glyph: ""
    property color glyphColor: root.foreground
    property string label: ""
    property string hint: ""
    signal activated()

    hasCursor: root.hasCursorAt(targetIndex)
    foreground: root.foreground
    opacity: enabled ? 1.0 : 0.5
    implicitHeight: rowText.implicitHeight + Style.spacing.rowPaddingX

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: root.setCursor(row.targetIndex)
      onClicked: row.activated()
    }

    RowLayout {
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(10)
      spacing: Style.space(8)

      Text {
        textFormat: Text.PlainText
        text: row.glyph
        color: row.glyphColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.icon
        Layout.preferredWidth: Style.font.icon
        horizontalAlignment: Text.AlignHCenter
        Layout.alignment: Qt.AlignVCenter
      }

      ColumnLayout {
        id: rowText
        Layout.fillWidth: true
        spacing: Style.space(1)

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: row.label
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          elide: Text.ElideMiddle
        }

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          visible: text !== ""
          text: row.hint
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }
    }
  }
}
