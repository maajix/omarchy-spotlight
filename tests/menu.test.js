const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const test = require("node:test")
const vm = require("node:vm")
const Apps = require("../lib/Apps.js")
const Commands = require("../lib/Commands.js")
const Frecency = require("../lib/Frecency.js")
const Fuzzy = require("../lib/Fuzzy.js")
const Menu = require("../lib/Menu.js")
const Query = require("../lib/Query.js")
const Ranking = require("../lib/Ranking.js")
const Web = require("../lib/Web.js")

const qml = fs.readFileSync(path.join(__dirname, "..", "Spotlight.qml"), "utf8")
const terminal = "omarchy-launch-floating-terminal-with-presentation"
const items = [
  { id: "apps", parent: "root", title: "Apps", apps: true },
  { id: "setup", parent: "root", title: "Setup", menu: "setup" },
  { id: "setup.browser", parent: "setup", title: "Browser", subtitle: "Setup", heading: "Default Browser", menu: "setup.browser" },
  { id: "setup.browser.firefox", parent: "setup.browser", title: "Firefox", subtitle: "Setup › Browser",
    checked: true, argv: ["omarchy-default-browser", "firefox"] },
  { id: "install", parent: "root", title: "Install", menu: "install" },
  { id: "install.package", parent: "install", title: "Package", subtitle: "Install", description: "From the repositories", route: "install.package" },
  { id: "install.browser", parent: "install", title: "Browser", subtitle: "Install", menu: "install.browser" },
  { id: "install.browser.chrome", parent: "install.browser", title: "Chrome", subtitle: "Install › Browser",
    disabled: true, argv: [terminal, "omarchy-install-browser chrome"] },
  { id: "install.browser.firefox", parent: "install.browser", title: "Firefox", subtitle: "Install › Browser",
    iconFont: "omarchy", argv: [terminal, "omarchy-install-browser firefox"] },
  { id: "remove", parent: "root", title: "Remove", menu: "remove" },
  { id: "remove.firefox", parent: "remove", title: "Firefox", subtitle: "Remove", argv: [terminal, "omarchy-remove-browser firefox"] },
  { id: "system", parent: "root", title: "System", menu: "system" },
  { id: "system.suspend", parent: "system", title: "Suspend", subtitle: "System", route: "system.suspend" },
  { id: "system.reboot", parent: "system", title: "Reboot", subtitle: "System", argv: ["omarchy-system", "reboot"] },
  { id: "learn", parent: "root", title: "Learn", menu: "learn" },
  { id: "learn.keybindings", parent: "learn", title: "Keybindings", subtitle: "Learn", unlisted: true, argv: ["omarchy-menu-keybindings"] },
  { id: "mine", parent: "root", title: "Mine", menu: "install.browser" }
]

test("a place in the tree is a path in the query, matched to the deepest submenu", () => {
  const at = text => { const found = Menu.locate(items, text); return [found.item && found.item.id, found.text] }
  assert.deepEqual(at(""), [null, ""])
  assert.deepEqual(at("fire"), [null, "fire"])
  assert.deepEqual(at("install"), [null, "install"])
  assert.deepEqual(at("install/"), ["install", ""])
  assert.deepEqual(at("Install/Browser/ fire fox"), ["install.browser", "fire fox"])
  assert.deepEqual(at("install/nowhere/x"), ["install", "nowhere/x"])
  // A leaf is not a place.
  assert.deepEqual(at("install/package/"), ["install", "package/"])
  assert.equal(Query.parse(Menu.queryFor("install.browser")).filter, "menu")
  assert.equal(Menu.locate(items, Query.parse(Menu.queryFor("install.browser")).text).item.id, "install.browser")
})

test("going back clears a search first, then climbs and lands on the submenu it left", () => {
  assert.deepEqual(Menu.back(items, "install/browser/fire"), { query: "menu:install/browser/", key: "" })
  assert.deepEqual(Menu.back(items, "install/browser/"), { query: "menu:install/", key: "menu:install.browser" })
  assert.deepEqual(Menu.back(items, "install/"), { query: "menu:", key: "menu:install" })
  assert.deepEqual(Menu.back(items, "fire"), { query: "menu:", key: "" })
  assert.equal(Menu.back(items, ""), null)
})

test("a parent loop from an extension file ends the walk", () => {
  const loop = [{ id: "a", parent: "b", title: "A", menu: "a" }, { id: "b", parent: "a", title: "B", menu: "b" },
    { id: "c", parent: "root", title: "C", menu: "c" }]
  assert.deepEqual(Menu.rows(loop, { item: loop[2], text: "x" }), [])
})

const desktop = [{ id: "firefox", name: "Firefox" }, { id: "files", name: "Files", comment: "Browse the install media" }]

// Loads every top-level QML function, so splitting one keeps these tests valid.
function spotlight(state = {}) {
  const commands = [], shown = [], proc = () => ({ running: false })
  const root = Object.assign({
    opened: true, query: "", rows: [], usage: Frecency.emptyStore(), settings: { maxApps: 8, maxResults: 20 },
    appLibrary: null, appHides: Apps.hiddenMap([]), pluginId: "spotlight", helper: "/helper", shell: {},
    menuItems: [], menuCommands: [], curatedCommands: Commands.commands(), menuReply: "", menuFailed: false, pluginCommands: [], toggleStates: {},
    openedInMenu: false, navigatingResults: false, armedKey: "", pinnedKey: "", selectedIndex: 0,
    folderStack: [], folderRows: [], folderPath: "",
    suggestionRows: [], fileRows: [], clipboardRows: [], maxAppRows: 24, maxAppCandidates: 512,
    maxGlobalResults: 50, maxViewEntries: 200, maxPackageRows: 6, maxTitleChars: 512, maxSubtitleChars: 1024,
    maxHelperPayloadChars: 524288, closed: 0,
    dismiss() { this.closed++ }, schedulePreview() {}, bumpUsage() {}, intentRows: () => [], windowRows: () => [],
    fileResultRows: () => [], clipboardResultRows: () => [], reminderListRows: () => []
  }, state)
  const input = { selectedText: "", cursorPosition: 0, get text() { return root.query },
    set text(value) {
      root.query = value
      this.cursorPosition = value.length
      Object.assign(root, { pinnedKey: "", armedKey: "", navigatingResults: false })
      root.rebuild()
    } }
  const context = vm.createContext({ root, input, Apps, Commands, Frecency, Fuzzy, Menu, Query, Ranking, Web,
    pluginSummonProc: proc(), menuCommandsProc: proc(),
    DesktopEntries: { applications: { values: desktop } }, Quickshell: { iconPath: () => "icon" },
    Util: { clamp: (v, min, max) => Math.max(min, Math.min(max, v)), execArgv: argv => commands.push(Array.from(argv)) },
    displayModel: { clear() { shown.length = 0 }, append(row) { shown.push(row) } },
    pointerGate: { reset() {} }, resultList: {}, ListView: {},
    Qt: { callLater() {}, NoModifier: 0, Key_Escape: 1, Key_Backspace: 2, Key_Left: 3, Key_Right: 4 } })
  for (const [, name, params, body] of qml.matchAll(/^  function (\w+)\((.*?)\) \{\n([\s\S]*?)^  \}/gm))
    if (!(name in root)) root[name] = vm.runInContext("(function(" + params + ") {" + body + "})", context)
  root.loadMenuCommands(JSON.stringify({ ok: true, items }))
  const type = text => { input.text = text; return Array.from(root.rows, r => r.key) }
  const press = (key, modifiers = 0) => root.menuKey({ key: context.Qt["Key_" + key], modifiers })
  const enter = title => {
    root.selectedIndex = root.rows.findIndex(r => r.title === title && r.kind !== "noop")
    root.pinnedKey = root.rows[root.selectedIndex].key
    root.activateSelection(false)
  }
  return { root, input, context, commands, shown, type, press, enter }
}

test("menu: lists the root in order and drills down to a leaf", () => {
  const { root, type, enter, shown, commands } = spotlight()
  assert.deepEqual(type("menu:"), ["apps", "setup", "install", "remove", "system", "learn", "mine"].map(id => "menu:" + id))
  assert.ok(shown.every(r => r.rowSection === "Omarchy menu"))
  enter("Install")
  assert.equal(root.query, "menu:install/")
  assert.deepEqual(Array.from(root.rows, r => [r.title, r.subtitle, r.kind, r.confirm]), [
    ["Package", "From the repositories", "menu-route", false], ["Browser", "", "view", false]])
  enter("Browser")
  assert.equal(root.rows[0].section, "Install › Browser")
  assert.deepEqual(Array.from(root.rows, r => [r.title, r.kind, r.accessory, r.iconFont]), [
    ["Chrome", "noop", "✓ Installed", ""], ["Firefox", "shell", "Install", "omarchy"]])
  assert.equal(shown[1].rowIconFont, "omarchy")
  assert.equal(root.rows[0].primaryLabel, "", "nothing for Enter to do")
  enter("Firefox")
  assert.deepEqual(commands, [])
  enter("Firefox")
  assert.deepEqual(commands, [[terminal, "omarchy-install-browser firefox"]])
  type("menu:setup/browser/")
  assert.deepEqual([root.rows[0].section, root.rows[0].accessory], ["Default Browser", "✓"])
  type("menu:")
  enter("Mine")
  assert.equal(root.query, "menu:install/browser/")
})

test("a user's own shutdown entry takes a second Enter, however it is filed or spelled", () => {
  const { root, context, type, enter } = spotlight()
  root.loadMenuCommands(JSON.stringify({ ok: true, items: [...items,
    { id: "system.shutdown", parent: "system", title: "Shutdown", route: "system.shutdown", action: "omarchy system shutdown" },
    { id: "custom", parent: "root", title: "Custom", menu: "custom" },
    { id: "custom.off", parent: "custom", title: "Power off now", route: "custom.off", action: "omarchy system shutdown" }
  ] }))
  for (const [place, title, id] of [["system", "Shutdown", "system.shutdown"], ["custom", "Power off now", "custom.off"]]) {
    context.pluginSummonProc.running = false
    type(`menu:${place}/`)
    enter(title)
    assert.equal(context.pluginSummonProc.running, false, title)
    enter(title)
    assert.deepEqual(Array.from(context.pluginSummonProc.command), ["python3", "/helper", "open-menu-route", id])
  }
})

test("a route runs inside the Omarchy menu, through the helper and by id", () => {
  const { root, context, type, enter, commands } = spotlight()
  type("menu:system/")
  enter("Suspend")
  assert.equal(root.closed, 1)
  assert.deepEqual(Array.from(context.pluginSummonProc.command), ["python3", "/helper", "open-menu-route", "system.suspend"])
  assert.equal(context.pluginSummonProc.running, true)
  enter("Reboot")
  assert.deepEqual(commands, [])
  assert.equal(root.armedKey, "menu:system.reboot")
})

test("the Apps entry and a search from the root include applications", () => {
  const { root, type } = spotlight()
  assert.deepEqual(type("menu:apps/"), ["app:files", "app:firefox"])
  assert.deepEqual(type("menu:apps/fire"), ["app:firefox"])
  assert.deepEqual(type("menu: firefox"),
    ["app:firefox", "menu:setup.browser.firefox", "menu:install.browser.firefox", "menu:remove.firefox"])
  // A menu entry of that name beats an app that only mentions it.
  assert.equal(type("menu: install")[0], "menu:install")
  assert.deepEqual(type("menu:install/firefox"), ["menu:install.browser.firefox"])
  assert.deepEqual(type("menu: no such thing"), ["menu.none"])
  assert.equal(root.rows[0].kind, "noop")
})

test("ordinary search launches an installed app before its install and remove rows", () => {
  const { root, type } = spotlight()
  const keys = type("firefox")
  assert.equal(root.rows[root.targetIndex()].key, "app:firefox")
  assert.deepEqual(keys.slice(0, 4), ["app:firefox", "cmd:menu:setup.browser.firefox",
    "cmd:menu:install.browser.firefox", "cmd:menu:remove.firefox"])
  assert.equal(type("remove")[root.targetIndex()], "cmd:menu:remove")
  root.activateSelection(false)
  assert.equal(root.query, "menu:remove/")
  // Curated twins and colliding titles stay out; Commands.js has them.
  const reboots = type("action: reboot")
  assert.deepEqual(reboots, ["cmd:ses.reboot"])
  assert.ok(!type("action: keybindings").includes("cmd:menu:learn.keybindings"))
  assert.ok(type("menu").includes("view:menu"))
})

test("the menu never takes Enter from the command a word already stood for", () => {
  const { root, type } = spotlight()
  root.loadMenuCommands(JSON.stringify({ ok: true, items: [...items,
    { id: "system.firmware", parent: "system", title: "Reboot to BIOS", subtitle: "System", argv: ["omarchy-system", "firmware"] },
    { id: "system.about", parent: "system", title: "About", subtitle: "System", argv: ["omarchy-launch-about"] },
    { id: "branding", parent: "root", title: "Branding", menu: "branding" },
    { id: "branding.about", parent: "branding", title: "About", subtitle: "Branding", menu: "branding.about" },
    { id: "branding.saver", parent: "branding", title: "Screensaver", subtitle: "Branding", menu: "branding.saver" },
    { id: "setup.edition", parent: "setup", title: "Edition", subtitle: "Setup", keywords: "keys", menu: "setup.edition" },
    { id: "install.perplexity", parent: "install", title: "Perplexity", subtitle: "Install", argv: ["omarchy-install-perplexity"] }] }))
  const target = query => { type(query); return root.rows[root.targetIndex()].key }
  for (const [query, key] of [["reboot", "ses.reboot"], ["rebo", "ses.reboot"], ["action: reboot", "ses.reboot"],
    ["about", "run.about"], ["screensaver", "run.saver"], ["keys", "keys"], ["exit", "ses.logout"]])
    assert.equal(target(query), "cmd:" + key, query)
  // By its own name each of them still wins.
  assert.equal(target("reboot to"), "cmd:menu:system.firmware")
  assert.equal(target("perplexity"), "cmd:menu:install.perplexity")
})

test("software installed from here leaves the idle list", () => {
  const { root } = spotlight()
  const learned = Frecency.hasItem
  Frecency.hasItem = () => true
  try {
    const keys = Array.from(root.commandRows("", true, true), r => r.key)
    assert.ok(keys.includes("cmd:menu:install.browser.firefox"))
    assert.ok(!keys.includes("cmd:menu:install.browser.chrome"), "already installed, so there is nothing to run")
  } finally { Frecency.hasItem = learned }
})

test("install and remove rows leave room for other sources in a mixed list", () => {
  const { root, type } = spotlight()
  const many = Array.from({ length: 30 }, (_, i) => ({ id: "install.x" + i, parent: "install", title: "Zed " + i, argv: ["omarchy-x" + i] }))
  root.loadMenuCommands(JSON.stringify({ ok: true, items: items.concat(many) }))
  const count = keys => keys.filter(key => /install\.x/.test(key)).length
  assert.equal(count(type("zed")), root.maxPackageRows)
  assert.equal(count(type("action: zed")), 20)
  assert.equal(count(type("menu: zed")), 30)
})

test("a row is found by its title, keywords and place, not by the label beside it", () => {
  const { root, type } = spotlight()
  const labelled = [
    { id: "clock", parent: "root", title: "Clock", menu: "clock" },
    { id: "clock.time", parent: "clock", title: "14:30", subtitle: "Clock", keywords: "noon", description: "Set the hour", argv: ["a"] },
    { id: "clock.on", parent: "clock", title: "24h", subtitle: "Clock", checked: true, argv: ["b"] },
    { id: "install.zed", parent: "clock", title: "Zed", subtitle: "Clock", argv: ["c"] },
    { id: "install.yak", parent: "clock", title: "Yak", subtitle: "Clock", disabled: true, argv: ["d"] },
    { id: "remove.zed", parent: "clock", title: "Xen", subtitle: "Clock", argv: ["e"] }]
  root.loadMenuCommands(JSON.stringify({ ok: true, items: labelled }))
  const found = query => type(query).filter(key => /^(cmd:)?menu:(clock|install|remove)/.test(key))
  for (const place of ["", "action: ", "menu: ", "menu:clock/"]) {
    for (const label of ["act", "action", "men", "menu", "ins", "install", "installed", "rem", "remove", "✓"])
      assert.deepEqual(found(place + label), [], place + label)
    const id = (place.startsWith("menu:") ? "" : "cmd:") + "menu:clock.time"
    for (const text of ["14:30", "noon", "hour", "clock 14"]) assert.deepEqual(found(place + text), [id], place + text)
  }
  // The labels are still shown.
  type("menu:clock/")
  assert.deepEqual(Array.from(root.rows, r => r.accessory), ["Action", "✓", "Install", "✓ Installed", "Remove"])
  assert.deepEqual(found("clock").map(key => root.rows[root.indexOfKey(key)].accessory),
    ["Menu", "Action", "✓", "✓ Installed", "Install", "Remove"])

  const times = Array.from({ length: 20 }, (_, i) => ({ id: "clock.t" + i, parent: "clock", title: "14:" + (30 + i), subtitle: "Clock", argv: ["t" + i] }))
  root.loadMenuCommands(JSON.stringify({ ok: true, items: times }))
  root.fileResultRows = () => [root.row({ key: "file:/action.yml", kind: "file", title: "action.yml", resultType: "file", matchText: "act" })]
  assert.ok(type("act").includes("file:/action.yml"))
})

test("what is installed never makes Remove the default row", () => {
  const { root, type } = spotlight()
  root.loadMenuCommands(JSON.stringify({ ok: true, items: [
    { id: "install.steam", parent: "install", title: "Steam", disabled: true, argv: ["omarchy-a"] },
    { id: "remove.steam", parent: "remove", title: "Steam", argv: ["omarchy-b"] }] }))
  type("steam")
  assert.deepEqual(Array.from(root.rows.slice(0, 2), r => [r.key, r.kind]),
    [["cmd:menu:install.steam", "noop"], ["cmd:menu:remove.steam", "shell"]])
  assert.equal(root.rows[root.targetIndex()].key, "web.fallback")
})

test("arrows, Backspace and Escape move like the Omarchy menu", () => {
  const { root, input, type, press } = spotlight()
  type("menu:")
  assert.equal(press("Left"), false)
  assert.equal(press("Backspace"), false)
  root.pinnedKey = "menu:install"
  root.selectedIndex = root.indexOfKey(root.pinnedKey)
  assert.equal(press("Right"), true)
  assert.equal(root.query, "menu:install/")
  assert.equal(press("Right"), false, "a leaf opens nothing")
  assert.equal(press("Left"), true)
  assert.equal(root.query, "menu:")
  assert.equal(root.rows[root.targetIndex()].key, "menu:install")

  type("menu:install/fire")
  for (const key of ["Left", "Right", "Backspace"]) assert.equal(press(key), false, key + " edits the text")
  root.navigatingResults = true
  assert.equal(press("Backspace"), false)
  assert.equal(press("Left"), true)
  assert.equal(root.query, "menu:install/")
  input.cursorPosition = 3
  assert.equal(press("Backspace"), false)
  input.cursorPosition = root.query.length
  assert.equal(press("Backspace", 1), false)
  assert.equal(press("Backspace"), true)
  type("install")
  assert.equal(press("Backspace"), false)
})

test("Escape closes a menu a shortcut opened and only clears one that was typed", () => {
  const { root, type, press } = spotlight()
  type("menu:install/fire")
  assert.equal(press("Escape"), true)
  assert.equal(root.query, "menu:install/")
  assert.equal(press("Escape"), false)
  root.openedInMenu = true
  assert.equal(press("Escape"), true)
  assert.equal(root.closed, 1)
})

test("a failed read keeps the last menu; without one the real menu is offered", () => {
  const { root, type, context, enter } = spotlight()
  root.loadMenuCommands('{"ok":true,"items":[]}')
  assert.equal(root.menuFailed, true)
  root.loadMenuCommands('{"ok":false,"error":"offline"}')
  assert.equal(root.menuItems.length, items.length)
  root.menuItems = []
  // A helper that never started says nothing at all.
  Object.assign(root, { menuReply: "", menuFailed: false })
  root.loadMenuCommands("")
  assert.deepEqual(type("menu:"), ["menu.status", "menu.real"])
  enter("Open the Omarchy menu itself")
  assert.deepEqual(Array.from(context.pluginSummonProc.command), ["python3", "/helper", "summon-plugin", "omarchy.menu"])
  root.menuFailed = false
  assert.deepEqual(type("menu:"), ["menu.status"])
})

test("the menu is re-read on open without waiting or restarting a running read", () => {
  const { root, context } = spotlight()
  root.refreshMenuCommands()
  assert.deepEqual(Array.from(context.menuCommandsProc.command), ["python3", "/helper", "read-menu"])
  context.menuCommandsProc.command = null
  root.refreshMenuCommands()
  assert.equal(context.menuCommandsProc.command, null)
  assert.match(qml.match(/  function open\(payloadJson\) \{[\s\S]*?\n  \}/)[0], /root\.refreshMenuCommands\(\)/)
  let rebuilds = 0
  root.rebuild = () => { rebuilds++ }
  root.loadMenuCommands(root.menuReply)
  assert.equal(rebuilds, 0)
})

test("labels from an extension file are only ever shown as plain text", () => {
  const { root, shown, type } = spotlight()
  const title = '<img src="https://example.invalid/x">'
  root.loadMenuCommands(JSON.stringify({ ok: true, items: [{ id: "x", parent: "root", title, description: title, menu: "x" }] }))
  type("menu:")
  assert.equal(shown[0].rowTitle, title)
  for (const role of ["rowTitle", "rowSubtitle", "rowAccessory", "rowIcon"])
    assert.match(qml, new RegExp("text: [^\\n]*resultRow\\." + role + "\\n\\s+textFormat: Text\\.PlainText"))
})
