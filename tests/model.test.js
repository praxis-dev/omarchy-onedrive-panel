const assert = require("node:assert")
const test = require("node:test")
const Model = require("../Model.js")

const MARKUP = '<img src="https://example.invalid/tracker">'

test("malformed status is rejected", () => {
  for (const raw of ["", "nope", "[]", "null", "42"]) assert.equal(Model.parseStatus(raw).ok, false)
})

test("fields are typed and bounded", () => {
  const s = Model.parseStatus(JSON.stringify({
    installed: "yes", authenticated: true, running: 1, state: "<b>bad</b>",
    syncDir: 7, lastSyncTs: "x", lastError: "e".repeat(5000),
    activity: [
      { action: "download", name: "a.txt", folder: "Docs", path: "/home/u/OneDrive/Docs/a.txt", ts: 100, ok: true },
      { action: "rm -rf", name: "b", path: "/x" },
      { action: "upload", name: "c", path: "relative/c" },
      { action: "upload", name: "", path: "/x" },
      "junk", null
    ]
  }))
  assert.equal(s.ok, true)
  assert.equal(s.installed, false)
  assert.equal(s.running, false)
  assert.equal(s.state, "stopped")
  assert.equal(s.syncDir, "")
  assert.equal(s.lastSyncTs, 0)
  assert.equal(s.lastError.length, 200)
  assert.equal(s.activity.length, 1)
})

test("activity list is capped", () => {
  const activity = Array.from({ length: 500 }, (_, i) => ({ action: "upload", name: "f" + i, path: "/o/f" + i, ts: 1 }))
  assert.equal(Model.parseStatus(JSON.stringify({ activity })).activity.length, 100)
})

test("markup-shaped names pass through as plain data", () => {
  const s = Model.parseStatus(JSON.stringify({
    state: "synced", lastError: MARKUP,
    activity: [{ action: "download", name: MARKUP, folder: MARKUP, path: "/o/" + MARKUP, ts: 1 }]
  }))
  // The model never interprets or rewrites text; every sink is PlainText.
  assert.equal(s.activity[0].name, MARKUP)
  assert.ok(Model.activityMeta(s.activity[0], 2).includes(MARKUP))
  assert.ok(!Model.fileUri(s.activity[0].path).includes("<"))
})

test("every Text in the panel is PlainText", () => {
  const qml = require("node:fs").readFileSync(__dirname + "/../Panel.qml", "utf8")
  const texts = qml.match(/^\s*Text \{\n\s*.*$/gm) || []
  assert.ok(texts.length > 0)
  for (const t of texts) assert.match(t, /textFormat: Text\.PlainText/)
})

test("progress is bounded", () => {
  const s = Model.parseStatus(JSON.stringify({ filesDone: 50, filesTotal: 20, bytesDone: "<b>", bytesTotal: -4 }))
  assert.equal(s.filesDone, 20)
  assert.equal(s.bytesDone, 0)
  assert.equal(s.bytesTotal, 0)
  assert.equal(Model.parseStatus(JSON.stringify({ bytesDone: 9, bytesTotal: 5 })).bytesDone, 5)
  assert.equal(Model.parseStatus(JSON.stringify({ bytesDone: 9 })).bytesDone, 9)
  assert.equal(Model.progressFraction(5, 0), 0)
  assert.equal(Model.progressFraction(1, 4), 0.25)
  assert.equal(Model.progressPercent(30634, 30635), 99)
  assert.equal(Model.progressPercentFine(999, 1000), 99.9)
  assert.equal(Model.formatBytes(0), "0 B")
  assert.equal(Model.formatBytes(2005043476), "1.8 GB")
  assert.equal(Model.formatBytes(493276993946), "459 GB")
})

test("progress text and fraction", () => {
  assert.equal(Model.syncFraction({}), -1)
  assert.equal(Model.syncFraction({ filesDone: 1, filesTotal: 4 }), 0.25)
  assert.equal(Model.syncFraction({ filesDone: 1, filesTotal: 4, bytesDone: 50, bytesTotal: 100 }), 0.5)
  assert.equal(Model.progressText({}), "")
  assert.equal(Model.progressText({ bytesDone: 5 * 1024 * 1024 }), "5 MB on this computer")
  assert.equal(Model.progressText({ filesDone: 12, filesTotal: 340, bytesDone: 5 * 1024 * 1024 }), "12 of 340 files · 5 MB on this computer · 3%")
  assert.equal(Model.progressText({ filesDone: 12, filesTotal: 340, bytesDone: 2005043476, bytesTotal: 493276993946 }),
    "12 of 340 files · 1.8 GB of 459 GB · 0.4%")
})

test("steps", () => {
  const s = Model.parseStatus(JSON.stringify({ steps: [
    { key: "list", state: "active", startTs: 1000, total: 780, resync: true },
    { key: "<b>", state: "done" }, { key: "watch", state: "soon" }, null,
    { key: "download", state: "active", startTs: 2000, count: 12, total: 340 }
  ] }))
  assert.deepEqual(s.steps.map(x => x.key), ["list", "download"])
  assert.equal(Model.stepLabel(s.steps[0]), "Re-reading everything in OneDrive…")
  assert.equal(Model.stepDetail(s.steps[0], 1000 + 240), "4m so far, about 9m left")
  assert.equal(Model.stepDetail(s.steps[0], 1000 + 900), "15m so far")
  assert.equal(Model.stepLabel(s.steps[1]), "Downloading: 12 of 340 files")
  assert.equal(Model.stepLabel({ key: "list", state: "done", count: 32353 }), "Read OneDrive: 32353 items")
  assert.equal(Model.stepLabel({ key: "download", state: "done", count: 0 }), "Nothing new to download")
  assert.equal(Model.stepDetail({ key: "connect", state: "done", endTs: 5 }, 9, null, null, ts => "t" + ts), "t5")
  assert.equal(Model.stepDetail({ key: "watch", state: "todo" }, 9), "")
  assert.notEqual(Model.stepGlyph({ state: "done" }), Model.stepGlyph({ state: "todo" }))
  assert.equal(Model.duration(30), "under 1m")
  assert.equal(Model.duration(3900), "1h 5m")
})

test("time left", () => {
  assert.equal(Model.timeLeft(0), "")
  assert.equal(Model.timeLeft("<b>"), "")
  assert.equal(Model.timeLeft(30), "Under 1m left")
  assert.equal(Model.timeLeft(59 * 60 + 59), "59m left")
  assert.equal(Model.timeLeft(3 * 3600 + 5 * 60), "3h 5m left")
  assert.equal(Model.timeLeft(2 * 86400 + 14 * 3600 + 100), "2d 14h left")
  assert.equal(Model.parseStatus(JSON.stringify({ etaSec: 1e12 })).etaSec, 365 * 86400)
  assert.equal(Model.parseStatus(JSON.stringify({ etaSec: -5 })).etaSec, 0)
})

const rows = (parent, names) => names.map(n => ({ path: parent ? parent + "/" + n : n, name: n, hasChildren: true, selectable: true }))
const TREE = { "": rows("", ["Docs", "Pics", "Apps"]), "Docs": rows("Docs", ["Work", "Home", "Old"]), "Docs/Work": rows("Docs/Work", ["A", "B"]) }
const ALL = { all: true, folders: [], files: [] }

test("folder list is typed and bounded", () => {
  for (const raw of ["", "[]", "null", JSON.stringify({ ok: false }), JSON.stringify({ ok: true, parent: "../x" })]) assert.equal(Model.parseFolders(raw).ok, false)
  const f = Model.parseFolders(JSON.stringify({
    ok: true, parent: "Docs", all: "yes", custom: 1, folders: ["Docs/Work", "/abs", "a/../b", 7, MARKUP, "<b>bold"],
    rows: [
      { path: "Docs/Work", name: "Work", hasChildren: true },
      { path: "Elsewhere/X", name: "X" }, { path: "Docs/../etc", name: "etc" },
      { path: "Docs/<b>bold", name: "<b>bold" }, { path: "Docs/Deep/er", name: "er" }, null, "junk"
    ]
  }))
  assert.equal(f.ok, true)
  assert.equal(f.all, false)
  assert.equal(f.custom, false)
  // Markup-shaped names stay plain data; ones that are not a clean path are dropped.
  assert.deepEqual(f.rows.map(r => r.name), ["Work", "<b>bold"])
  assert.deepEqual(f.folders, ["Docs/Work", "<b>bold"])
  const many = Array.from({ length: 900 }, (_, i) => ({ path: "f" + i, name: "f" + i }))
  const big = Model.parseFolders(JSON.stringify({ ok: true, parent: "", rows: many, more: 7 }))
  assert.equal(big.rows.length, 500)
  assert.equal(big.more, 407)
  // Files carry a size and never open; folders carry neither.
  const mixed = Model.parseFolders(JSON.stringify({
    ok: true, parent: "", files: ["Docs/a.txt", "../x"],
    rows: [{ path: "Docs", name: "Docs", hasChildren: true, size: 9 }, { path: "a.txt", name: "a.txt", file: true, size: 12, hasChildren: true }]
  }))
  assert.deepEqual(mixed.rows.map(r => [r.file, r.size, r.hasChildren]), [[false, 9, true], [true, 12, false]])
  assert.deepEqual(mixed.files, ["Docs/a.txt"])
})

test("apply result", () => {
  assert.equal(Model.applyLeftover(JSON.stringify({ ok: true, changed: true, removed: 0, leftover: true })), true)
  for (const raw of ["", "junk", "null", JSON.stringify({ ok: true, leftover: false }), JSON.stringify({ ok: false, leftover: true }), JSON.stringify({ ok: true, leftover: "yes" })]) assert.equal(Model.applyLeftover(raw), false)
})

test("tick states", () => {
  const s = { all: false, folders: ["Docs/Work", "Pics"] }
  assert.equal(Model.checkState(ALL, "anything"), "checked")
  assert.equal(Model.checkState(s, "Pics"), "checked")
  assert.equal(Model.checkState(s, "Pics/2020"), "checked")
  assert.equal(Model.checkState(s, "Docs"), "partial")
  assert.equal(Model.checkState(s, "Docs/Home"), "unchecked")
  assert.equal(Model.checkState(s, "Pic"), "unchecked")
  assert.equal(Model.checkState(s, "Docs/Workshop"), "unchecked")
})

test("ticking and unticking folders", () => {
  // Unticking one root folder from "everything" lists the others.
  let s = Model.toggleFolder(ALL, "Pics", TREE)
  assert.deepEqual(s, { all: false, folders: ["Apps", "Docs"], files: [] })
  // Unticking a nested folder splits its ticked ancestors into siblings.
  s = Model.toggleFolder(s, "Docs/Work/A", TREE)
  assert.deepEqual(s.folders, ["Apps", "Docs/Home", "Docs/Old", "Docs/Work/B"])
  assert.equal(Model.checkState(s, "Docs"), "partial")
  // Ticking a partial folder takes all of it and drops the rules inside.
  s = Model.toggleFolder(s, "Docs", TREE)
  assert.deepEqual(s.folders, ["Apps", "Docs"])
  // Ticking the last root folder goes back to everything.
  assert.deepEqual(Model.toggleFolder(s, "Pics", TREE), ALL)
  // Unticking a listed folder just removes it.
  assert.deepEqual(Model.toggleFolder(s, "Apps", TREE).folders, ["Docs"])
  assert.equal(Model.sameSelection({ all: false, folders: ["b", "a"] }, { all: false, folders: ["a", "b"] }), true)
  assert.equal(Model.sameSelection(ALL, { all: false, folders: [] }), false)
  assert.equal(Model.sameSelection({ all: false, folders: ["a"], files: ["b"] }, { all: false, folders: ["a"] }), false)
  assert.equal(Model.sameSelection({ all: false, folders: ["a"], files: [] }, { all: false, folders: ["a"] }), true)
})

test("ticking and unticking files", () => {
  const file = (parent, n) => ({ path: parent ? parent + "/" + n : n, name: n, file: true, size: 1, hasChildren: false, selectable: true })
  const tree = { "": rows("", ["Docs", "Pics"]).concat([file("", "top.txt")]), "Docs": rows("Docs", ["Work"]).concat([file("Docs", "a.txt"), file("Docs", "b.txt")]) }
  const none = { all: false, folders: ["Pics"], files: [] }
  // One file on its own.
  let s = Model.toggleFolder(none, "Docs/a.txt", tree)
  assert.deepEqual(s, { all: false, folders: ["Pics"], files: ["Docs/a.txt"] })
  assert.equal(Model.checkState(s, "Docs/a.txt"), "checked")
  assert.equal(Model.checkState(s, "Docs/b.txt"), "unchecked")
  assert.equal(Model.checkState(s, "Docs"), "partial")
  assert.deepEqual(Model.toggleFolder(s, "Docs/a.txt", tree), none)
  // Ticking the folder takes over the files listed inside it.
  s = Model.toggleFolder(s, "Docs", tree)
  assert.deepEqual(s, { all: false, folders: ["Docs", "Pics"], files: [] })
  // Unticking one file of a ticked folder keeps the folder's other contents.
  s = Model.toggleFolder(s, "Docs/a.txt", tree)
  assert.deepEqual(s, { all: false, folders: ["Docs/Work", "Pics"], files: ["Docs/b.txt"] })
  // Every root item ticked is everything; unticking a root file lists the rest.
  assert.deepEqual(Model.toggleFolder({ all: false, folders: ["Docs", "Pics"], files: [] }, "top.txt", tree), ALL)
  assert.deepEqual(Model.toggleFolder(ALL, "top.txt", tree), { all: false, folders: ["Docs", "Pics"], files: [] })
})

test("visible tree rows", () => {
  assert.deepEqual(Model.visibleFolders(TREE, {}).map(r => r.path), ["Docs", "Pics", "Apps"])
  const open = Model.visibleFolders(TREE, { "Docs": true, "Docs/Work": true })
  assert.deepEqual(open.map(r => r.path + ":" + r.depth), ["Docs:0", "Docs/Work:1", "Docs/Work/A:2", "Docs/Work/B:2", "Docs/Home:1", "Docs/Old:1", "Pics:0", "Apps:0"])
  assert.equal(Model.visibleFolders({}, {}).length, 0)
  const cut = Model.visibleFolders(TREE, { "Docs": true }, { "Docs": 12, "Pics": 3 })
  assert.deepEqual(cut.map(r => r.more ? "+" + r.more + ":" + r.depth : r.path), ["Docs", "Docs/Work", "Docs/Home", "Docs/Old", "+12:1", "Pics", "Apps"])
})

test("relative time and glyphs", () => {
  assert.equal(Model.relativeTime(1000, 1030), "Just now")
  assert.equal(Model.relativeTime(1000, 1000 + 300), "5m ago")
  assert.equal(Model.relativeTime(1000, 1000 + 7200), "2h ago")
  assert.equal(Model.relativeTime(0, 5), "Unknown time")
  assert.notEqual(Model.stateGlyph("synced"), Model.stateGlyph("error"))
  assert.equal(Model.actionGlyph({ action: "upload", ok: false }), Model.GLYPHS.error)
})
