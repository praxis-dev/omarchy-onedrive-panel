var STATES = {
  "not-installed": true, "signed-out": true, "stopped": true,
  "syncing": true, "synced": true, "error": true,
  "offline": true, "reconnecting": true
}
var ACTIONS = { download: true, upload: true, "delete": true }
var STEPS = { start: true, connect: true, list: true, download: true, watch: true, upload: true }
var STEP_STATES = { done: true, active: true, todo: true }
var MAX_ACTIVITY = 100
var MAX_TEXT = 1024

// Material Design glyphs from the bar's Nerd Font.
var GLYPHS = {
  cloud: String.fromCodePoint(0xF0163),
  synced: String.fromCodePoint(0xF0160),
  syncing: String.fromCodePoint(0xF063F),
  off: String.fromCodePoint(0xF0164),
  error: String.fromCodePoint(0xF09E0),
  download: String.fromCodePoint(0xF0162),
  upload: String.fromCodePoint(0xF0167),
  "delete": String.fromCodePoint(0xF01B4),
  folder: String.fromCodePoint(0xF0770),
  sync: String.fromCodePoint(0xF04E6),
  checked: String.fromCodePoint(0xF0132),
  unchecked: String.fromCodePoint(0xF0131),
  partial: String.fromCodePoint(0xF0375),
  collapsed: String.fromCodePoint(0xF0142),
  expanded: String.fromCodePoint(0xF0140),
  apply: String.fromCodePoint(0xF012C),
  login: String.fromCodePoint(0xF0342),
  stepDone: String.fromCodePoint(0xF012C),
  stepActive: String.fromCodePoint(0xF040A),
  stepTodo: String.fromCodePoint(0xF0130)
}

function translator(tr) {
  return typeof tr === "function" ? tr : function(key, english) { return english }
}

function formatter(fmt) {
  return typeof fmt === "function" ? fmt : function(v) { return String(v) }
}

function text(value) {
  var s = typeof value === "string" ? value : ""
  return s.length > MAX_TEXT ? s.substring(0, MAX_TEXT) : s
}

function timestamp(value) {
  var n = Number(value)
  return isFinite(n) && n > 0 && n < 1e11 ? Math.floor(n) : 0
}

function count(value) {
  var n = Number(value)
  return isFinite(n) && n > 0 ? Math.min(1e15, Math.floor(n)) : 0
}

function defaultStatus() {
  return {
    ok: true,
    installed: false,
    authenticated: false,
    enabled: false,
    running: false,
    state: "not-installed",
    syncDir: "",
    lastSyncTs: 0,
    lastError: "",
    nowTs: 0,
    filesDone: 0,
    filesTotal: 0,
    bytesDone: 0,
    bytesTotal: 0,
    etaSec: 0,
    steps: [],
    activity: []
  }
}

// The helper's JSON, with every field checked and bounded before the UI
// sees it. Anything malformed comes back as { ok: false }.
function parseStatus(raw) {
  var failed = defaultStatus()
  failed.ok = false
  var parsed
  try {
    parsed = JSON.parse(String(raw || ""))
  } catch (e) {
    return failed
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return failed

  var status = defaultStatus()
  status.installed = parsed.installed === true
  status.authenticated = parsed.authenticated === true
  status.enabled = parsed.enabled === true
  status.running = parsed.running === true
  status.state = STATES[parsed.state] === true ? parsed.state : "stopped"
  status.syncDir = text(parsed.syncDir)
  status.lastSyncTs = timestamp(parsed.lastSyncTs)
  status.lastError = text(parsed.lastError).substring(0, 200)
  status.nowTs = timestamp(parsed.nowTs)
  status.filesTotal = count(parsed.filesTotal)
  status.filesDone = Math.min(status.filesTotal, count(parsed.filesDone))
  status.bytesTotal = count(parsed.bytesTotal)
  status.bytesDone = status.bytesTotal > 0 ? Math.min(status.bytesTotal, count(parsed.bytesDone)) : count(parsed.bytesDone)
  var steps = Array.isArray(parsed.steps) ? parsed.steps : []
  for (var k = 0; k < steps.length && status.steps.length < 8; k++) {
    var step = steps[k]
    if (!step || typeof step !== "object" || STEPS[step.key] !== true || STEP_STATES[step.state] !== true) continue
    status.steps.push({
      key: step.key, state: step.state, startTs: timestamp(step.startTs), endTs: timestamp(step.endTs),
      count: count(step.count), total: count(step.total), resync: step.resync === true,
      routine: step.routine === true, full: step.full === true
    })
  }
  status.etaSec = Math.min(365 * 86400, count(parsed.etaSec))

  var rows = Array.isArray(parsed.activity) ? parsed.activity : []
  for (var i = 0; i < rows.length && status.activity.length < MAX_ACTIVITY; i++) {
    var row = rows[i]
    if (!row || typeof row !== "object" || ACTIONS[row.action] !== true) continue
    var name = text(row.name)
    var path = text(row.path)
    if (name === "" || path.charAt(0) !== "/") continue
    status.activity.push({
      action: row.action,
      name: name,
      folder: text(row.folder),
      path: path,
      ts: timestamp(row.ts),
      ok: row.ok !== false
    })
  }
  return status
}

// 0..1 through the current download batch; 0 when there is no batch.
function progressFraction(done, total) {
  var t = count(total)
  return t > 0 ? Math.min(1, count(done) / t) : 0
}

// Whole percent, never 100 until the last file is in.
function progressPercent(done, total) {
  var f = progressFraction(done, total)
  return f >= 1 ? 100 : Math.min(99, Math.floor(f * 100))
}

// Percent to one decimal, for byte progress that moves slowly; also never
// 100 early. Rounded down so the figure does not run ahead.
function progressPercentFine(done, total) {
  var f = progressFraction(done, total)
  return f >= 1 ? 100 : Math.min(99.9, Math.floor(f * 1000) / 10)
}

// "2d 14h left": the two largest units, rounded down. "" when unknown.
function timeLeft(seconds, tr, fmt) {
  var t = translator(tr)
  var f = formatter(fmt)
  var s = count(seconds)
  if (s <= 0) return ""
  if (s < 60) return t("eta.soon", "Under 1m left")
  var minutes = Math.floor(s / 60)
  if (minutes < 60) return t("eta.minutes", "%1m left").replace("%1", f(minutes))
  var hours = Math.floor(minutes / 60)
  if (hours < 24) return t("eta.hours", "%1h %2m left").replace("%1", f(hours)).replace("%2", f(minutes % 60))
  return t("eta.days", "%1d %2h left").replace("%1", f(Math.floor(hours / 24))).replace("%2", f(hours % 24))
}

// "4m", "1h 5m", "2d 3h": a bare length of time.
function duration(seconds, tr, fmt) {
  var t = translator(tr)
  var f = formatter(fmt)
  var s = count(seconds)
  if (s < 60) return t("span.soon", "under 1m")
  var minutes = Math.floor(s / 60)
  if (minutes < 60) return t("span.minutes", "%1m").replace("%1", f(minutes))
  var hours = Math.floor(minutes / 60)
  if (hours < 24) return t("span.hours", "%1h %2m").replace("%1", f(hours)).replace("%2", f(minutes % 60))
  return t("span.days", "%1d %2h").replace("%1", f(Math.floor(hours / 24))).replace("%2", f(hours % 24))
}

// 0..1 through the sync by bytes when their total is known, else by files; -1 when unknown.
function syncFraction(status) {
  if (!status) return -1
  if (count(status.bytesTotal) > 0) return progressFraction(status.bytesDone, status.bytesTotal)
  if (count(status.filesTotal) > 0) return progressFraction(status.filesDone, status.filesTotal)
  return -1
}

// "12 of 340 files · 1.2 GB of 4.5 GB · 26%", with whichever parts are known.
function progressText(status, tr, fmt) {
  var t = translator(tr)
  var f = formatter(fmt)
  if (!status) return ""
  var parts = []
  if (count(status.filesTotal) > 0)
    parts.push(t("progress.files", "%1 of %2 files").replace("%1", f(count(status.filesDone))).replace("%2", f(count(status.filesTotal))))
  if (count(status.bytesTotal) > 0)
    parts.push(t("progress.bytes", "%1 of %2").replace("%1", formatBytes(status.bytesDone, fmt)).replace("%2", formatBytes(status.bytesTotal, fmt)))
  else if (count(status.bytesDone) > 0)
    parts.push(t("progress.onDisk", "%1 on this computer").replace("%1", formatBytes(status.bytesDone, fmt)))
  if (count(status.bytesTotal) > 0)
    parts.push(t("progress.percent", "%1%").replace("%1", f(progressPercentFine(status.bytesDone, status.bytesTotal), 1)))
  else if (count(status.filesTotal) > 0)
    parts.push(t("progress.percent", "%1%").replace("%1", f(progressPercent(status.filesDone, status.filesTotal))))
  return parts.join(" · ")
}

function stepGlyph(step) {
  if (!step) return GLYPHS.stepTodo
  return step.state === "done" ? GLYPHS.stepDone : (step.state === "active" ? GLYPHS.stepActive : GLYPHS.stepTodo)
}

// What a step did, is doing, or will do.
function stepLabel(step, tr, fmt) {
  var t = translator(tr)
  var f = formatter(fmt)
  if (!step) return ""
  var key = step.key, state = step.state
  if (key === "start") return t("step.start", "Sync service started")
  if (key === "connect") return state === "done" ? t("step.connect.done", "Connected to OneDrive") : t("step.connect.active", "Connecting to OneDrive…")
  if (key === "list") {
    if (state === "todo") return t("step.list.todo", "Read what is in OneDrive")
    if (state === "active") {
      if (step.resync) return t("step.list.resync", "Re-reading everything in OneDrive…")
      if (step.full) return t("step.list.full", "Checking everything in OneDrive…")
      return step.routine ? t("step.list.check", "Checking OneDrive for changes…") : t("step.list.active", "Reading what is in OneDrive…")
    }
    if (step.routine) return step.full ? t("step.list.fullDone", "Checked everything in OneDrive") : t("step.list.doneBare", "Checked OneDrive for changes")
    return step.count > 0 ? t("step.list.done", "Read OneDrive: %1 items").replace("%1", f(step.count)) : t("step.list.doneBare", "Checked OneDrive for changes")
  }
  if (key === "download") {
    if (state === "todo") return t("step.download.todo", "Download new files")
    if (state === "active") return t("step.download.active", "Downloading: %1 of %2 files").replace("%1", f(step.count)).replace("%2", f(step.total))
    return step.count > 0 ? t("step.download.done", "Downloaded files: %1").replace("%1", f(step.count)) : t("step.download.none", "Nothing new to download")
  }
  if (key === "upload") {
    if (state === "active") return t("step.upload.active", "Uploading: %1 of %2 files").replace("%1", f(step.count)).replace("%2", f(step.total))
    return t("step.upload.done", "Uploaded files: %1").replace("%1", f(step.count))
  }
  if (key === "watch") return state === "active" ? t("step.watch.active", "Up to date, watching for changes") : t("step.watch.todo", "Watch for changes")
  return ""
}

// The right-hand note: when a step finished, or how long it has been going.
// `clock` turns a timestamp into a time of day.
function stepDetail(step, nowSec, tr, fmt, clock) {
  var t = translator(tr)
  if (!step || step.state === "todo") return ""
  if (step.state === "done") return typeof clock === "function" && step.endTs > 0 ? String(clock(step.endTs)) : ""
  if (step.key === "watch" || step.startTs <= 0) return ""
  var elapsed = Math.max(0, (timestamp(nowSec) || Math.floor(Date.now() / 1000)) - step.startTs)
  var left = step.key === "list" && step.total > 0 ? step.total - elapsed : 0
  if (left > 30) return t("step.elapsedLeft", "%1 so far, about %2 left").replace("%1", duration(elapsed, tr, fmt)).replace("%2", duration(left, tr, fmt))
  return t("step.elapsed", "%1 so far").replace("%1", duration(elapsed, tr, fmt))
}

// "1.9 GB": binary multiples, as the onedrive client itself reports sizes.
var BYTE_UNITS = ["B", "KB", "MB", "GB", "TB"]
function formatBytes(bytes, fmt) {
  var f = formatter(fmt)
  var n = count(bytes)
  var unit = 0
  while (n >= 1024 && unit < BYTE_UNITS.length - 1) { n /= 1024; unit += 1 }
  var decimals = unit === 0 || n >= 100 ? 0 : 1
  var scale = Math.pow(10, decimals)
  return f(Math.floor(n * scale) / scale, decimals) + " " + BYTE_UNITS[unit]
}

// ---- Folder selection -------------------------------------------------
// A selection is { all, folders, files }: everything, or a list of folder
// paths, each standing for itself and everything in it, plus single files.

var MAX_FOLDERS = 500

function folderPath(value) {
  var s = typeof value === "string" ? value : ""
  if (s === "" || s.length > MAX_TEXT || s.charAt(0) === "/" || /[\x00-\x1f\x7f]/.test(s)) return ""
  var parts = s.split("/")
  for (var i = 0; i < parts.length; i++) if (parts[i] === "" || parts[i] === "..") return ""
  return s
}

function pathList(value) {
  var out = []
  var list = Array.isArray(value) ? value : []
  for (var i = 0; i < list.length && out.length < MAX_FOLDERS; i++) {
    var p = folderPath(list[i])
    if (p !== "") out.push(p)
  }
  return out
}

// The helper's `list` output, checked and bounded. { ok: false } if malformed.
// `more` counts what a very large folder holds beyond the rows listed.
function parseFolders(raw) {
  var failed = { ok: false, parent: "", rows: [], more: 0, all: true, folders: [], files: [], custom: false }
  var parsed
  try {
    parsed = JSON.parse(String(raw || ""))
  } catch (e) {
    return failed
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || parsed.ok !== true) return failed
  var parent = parsed.parent === "" ? "" : folderPath(parsed.parent)
  if (parsed.parent !== "" && parent === "") return failed

  var out = {
    ok: true, parent: parent, rows: [], more: count(parsed.more), all: parsed.all === true,
    folders: pathList(parsed.folders), files: pathList(parsed.files), custom: parsed.custom === true
  }
  var rows = Array.isArray(parsed.rows) ? parsed.rows : []
  for (var i = 0; i < rows.length; i++) {
    if (out.rows.length >= MAX_FOLDERS) { out.more += rows.length - i; break }
    var row = rows[i]
    var path = row && typeof row === "object" ? folderPath(row.path) : ""
    var name = row && typeof row === "object" ? text(row.name) : ""
    // A row must be a direct child of the folder that was asked for.
    if (path === "" || name === "" || path !== (parent === "" ? name : parent + "/" + name)) continue
    var file = row.file === true
    out.rows.push({
      path: path, name: name, file: file, size: count(row.size),
      hasChildren: !file && row.hasChildren === true, selectable: row.selectable !== false
    })
  }
  return out
}

// True when the helper's `apply` output says unticked items are still on this computer.
function applyLeftover(raw) {
  try {
    var parsed = JSON.parse(String(raw || ""))
    return !!parsed && typeof parsed === "object" && parsed.ok === true && parsed.leftover === true
  } catch (e) {
    return false
  }
}

function isUnder(path, ancestor) {
  return path.length > ancestor.length && path.substring(0, ancestor.length + 1) === ancestor + "/"
}

// "checked" (kept here, with everything in it), "partial" (something inside is), or "unchecked".
function checkState(selection, path) {
  if (!selection || selection.all) return "checked"
  var partial = false
  var folders = selection.folders || []
  var files = selection.files || []
  var i
  for (i = 0; i < folders.length; i++) {
    if (folders[i] === path || isUnder(path, folders[i])) return "checked"
    if (isUnder(folders[i], path)) partial = true
  }
  for (i = 0; i < files.length; i++) {
    if (files[i] === path) return "checked"
    if (isUnder(files[i], path)) partial = true
  }
  return partial ? "partial" : "unchecked"
}

function checkGlyph(state) {
  return state === "checked" ? GLYPHS.checked : (state === "partial" ? GLYPHS.partial : GLYPHS.unchecked)
}

function childPaths(children, parent) {
  var rows = children && children[parent] ? children[parent] : []
  var paths = []
  for (var i = 0; i < rows.length; i++) paths.push(rows[i].path)
  return paths
}

// The paths known to be files: the loaded file rows and the files already selected.
function filePaths(selection, children) {
  var known = {}
  var files = selection && selection.files ? selection.files : []
  for (var i = 0; i < files.length; i++) known[files[i]] = true
  for (var parent in children || {}) {
    var rows = children[parent] || []
    for (var j = 0; j < rows.length; j++) if (rows[j].file === true) known[rows[j].path] = true
  }
  return known
}

// The selection after clicking the box of `path`. `children` maps a folder
// ("" is the root) to its loaded rows; it is what lets one item be unticked
// by listing its siblings instead.
function toggleFolder(selection, path, children) {
  var all = !selection || selection.all === true
  var isFile = filePaths(selection, children)
  var items = all ? childPaths(children, "") : (selection.folders || []).concat(selection.files || [])
  var state = all ? "checked" : checkState(selection, path)
  var next = []
  var i

  if (state !== "checked") {
    for (i = 0; i < items.length; i++) if (!isUnder(items[i], path)) next.push(items[i])
    next.push(path)
  } else {
    // Untick: drop it, or split the listed ancestor that covers it.
    var cover = ""
    for (i = 0; i < items.length; i++) {
      if (items[i] === path || isUnder(path, items[i])) cover = items[i]
      else next.push(items[i])
    }
    var parts = path.split("/")
    for (var depth = cover.split("/").length; depth < parts.length; depth++) {
      var parent = parts.slice(0, depth).join("/")
      var keep = parts.slice(0, depth + 1).join("/")
      var siblings = childPaths(children, parent)
      for (i = 0; i < siblings.length; i++) if (siblings[i] !== keep) next.push(siblings[i])
    }
  }

  // Everything in the root ticked again means everything, including what is added later.
  var roots = childPaths(children, "")
  var everything = roots.length > 0
  for (i = 0; i < roots.length && everything; i++) if (next.indexOf(roots[i]) < 0) everything = false
  if (everything) return { all: true, folders: [], files: [] }
  var out = { all: false, folders: [], files: [] }
  next.sort()
  for (i = 0; i < next.length; i++) (isFile[next[i]] === true ? out.files : out.folders).push(next[i])
  return out
}

function sameSelection(a, b) {
  if (!a || !b || a.all !== b.all) return false
  if (a.all) return true
  function key(s) { return (s.folders || []).slice().sort().join("\n") + "\n\n" + (s.files || []).slice().sort().join("\n") }
  return key(a) === key(b)
}

// The tree as a flat list of the rows that are showing, each with its depth.
// `more` maps a folder to the count of items it holds beyond its rows; an
// open folder with such a count ends in a row that only carries `more`.
function visibleFolders(children, expanded, more) {
  var out = []
  function walk(parent, depth) {
    var rows = children && children[parent] ? children[parent] : []
    for (var i = 0; i < rows.length && out.length < MAX_FOLDERS; i++) {
      var row = rows[i]
      var open = expanded && expanded[row.path] === true
      out.push({
        path: row.path, name: row.name, depth: depth, file: row.file === true, size: row.size || 0,
        hasChildren: row.hasChildren, selectable: row.selectable, open: open, more: 0
      })
      if (open) walk(row.path, depth + 1)
    }
    var hidden = more ? count(more[parent]) : 0
    if (hidden > 0 && rows.length > 0) {
      out.push({ path: "", name: "", depth: depth, file: false, size: 0, hasChildren: false, selectable: false, open: false, more: hidden })
    }
  }
  walk("", 0)
  return out
}

function stateGlyph(state) {
  if (state === "synced") return GLYPHS.synced
  if (state === "syncing" || state === "reconnecting") return GLYPHS.syncing
  if (state === "error") return GLYPHS.error
  if (state === "stopped" || state === "offline" || state === "signed-out" || state === "not-installed") return GLYPHS.off
  return GLYPHS.cloud
}

function actionGlyph(row) {
  if (!row) return GLYPHS.cloud
  if (row.ok === false) return GLYPHS.error
  return GLYPHS[row.action] || GLYPHS.cloud
}

function relativeTime(timestampSec, nowSec, tr, fmt) {
  var t = translator(tr)
  var f = formatter(fmt)
  var ts = timestamp(timestampSec)
  if (ts <= 0) return t("time.unknown", "Unknown time")
  var now = timestamp(nowSec) || Math.floor(Date.now() / 1000)
  var diff = Math.max(0, now - ts)
  if (diff < 60) return t("time.justNow", "Just now")
  var minutes = Math.floor(diff / 60)
  if (minutes < 60) return t("time.minutes", "%1m ago").replace("%1", f(minutes))
  var hours = Math.floor(minutes / 60)
  if (hours < 24) return t("time.hours", "%1h ago").replace("%1", f(hours))
  var days = Math.floor(hours / 24)
  if (days < 30) return t("time.days", "%1d ago").replace("%1", f(days))
  if (days < 365) return t("time.months", "%1mo ago").replace("%1", f(Math.min(11, Math.floor(days / 30))))
  return t("time.years", "%1y ago").replace("%1", f(Math.floor(days / 365)))
}

function activityMeta(row, nowSec, tr, fmt) {
  if (!row) return ""
  var t = translator(tr)
  var english = { download: "Downloaded", upload: "Uploaded", "delete": "Deleted" }
  var parts = [row.ok === false ? t("action.failed", "Failed") : t("action." + row.action, english[row.action] || "")]
  parts.push(relativeTime(row.ts, nowSec, tr, fmt))
  if (row.folder && row.folder !== "/") parts.push(row.folder)
  return parts.join(" · ")
}

function fileUri(path) {
  var parts = String(path || "").split("/")
  for (var i = 0; i < parts.length; i++) parts[i] = encodeURIComponent(parts[i])
  return "file://" + parts.join("/")
}

if (typeof module !== "undefined") {
  module.exports = {
    GLYPHS: GLYPHS,
    parseStatus: parseStatus,
    defaultStatus: defaultStatus,
    progressFraction: progressFraction,
    progressPercent: progressPercent,
    progressPercentFine: progressPercentFine,
    formatBytes: formatBytes,
    timeLeft: timeLeft,
    duration: duration,
    syncFraction: syncFraction,
    progressText: progressText,
    stepGlyph: stepGlyph,
    stepLabel: stepLabel,
    stepDetail: stepDetail,
    parseFolders: parseFolders,
    applyLeftover: applyLeftover,
    checkState: checkState,
    checkGlyph: checkGlyph,
    toggleFolder: toggleFolder,
    sameSelection: sameSelection,
    visibleFolders: visibleFolders,
    stateGlyph: stateGlyph,
    actionGlyph: actionGlyph,
    relativeTime: relativeTime,
    activityMeta: activityMeta,
    fileUri: fileUri
  }
}
