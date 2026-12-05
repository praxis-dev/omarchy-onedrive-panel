import QtQuick
import Quickshell
import Quickshell.Io
import "Model.js" as Model

// Polls status.py for the onedrive client's state and runs the few commands
// the panel offers. Everything is local: systemd, the journal, and files.
Item {
  id: root

  property var settings: ({})
  // The panel's Commons.Translations, for the short messages set here.
  property var catalog: null

  property bool loaded: false
  property bool installed: false
  property bool authenticated: false
  property bool autostart: false
  property bool running: false
  property string syncState: "checking"
  property string syncDir: ""
  property double lastSyncTs: 0
  property double nowTs: 0
  // Progress of the sync under way, in files and in bytes. A total of 0 means
  // the client has not reported one. Doubles, since byte counts overflow int.
  property double filesDone: 0
  property double filesTotal: 0
  property double bytesDone: 0
  property double bytesTotal: 0
  // What the client has done, is doing and has left to do.
  property var steps: []
  readonly property var progress: ({ filesDone: filesDone, filesTotal: filesTotal, bytesDone: bytesDone, bytesTotal: bytesTotal })
  // Seconds left at the recent rate; 0 while there is no estimate.
  property double etaSec: 0
  property var activity: []
  property string actionStatus: ""
  property string lastError: ""

  // Optimistic on/off so the switch throws the instant it is clicked. -1
  // follows the real state; 0 or 1 holds while systemd catches up.
  property int _desired: -1
  readonly property bool active: _desired === -1 ? running : (_desired === 1)
  readonly property bool busy: controlProcess.running

  readonly property int refreshIntervalSec: intSetting("refreshIntervalSec", 60, 5, 3600)
  // Lets the helper ask the client for the drive's used space (a network request).
  readonly property bool quotaLookup: !settings || settings.quotaLookup !== false
  readonly property string pluginDir: String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "").replace(/\/+$/, "")
  readonly property string helperPath: pluginDir + "/status.py"
  readonly property string loginPath: pluginDir + "/login.sh"
  readonly property string foldersPath: pluginDir + "/folders.py"

  // Folder selection. `children` maps a folder ("" is the root) to its rows,
  // `selection` is what the client is using, `pending` what the boxes show.
  property var children: ({})
  property var expanded: ({})
  property var selection: ({ all: true, folders: [], files: [] })
  property var pending: ({ all: true, folders: [], files: [] })
  // Items a very large folder holds beyond the rows listed, by folder.
  property var more: ({})
  // True when OneDrive could not be asked for the last folder that was opened.
  property bool foldersUnavailable: false
  property bool customRules: false
  property var _folderQueue: []
  readonly property var folderRows: Model.visibleFolders(children, expanded, more)
  readonly property bool foldersDirty: !Model.sameSelection(selection, pending)
  readonly property bool applying: applyProcess.running

  function tr(key, english) {
    return catalog ? catalog.t(key, english) : english
  }

  function intSetting(name, fallback, min, max) {
    var value = settings ? settings[name] : undefined
    var n = parseInt(String(value === undefined || value === null ? fallback : value), 10)
    if (!isFinite(n)) n = fallback
    return Math.max(min, Math.min(max, n))
  }

  // Set when the client logs something while a status read is already running.
  property bool _refreshAgain: false
  property double _lastRefreshMs: 0

  function refresh() {
    if (statusProcess.running) { _refreshAgain = true; return }
    _refreshAgain = false
    _lastRefreshMs = Date.now()
    statusProcess.command = ["python3", helperPath, "25", quotaLookup ? "quota" : "local"]
    statusProcess.running = true
  }

  function applyStatus(raw) {
    var parsed = Model.parseStatus(raw)
    if (!parsed.ok) {
      lastError = tr("statusReadFailed", "Could not read OneDrive status")
      return
    }
    loaded = true
    installed = parsed.installed
    authenticated = parsed.authenticated
    autostart = parsed.enabled
    running = parsed.running
    if (_desired !== -1 && running === (_desired === 1)) _desired = -1
    syncState = parsed.state
    syncDir = parsed.syncDir
    lastSyncTs = parsed.lastSyncTs
    nowTs = parsed.nowTs
    filesDone = parsed.filesDone
    filesTotal = parsed.filesTotal
    bytesDone = parsed.bytesDone
    bytesTotal = parsed.bytesTotal
    steps = parsed.steps
    etaSec = parsed.etaSec
    activity = parsed.activity
    lastError = parsed.lastError
  }

  function elide(text) {
    var value = String(text || "").replace(/\s+/g, " ").trim()
    return value.length > 140 ? value.substring(0, 137) + "…" : value
  }

  function login() {
    if (!installed) return
    // loginPath is this plugin's own file; quote it for the wrapper's bash -c.
    var quoted = "'" + loginPath.replace(/'/g, "'\\''") + "'"
    Quickshell.execDetached(["omarchy-launch-floating-terminal-with-presentation", "bash " + quoted])
    actionStatus = tr("openedSignIn", "Finish signing in in the terminal")
    actionStatusTimer.restart()
    settleTimer.begin(40)
  }

  function setActive(on) {
    runControl(["systemctl", "--user", on ? "enable" : "disable", "--now", "onedrive.service"], on ? 1 : 0)
  }

  function toggleActive() {
    if (authenticated && !busy) setActive(!active)
  }

  function syncNow() {
    if (!authenticated || busy) return
    actionStatus = tr("restarting", "Starting a full sync…")
    actionStatusTimer.restart()
    runControl(["systemctl", "--user", "restart", "onedrive.service"], 1)
  }

  function runControl(command, desired) {
    if (!installed || controlProcess.running) return
    _desired = desired
    controlProcess.command = command
    controlProcess.running = true
  }

  function loadFolders(parent) {
    if (_folderQueue.indexOf(parent) < 0) _folderQueue = _folderQueue.concat([parent])
    _nextFolder()
  }

  function _nextFolder() {
    if (folderProcess.running || _folderQueue.length === 0) return
    var parent = _folderQueue[0]
    _folderQueue = _folderQueue.slice(1)
    folderProcess.command = parent === "" ? ["python3", foldersPath, "list"] : ["python3", foldersPath, "list", parent]
    folderProcess.running = true
  }

  function applyFolderList(raw) {
    var parsed = Model.parseFolders(raw)
    foldersUnavailable = !parsed.ok
    if (!parsed.ok) return
    var next = ({})
    for (var key in children) next[key] = children[key]
    next[parsed.parent] = parsed.rows
    children = next
    var counts = ({})
    for (var folder in more) counts[folder] = more[folder]
    counts[parsed.parent] = parsed.more
    more = counts
    customRules = parsed.custom
    var current = { all: parsed.all, folders: parsed.folders, files: parsed.files }
    // Keep staged ticks unless the client's own selection moved underneath them.
    if (!Model.sameSelection(selection, current)) {
      selection = current
      pending = current
    }
  }

  // Reload the root and every open folder, e.g. each time the panel opens.
  function refreshFolders() {
    if (applying) return
    loadFolders("")
    for (var path in expanded) if (expanded[path] === true) loadFolders(path)
  }

  function toggleExpanded(row) {
    if (!row || !row.hasChildren) return
    var next = ({})
    for (var key in expanded) next[key] = expanded[key]
    next[row.path] = !(expanded[row.path] === true)
    expanded = next
    if (next[row.path]) loadFolders(row.path)
  }

  function toggleFolder(row) {
    if (!row || !row.selectable || customRules || applying) return
    pending = Model.toggleFolder(pending, row.path, children)
  }

  function discardFolders() { pending = selection }

  function applyFolders() {
    if (!foldersDirty || applying || customRules) return
    if (!pending.all && pending.folders.length === 0 && pending.files.length === 0) {
      lastError = tr("folders.none", "Tick at least one folder or file, or turn syncing off instead")
      return
    }
    lastError = ""
    actionStatus = tr("folders.applying", "Applying: syncing pauses while OneDrive is re-read…")
    actionStatusTimer.stop()
    _desired = 1
    applyProcess.command = ["python3", foldersPath, "apply", JSON.stringify(pending)]
    applyProcess.running = true
  }

  function openFolder() {
    if (syncDir !== "") Quickshell.execDetached(["uwsm-app", "--", "xdg-open", syncDir])
  }

  function openItem(row) {
    if (!row || !row.path) return
    // Asked of whichever file manager is installed (Nautilus, or Files from
    // Omarchy 4.6), over the interface they share, not of one by name.
    Quickshell.execDetached(["gdbus", "call", "--session",
      "--dest", "org.freedesktop.FileManager1",
      "--object-path", "/org/freedesktop/FileManager1",
      "--method", "org.freedesktop.FileManager1.ShowItems",
      JSON.stringify([Model.fileUri(row.path)]), ""])
  }

  Timer {
    interval: root.refreshIntervalSec * 1000
    repeat: true
    running: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  // The client's log, followed live: each new line means its state may have
  // changed, so the status is read again at once instead of at the next poll.
  Process {
    id: followProcess
    command: ["journalctl", "--user", "-u", "onedrive.service", "-f", "-n", "0", "-o", "cat"]
    running: root.installed
    stdout: SplitParser {
      onRead: function(line) { if (!followTimer.running) followTimer.start() }
    }
    onExited: followRestart.start()
  }

  Timer {
    id: followRestart
    interval: 5000
    onTriggered: if (root.installed) followProcess.running = true
  }

  Timer {
    // Gathers a burst of log lines into one read, at most one every two
    // seconds while the client is logging transfer progress continuously.
    id: followTimer
    interval: Math.max(300, 2000 - (Date.now() - root._lastRefreshMs))
    onTriggered: root.refresh()
  }

  Timer {
    id: actionStatusTimer
    interval: 4000
    onTriggered: root.actionStatus = ""
  }

  Timer {
    // Poll quickly for a while after an action so the panel follows the
    // service settling (or a sign-in finishing) without waiting a full period.
    id: settleTimer
    property int ticks: 0
    property int limit: 6
    function begin(count) { limit = count; ticks = 0; restart() }
    interval: 1500
    repeat: true
    onTriggered: {
      ticks += 1
      root.refresh()
      if (ticks >= limit) {
        running = false
        root._desired = -1
      }
    }
  }

  Process {
    id: statusProcess
    stdout: StdioCollector { id: statusOut; waitForEnd: true }
    stderr: StdioCollector { id: statusErr; waitForEnd: true }
    onExited: function(exitCode) {
      if (exitCode === 0) root.applyStatus(statusOut.text)
      else root.lastError = root.elide(statusErr.text) || root.tr("statusReadFailed", "Could not read OneDrive status")
      if (root._refreshAgain && !followTimer.running) followTimer.start()
    }
  }

  Process {
    id: folderProcess
    stdout: StdioCollector { id: folderOut; waitForEnd: true }
    onExited: function(exitCode) {
      // A failed listing still prints why; either way the result decides what shows.
      root.applyFolderList(folderOut.text)
      root._nextFolder()
    }
  }

  Process {
    id: applyProcess
    stdout: StdioCollector { id: applyOut; waitForEnd: true }
    onExited: function(exitCode) {
      root.actionStatus = ""
      if (exitCode !== 0) root.lastError = root.tr("folders.failed", "Could not change the folder selection")
      else {
        root.selection = root.pending
        if (Model.applyLeftover(applyOut.text)) root.lastError = root.tr("folders.leftover", "The selection changed, but the unticked items could not be moved to the trash. They are still on this computer.")
      }
      settleTimer.begin(6)
      root.refresh()
      root.refreshFolders()
    }
  }

  Process {
    id: controlProcess
    stdout: StdioCollector { waitForEnd: true }
    stderr: StdioCollector { id: controlErr; waitForEnd: true }
    onExited: function(exitCode) {
      if (exitCode !== 0) {
        root._desired = -1
        root.actionStatus = ""
        root.lastError = root.elide(controlErr.text) || root.tr("commandFailed", "The command failed")
      }
      settleTimer.begin(6)
      root.refresh()
    }
  }
}
