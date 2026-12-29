const assert = require("node:assert/strict")
const test = require("node:test")
const fs = require("node:fs")
const Preview = require("../lib/Preview.js")
const Query = require("../lib/Query.js")
const source = fs.readFileSync(require("node:path").join(__dirname, "../Spotlight.qml"), "utf8")
function navigation() {
  const root = { opened: true, folderProcess: null, folderStack: [], folderRows: [], folderPath: "",
    folderIndex: 3, pinnedKey: "unchanged", navigatingResults: true, helperReply: JSON.parse, row: r => r,
    selectedRowKey: () => "file:/parent/child", rebuild() {} }
  for (const name of ["resetFolders", "loadFolder", "leaveFolder"]) {
    const match = source.match(new RegExp("  function " + name + "\\(([^)]*)\\) \\{([\\s\\S]*?)\\n  \\}"))
    assert.ok(match, name)
    root[name] = new Function("root", "return function(" + match[1] + ") {" + match[2] + "}")(root)
  }
  return root
}
test("folder descent and return preserve the parent selection and exact child path", () => {
  const root = navigation()
  const proc = { path: "/parent/child" }
  root.folderProcess = proc
  root.loadFolder(JSON.stringify({kind: "dir", entries: [
    { name: "display", path: "/parent/child/exact", isDir: true }
  ]}), proc)
  assert.equal(root.folderPath, proc.path)
  assert.equal(root.folderRows[0].payload.path, "/parent/child/exact")
  const rows = root.folderRows
  const nested = {path: "/parent/child/exact"}
  root.folderProcess = nested
  root.loadFolder(JSON.stringify({kind: "dir", entries: []}), nested)
  assert.equal(root.folderRows[0].title, "Empty folder")
  assert.equal(root.leaveFolder(), true)
  assert.equal(root.folderRows, rows)
  assert.equal(root.leaveFolder(), true)
  assert.equal(root.folderPath, "")
  assert.equal(root.folderIndex, 3)
  assert.equal(root.pinnedKey, "unchanged")
  assert.equal(root.leaveFolder(), false)
})
test("cancelled directory replies cannot reopen navigation", () => {
  const root = navigation()
  const proc = {path: "/old", running: true}
  root.folderProcess = proc
  root.resetFolders()
  root.loadFolder(JSON.stringify({kind: "dir", entries: []}), proc)
  assert.equal(proc.running, false)
  assert.equal(root.folderPath, "")
  assert.equal(root.folderStack.length, 0)
})
test("Tab completes folder names but does not complete regular files", () => {
  assert.equal(Query.completionText({kind: "file", accessory: "Folder", title: "yekintel"}), "yekintel")
  assert.equal(Query.completionText({kind: "file", accessory: "File", title: "file.txt"}), "")
})

// An unaccepted event falls through to the TextInput.
function keyboard() {
  const root = navigation()
  Object.assign(root, {
    folderPath: "/parent", folderRows: Array.from({length: 12}, (_, i) => ({kind: "file", payload: {path: "/parent/" + i}})),
    folderIndex: 0, selectedIndex: 4, aiActive: false, menuKey: () => false,
    rows: Array.from({length: 12}, (_, i) => ({kind: "file", key: "file:" + i})),
    selectedRowKey() { return this.rows[this.selectedIndex].key },
    enterFolder() { this.entered = true; return true },
    leaveFolder() { this.left = true; return true },
    openPath(path) { this.openedPath = path },
    openContainingFolder(path, dir) { this.openedContaining = { path, dir } }
  })
  const Qt = new Proxy({NoModifier: 0, ControlModifier: 1, ShiftModifier: 2}, {
    get: (values, key) => key in values ? values[key] : key
  })
  const match = source.match(/Keys.onPressed: function\(event\) \{([\s\S]*?)\n          \}/)
  assert.ok(match)
  const input = {text: "query", selectedText: ""}
  const select = source.match(/  function select\(delta\) \{([\s\S]*?)\n  \}/)
  root.select = new Function("root", "pointerGate", "resultList", "ListView",
    "return function(delta) {" + select[1] + "}")(root, {reset() {}}, {positionViewAtIndex() {}}, {})
  const copied = [], pasted = []
  root.copyText = text => copied.push(text)
  const searchPaste = {handleKey(event) {
    if (!event.paste) return false
    event.accepted = true
    pasted.push(event)
    return true
  }}
  const press = new Function("root", "Qt", "typingGuard", "input", "Util", "searchPaste",
    "return function(event) {" + match[1] + "}")(root, Qt, {restart() {}}, input,
      {execArgv: argv => copied.push(argv)}, searchPaste)
  return {root, input, copied, pasted, key(name, modifiers = 0, text = "", paste = false, isAutoRepeat = false) {
    const event = {key: Qt["Key_" + name], modifiers, text, accepted: false, paste, isAutoRepeat}
    press(event)
    return event
  }}
}

test("ineffective edits preserve folder navigation; real query resets clear it", () => {
  for (const name of ["Delete", "Backspace", "A"]) {
    const {root, key} = keyboard()
    assert.equal(key(name, name === "A" ? 1 : 0).accepted, false)
    assert.equal(root.navigatingResults, true)
    assert.equal(key("Right").accepted, true)
    assert.equal(root.entered, true)
    assert.equal(key("Left").accepted, true)
    assert.equal(root.left, true)
    root.resetFolders()
    assert.equal(root.navigatingResults, false)
    assert.equal(root.folderPath, "")
    assert.equal(key("Right").accepted, false)
  }
})

test("Ctrl+N/P and arrows move only the right selection and Enter opens it", () => {
  const {root, key} = keyboard()
  const pending = {running: true}
  root.folderProcess = pending
  assert.equal(key("N", 1, "n").accepted, true)
  assert.equal(root.folderIndex, 1)
  assert.equal(pending.running, false)
  assert.equal(key("Down").accepted, true)
  assert.equal(root.folderIndex, 2)
  key("P", 1, "p")
  key("Up")
  key("P", 1, "p")
  assert.equal(root.folderIndex, 0)
  key("PageDown")
  assert.equal(root.folderIndex, 8)
  key("PageDown")
  assert.equal(root.folderIndex, 11)
  key("Return")
  assert.equal(root.openedPath, "/parent/11")
  assert.equal(root.selectedIndex, 4)
  assert.equal(root.navigatingResults, true)
  root.folderRows[11].payload.dir = "/parent"
  key("Return", 2)
  assert.deepEqual(root.openedContaining, { path: "/parent/11", dir: "/parent" })
})

test("Ctrl+N/P retain their left-list behavior outside folder browsing", () => {
  const {root, key} = keyboard()
  root.folderPath = ""
  key("N", 1, "n")
  assert.equal(root.selectedIndex, 5)
  key("P", 1, "p")
  assert.equal(root.selectedIndex, 4)
  root.navigatingResults = false
  assert.equal(key("Left").accepted, false)
  assert.equal(key("Right").accepted, false)
})

test("folder copy preserves selected query text and otherwise copies the entry path", () => {
  const {input, copied, key} = keyboard()
  input.selectedText = "query"
  assert.equal(key("C", 1).accepted, false)
  assert.deepEqual(copied, [])
  input.selectedText = ""
  assert.equal(key("C", 1).accepted, true)
  assert.deepEqual(copied, ["/parent/0"])
})

test("partial folder listings show the actual displayed count", () => {
  const root = navigation()
  const proc = {path: "/parent"}
  root.folderProcess = proc
  root.loadFolder(JSON.stringify({kind: "dir", more: true, entries: [
    {name: "file", path: "/parent/file", isDir: false}
  ]}), proc)
  assert.equal(root.folderRows[1].title, "Showing the first 1 entries")
})

test("the first Down after typing moves the left selection", () => {
  const {root, key} = keyboard()
  Object.assign(root, {folderPath: "", navigatingResults: false, pinnedKey: ""})
  assert.equal(key("Down").accepted, true)
  assert.equal(root.selectedIndex, 5)
  assert.equal(root.pinnedKey, "file:5")
  assert.equal(root.navigatingResults, true)
})

test("Left and Right stay caret keys unless they browse", () => {
  const {root, key} = keyboard()
  Object.assign(root, {folderPath: "", enterFolder() { return false }})
  assert.equal(key("Right").accepted, false)
  root.leaveFolder = () => false
  assert.equal(key("Left").accepted, false)
  assert.equal(root.navigatingResults, false)
  assert.equal(key("Right").accepted, false)
})

test("Right inside a folder is claimed even on a file entry", () => {
  const {root, key} = keyboard()
  root.enterFolder = () => false
  assert.equal(key("Right").accepted, true)
})

test("a new left selection ends folder browsing", () => {
  const match = source.match(/  onSelectedIndexChanged: \{([\s\S]*?)\n  \}/)
  assert.ok(match)
  const pending = {running: true}
  const root = {folderProcess: pending, folderStack: [{path: ""}], folderRows: [{}], folderPath: "/parent",
    navigatingResults: true, schedulePreview() { this.scheduled = true }}
  new Function("root", match[1])(root)
  assert.equal(pending.running, false)
  assert.equal(root.folderProcess, null)
  assert.equal(root.folderPath, "")
  assert.deepEqual(root.folderStack, [])
  assert.deepEqual(root.folderRows, [])
  assert.equal(root.navigatingResults, true)
  assert.equal(root.scheduled, true)
})

test("Ctrl+R applies only to a locked preview of the current selection", () => {
  const {root, key} = keyboard()
  Object.assign(root, {
    previewFilePath: "/parent/.sample",
    fileReveal: null,
    updatePreview() { this.updated = true },
    cancelPreviewRequest() { this.cancelled = true },
    schedulePreview() { this.scheduled = true }
  })
  for (const name of ["revealSelectedFile", "clearFileReveal"]) {
    const match = source.match(new RegExp("  function " + name + "\\(\\) \\{([\\s\\S]*?)\\n  \\}"))
    assert.ok(match, name)
    root[name] = new Function("root", "Preview", "return function() {" + match[1] + "}")(root, Preview)
  }
  const identity = "a".repeat(64)
  const locked = {state: "ready", reply: {kind: "hidden", revealIdentity: identity}}
  root.previewData = {...locked, key: "file:/parent/.previous"}
  assert.equal(key("R", 1).accepted, false)
  const previewKey = "file:" + root.previewFilePath
  for (const revealIdentity of [undefined, "invalid", "a".repeat(65)]) {
    root.previewData = {...locked, key: previewKey, reply: {...locked.reply, revealIdentity}}
    assert.equal(key("R", 1).accepted, false)
    assert.equal(root.fileReveal, null)
  }
  root.previewData = {...locked, key: previewKey}
  assert.equal(key("R", 1).accepted, true)
  assert.deepEqual(root.fileReveal, {path: root.previewFilePath, identity})
  assert.equal(root.updated, true)

  root.clearFileReveal()
  assert.equal(root.fileReveal, null)
  assert.equal(root.previewData, null)
  assert.equal(root.cancelled, true)
  assert.equal(root.scheduled, true)
})

test("paste goes through the bounded reader before any other key handling", () => {
  for (const aiActive of [false, true]) {
    const {root, input, pasted, key} = keyboard()
    root.aiActive = aiActive
    const event = key("V", 1, "", true)
    assert.equal(event.accepted, true)
    assert.equal(pasted.length, 1)
    assert.equal(input.text, "query")
    assert.equal(root.folderPath, "/parent")
  }
  const {pasted, key} = keyboard()
  assert.equal(key("V", 0, "v").accepted, false)
  assert.equal(pasted.length, 0)
})

// On a folder row, Shift+Enter opens the folder that contains it, not the
// folder itself, so "Open folder" would read as a second "Open".
test("Shift+Enter on a folder names the parent it opens, on every file row source", () => {
  const root = navigation()
  for (const name of ["fileResultRows", "learnedFileRows"]) {
    const match = source.match(new RegExp("  function " + name + "\\(([^)]*)\\) \\{([\\s\\S]*?)\\n  \\}"))
    assert.ok(match, name)
    root[name] = new Function("root", "return function(" + match[1] + ") {" + match[2] + "}")(root)
  }
  const folder = { path: "/home/user/Downloads", name: "Downloads", dir: "/home/user", isDir: true }
  const file = { path: "/home/user/notes.md", name: "notes.md", dir: "/home/user", isDir: false }
  Object.assign(root, {
    fileFor: "d", fileRows: [folder, file], maxFileRows: 10,
    fileSearchTarget: () => ({ implicit: false, pattern: "d" }),
    usage: { items: { "file:1": { meta: folder }, "file:2": { meta: file } } }
  })
  const proc = { path: "/home/user" }
  root.folderProcess = proc
  root.loadFolder(JSON.stringify({ kind: "dir", entries: [folder, file] }), proc)
  const labels = rows => rows.map(row => [row.accessory, row.secondaryLabel])
  const expected = [["Folder", "Open parent folder"], ["File", "Show in folder"]]
  assert.deepEqual(labels(root.fileResultRows("d")), expected)
  assert.deepEqual(labels(root.learnedFileRows()), expected)
  assert.deepEqual(labels(root.folderRows), expected)
})

test("a held Enter activates once, in the results and while browsing a folder", () => {
  const {root, key} = keyboard()
  assert.equal(key("Return", 0, "", false, true).accepted, true)
  assert.equal(root.openedPath, undefined)
  root.folderPath = ""
  let activations = 0
  root.activateSelection = () => { activations++ }
  key("Return")
  for (const name of ["Return", "Enter", "Return"])
    assert.equal(key(name, 0, "", false, true).accepted, true)
  assert.equal(activations, 1)
})
