const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const test = require("node:test")
const vm = require("node:vm")
const Apps = require("../lib/Apps.js")
const Commands = require("../lib/Commands.js")
const Frecency = require("../lib/Frecency.js")
const Fuzzy = require("../lib/Fuzzy.js")

const source = fs.readFileSync(path.join(__dirname, "..", "Spotlight.qml"), "utf8")
const Util = { clamp: (value, min, max) => Math.max(min, Math.min(max, value)), fileUrl: file => "file://" + file }

// Loads every top-level function rather than a named few, so these tests keep
// passing when a function is split into helpers.
function load(globals, state) {
  const root = Object.assign({}, state)
  const context = vm.createContext(Object.assign({ root, Commands }, globals))
  for (const [, name, params, body] of source.matchAll(/^  function (\w+)\((.*?)\) \{\n([\s\S]*?)^  \}/gm))
    if (!(name in root)) root[name] = vm.runInContext("(function(" + params + ") {" + body + "})", context)
  return root
}

// Rows are built inside the vm context, so their arrays carry that realm's prototypes.
const plain = value => JSON.parse(JSON.stringify(value))

function processComponent(events, parents) {
  return { createObject(parent) {
    parents.push(parent)
    const proc = { write: text => events.push("write " + JSON.stringify(text)) }
    for (const name of ["stdinEnabled", "running"]) {
      let value = false
      Object.defineProperty(proc, name, { get: () => value, set: next => { value = next; events.push(name + " " + next) } })
    }
    return proc
  } }
}

for (const [name, component] of [["copyText", "copyProcessComponent"], ["openPrefilledTerminal", "prefillProcessComponent"]]) {
  test(name + " starts its own process and sends the text over stdin", () => {
    const events = [], parents = [], unused = []
    const globals = { copyProcessComponent: processComponent(unused, []), prefillProcessComponent: processComponent(unused, []) }
    globals[component] = processComponent(events, parents)
    const root = load(globals, {})
    root[name](42)
    assert.deepEqual(events, ["stdinEnabled true", "running true", 'write "42"', "stdinEnabled false"])
    assert.deepEqual(parents, [root])
    assert.deepEqual(unused, [])
  })

  test(name + " does nothing when its process cannot be created", () => {
    const missing = { createObject: () => null }
    const root = load({ copyProcessComponent: missing, prefillProcessComponent: missing }, {})
    assert.doesNotThrow(() => root[name]("text"))
  })
}

test("openSpotifyJam replaces the running jam lookup and passes the link on stdin", () => {
  const jamProc = { running: true }, started = []
  const root = load({ jamProc }, { startHelper: (proc, args) => started.push([proc, args]) })
  root.openSpotifyJam("https://spotify.link/abc")
  assert.equal(jamProc.running, false)
  assert.equal(started.length, 1)
  assert.equal(started[0][0], jamProc)
  assert.deepEqual(plain(started[0][1]), ["spotify-jam", "https://spotify.link/abc"])
})

const desktopEntries = [
  { id: "firefox", name: "Firefox", genericName: "Web Browser", comment: "Browse the web", icon: "firefox",
    execString: "firefox %u", categories: ["Network", "WebBrowser"] },
  { id: "files", name: "Files", genericName: "File Manager", icon: "/usr/share/pixmaps/files.png", execString: "nautilus" },
  { id: "fish", name: "Fish", icon: "" }
]
const appState = { appLibrary: null, appHides: Apps.hiddenMap([]), settings: { maxApps: 8 }, maxAppRows: 24,
  maxAppCandidates: 512, usage: Frecency.emptyStore(), maxTitleChars: 512, maxSubtitleChars: 1024 }
const Quickshell = { iconPath: name => ({ firefox: "image://icon/firefox", "application-x-executable": "image://icon/generic" })[name] || "" }

test("app rows from DesktopEntries carry the resolved name and icon into the payload", () => {
  const root = load({ Apps, Frecency, Fuzzy, Util, Quickshell, DesktopEntries: { applications: { values: desktopEntries } } }, appState)
  assert.deepEqual(plain(root.appRows("fi", false).map(r => [r.key, r.title, r.subtitle, r.image, r.keywords, r.stableId, r.payload])), [
    ["app:fish", "Fish", "", "image://icon/generic", "fish    fish", "app:fish",
      { appId: "fish", name: "Fish", icon: "image://icon/generic", comment: "", exec: "", categories: [] }],
    ["app:files", "Files", "File Manager", "file:///usr/share/pixmaps/files.png", "files file manager   files", "app:files",
      { appId: "files", name: "Files", icon: "file:///usr/share/pixmaps/files.png", comment: "File Manager", exec: "nautilus", categories: [] }],
    ["app:firefox", "Firefox", "Web Browser", "image://icon/firefox", "firefox web browser browse the web  firefox", "app:firefox",
      { appId: "firefox", name: "Firefox", icon: "image://icon/firefox", comment: "Browse the web", exec: "firefox %u",
        categories: ["Network", "WebBrowser"] }]
  ])
})

test("app rows from the shell's library use its names, subtexts and icons", () => {
  const appLibrary = { sortedEntries: () => desktopEntries.map(entry => ({ entry })), entryName: entry => "Lib " + entry.name,
    entrySubtext: entry => "Sub " + entry.id, iconSource: icon => "lib:" + icon }
  const root = load({ Apps, Frecency, Fuzzy, Util, Quickshell }, Object.assign({}, appState, { appLibrary }))
  assert.deepEqual(plain(root.appRows("", false).map(r => [r.title, r.subtitle, r.image, r.payload.name, r.payload.icon])), [
    ["Lib Files", "Sub files", "lib:/usr/share/pixmaps/files.png", "Lib Files", "lib:/usr/share/pixmaps/files.png"],
    ["Lib Firefox", "Sub firefox", "lib:firefox", "Lib Firefox", "lib:firefox"],
    ["Lib Fish", "Sub fish", "lib:", "Lib Fish", "lib:"]
  ])
})

test("window rows fall back to the app id for a title and keep the toplevel handle", () => {
  const toplevels = [{ title: "Inbox - Mail", appId: "thunderbird" }, null, { title: "", appId: "kitty" },
    { title: "Notes", appId: "" }, { title: "", appId: "" }]
  const root = load({ Fuzzy, Frecency, ToplevelManager: { toplevels: { values: toplevels } } },
    { maxWindowCandidates: 256, maxTitleChars: 512, maxGlobalResults: 50, maxSubtitleChars: 1024, usage: Frecency.emptyStore() })
  assert.deepEqual(plain(root.windowRows("", false).map(r => [r.key, r.title, r.subtitle, r.keywords, r.stableId,
    toplevels.indexOf(r.payload.toplevel)])), [
    ["win:thunderbird:Inbox - Mail", "Inbox - Mail", "thunderbird", "window switch focus thunderbird", "window:thunderbird", 0],
    ["win:kitty:kitty", "kitty", "kitty", "window switch focus kitty", "window:kitty", 2],
    ["win::Notes", "Notes", "", "window switch focus ", "", 3]
  ])
})

test("numeric settings are clamped, and a non-number keeps the default", () => {
  const root = load({ Util, Web: { canonicalEngine: key => key || "g" }, Currency: { defaultCode: code => code || "" },
    AiOptions: require("../lib/AiOptions.js") }, { opened: false, settings: { aiEnabled: false }, maxHelperPayloadChars: 524288, maxGlobalResults: 50, maxAppRows: 24 })
  const numbers = settings => [settings.maxResults, settings.maxApps, settings.maxSuggestions,
    settings.verticalPosition, settings.horizontalPosition, settings.cardOpacity]
  root.loadSettings(JSON.stringify({ ok: true, settings: { maxResults: 100, maxApps: 1, maxSuggestions: 9,
    verticalPosition: -5, horizontalPosition: 101, cardOpacity: 2 } }))
  assert.deepEqual(plain(numbers(root.settings)), [50, 3, 8, 0, 100, 1])
  root.loadSettings(JSON.stringify({ ok: true, settings: { maxResults: "12", maxApps: null, maxSuggestions: "x", cardOpacity: "0.5" } }))
  assert.deepEqual(plain(numbers(root.settings)), [12, 3, 4, 50, 50, 0.6])
  root.loadSettings("not JSON")
  assert.deepEqual(plain(numbers(root.settings)), [20, 8, 4, 50, 50, 0.6])
})

test("a page jump never rests the cursor on a row Enter ignores", () => {
  const resultList = { height: 120, positionViewAtIndex() {} }
  const root = load({ resultList, pointerGate: { reset() {} }, ListView: {} },
    { rowHeight: 10, selectedIndex: 2, rows: [{ kind: "noop", key: "tldr.head" }, { kind: "copy", key: "tldr.ex:0" },
      { kind: "copy", key: "tldr.ex:1" }] })
  root.selectPage(-1)
  assert.equal(root.selectedIndex, 1)
  root.rows = [{ kind: "copy", key: "a" }, { kind: "copy", key: "b" }, { kind: "noop", key: "more" }]
  root.selectedIndex = 0
  root.selectPage(1)
  assert.equal(root.selectedIndex, 1)
  resultList.height = 20
  root.rows = [{ kind: "copy", key: "a" }, { kind: "copy", key: "b" }, { kind: "noop", key: "hint" },
    { kind: "copy", key: "c" }, { kind: "copy", key: "d" }]
  root.selectedIndex = 0
  root.selectPage(1)
  assert.equal(root.selectedIndex, 3)
})

// Static, because the teardown block is not a function the loader can extract.
test("unloading stops every process the card declares", () => {
  const declared = Array.from(source.matchAll(/^  (?:Helper)?Process \{(?: id: (\w+) \}|\n    id: (\w+)\n)/gm),
    match => match[1] || match[2])
  const teardown = source.match(/^  Component\.onDestruction: \{\n([\s\S]*?)^  \}/m)[1]
  const bodies = [teardown].concat(Array.from(teardown.matchAll(/root\.(\w+)\(\)/g), ([, name]) =>
    source.match(new RegExp("^  function " + name + "\\(\\) \\{\\n([\\s\\S]*?)^  \\}", "m"))[1]))
  const stopped = new Set(Array.from(bodies.join("\n").matchAll(/^ *(\w+)\.running = false$/gm), match => match[1]))
  assert.ok(declared.includes("jamProc") && declared.includes("settingsWriteProc"), declared.join())
  assert.deepEqual(declared.filter(id => !stopped.has(id)), [])
})

// Every unfiltered query goes through intentRows, so Calc's own gate is all
// that keeps a URL or a path containing "//" from becoming a calculator row.
test("a doubled slash makes a calculator row only for arithmetic", () => {
  const Calc = vm.createContext({})
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "lib", "Calc.js"), "utf8"), Calc)
  const root = load({ Calc, Fuzzy, Units: { convert: () => null }, Web: { detectUrl: () => "" },
    NaturalTime: { parseReminder: () => null, parseEvent: () => null } },
  { row: spec => spec, currencyQuery: () => null })
  const calcTitles = (q, filter) => plain(root.intentRows(q, filter).filter(row => row.key === "calc").map(row => row.title))
  assert.deepEqual(calcTitles("8//2", ""), ["4"])
  assert.deepEqual(calcTitles("8//2", "calc"), ["4"])
  for (const q of ["https://x", "a//b", "//", "https://example.com//2", "file:///tmp/2", "//server/share2", "C://2025"])
    assert.deepEqual(calcTitles(q, ""), [], q)
})
