const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const test = require("node:test")
const vm = require("node:vm")
const Commands = require("../lib/Commands.js")

const helper = fs.readFileSync(path.join(__dirname, "..", "bin", "spotlight-helper"), "utf8")
const qml = fs.readFileSync(path.join(__dirname, "..", "Spotlight.qml"), "utf8")
const entries = Commands.commands().concat(Commands.quicklinks())

test("a catalogue key names exactly one entry", () => {
  const seen = new Set()
  for (const c of entries) {
    assert.equal(typeof c.key, "string")
    assert.ok(c.key.length > 0)
    assert.ok(!seen.has(c.key), "duplicate key " + c.key)
    seen.add(c.key)
  }
})

test("every shell entry carries a runnable argv vector", () => {
  for (const c of entries.filter(e => e.kind === "shell")) {
    assert.ok(Array.isArray(c.argv), c.key + " has no argv")
    assert.ok(c.argv.length > 0, c.key + " has an empty argv")
    for (const token of c.argv) assert.equal(typeof token, "string")
  }
})

test("every state id is one the helper knows how to probe", () => {
  const stateful = entries.filter(c => c.state)
  assert.ok(stateful.length > 0)
  for (const c of stateful) {
    assert.equal(c.kind, "shell", c.key + " is not a shell entry")
    assert.match(helper, new RegExp('"' + c.state + '":'), "helper cannot probe " + c.state)
  }
})

test("toggle interaction needs a known state and leaves Space to the search field", () => {
  assert.match(qml,
    /if \(r\.payload\.stateId && root\.toggleStates\[r\.payload\.stateId\] !== undefined\)/)
  assert.doesNotMatch(qml, /event\.key === Qt\.Key_Space/)
  assert.match(qml, /id: toggleReconcile\s+interval: 2500/)
})

test("argvId collapses the menu spelling of a command onto the catalogue one", () => {
  assert.equal(Commands.argvId(["omarchy", "toggle", "nightlight"]), "omarchy-toggle-nightlight")
  assert.equal(Commands.argvId(["omarchy-toggle-nightlight"]), "omarchy-toggle-nightlight")
  assert.equal(Commands.argvId(["omarchy-audio-output-volume", "mute-toggle"]),
    Commands.argvId(["omarchy", "audio", "output", "volume", "mute-toggle"]))
  assert.equal(Commands.argvId(null), "")
  assert.equal(Commands.argvId([]), "")
})

test("fromPlugins keeps curated entries, skips itself and deduplicates plugin IDs", () => {
  const plugins = [
    { id: "test.panel", name: "Zebra Panel" },
    { id: "test.menu", name: "Alpha Menu" },
    { id: "test.panel", name: "Duplicate" },
    { id: "omarchy.emojis", name: "Curated" },
    { id: "io.github.maajix.spotlight", name: "Spotlight" },
    { id: "constructor", name: "Prototype Name" },
    { id: "theme", name: "Theme Panel" }
  ]
  const entries = Commands.fromPlugins(plugins, "io.github.maajix.spotlight")
  assert.deepEqual(entries.map(c => c.id), ["test.menu", "constructor", "theme", "test.panel"])
  const panel = entries[3]
  assert.equal(panel.kind, "summon")
  assert.equal(panel.icon, "🧩")
  assert.equal(panel.image, undefined)
  assert.ok(panel.keywords.includes("test panel"))
  assert.deepEqual(Commands.fromPlugins(null), [])
  assert.deepEqual(Commands.fromPlugins({}), [])
})

test("QML discovers plugins and dispatches plugin and appearance actions through the helper", () => {
  const pluginsProc = { running: false }, pluginSummonProc = { running: false }
  let rebuilds = 0, dismissed = false, executed = null
  const root = {
    // This is the installed third-party facade: no pluginRegistry property,
    // and cross-plugin calls are forbidden.
    shell: { summon: () => assert.fail("scoped summon used"),
      toggle: () => assert.fail("scoped toggle used") },
    pluginId: "io.github.maajix.spotlight", opened: true,
    pluginCommands: [{ id: "old.plugin" }], menuCommands: [], curatedCommands: Commands.commands(),
    maxHelperPayloadChars: 524288, maxAppCandidates: 512, usage: {},
    helperArgv: args => ["python3", "/helper"].concat(args),
    rebuild: () => { rebuilds++ }, row: r => r,
    bumpUsage: () => {}, dismiss: () => { dismissed = true }
  }
  const context = vm.createContext({ root, pluginsProc, pluginSummonProc, Commands,
    Fuzzy: require("../lib/Fuzzy.js"), Frecency: require("../lib/Frecency.js"),
    Query: require("../lib/Query.js"), Util: { execArgv: argv => { executed = Array.from(argv) } } })
  for (const name of ["helperReply", "refreshPluginCommands", "loadPluginCommands", "commandMatch", "commandRows", "activate"]) {
    const source = qml.match(new RegExp("  function " + name + "\\([^]*?\n  \\}"))[0]
    vm.runInContext(source, context)
    root[name] = context[name]
  }
  root.refreshPluginCommands()
  assert.equal(root.pluginCommands.length, 0)
  assert.equal(pluginsProc.running, true)
  assert.deepEqual(Array.from(pluginsProc.command), ["python3", "/helper", "read-plugins"])
  root.loadPluginCommands(JSON.stringify({ ok: true, plugins: [
    { id: "test.panel", name: "My Panel" }, { id: root.pluginId, name: "Spotlight" }
  ] }))
  assert.equal(rebuilds, 1)
  root.rows = root.commandRows("my panel", false, false)
  assert.equal(root.rows.length, 1)
  assert.equal(root.rows[0].accessory, "Plugin")
  assert.equal(root.rows[0].primaryLabel, "Open")
  root.activate(0, false)
  assert.equal(dismissed, true)
  assert.equal(pluginSummonProc.running, true)
  assert.deepEqual(Array.from(pluginSummonProc.command),
    ["python3", "/helper", "summon-plugin", "test.panel"])
  root.loadPluginCommands('{"ok":false,"error":"offline"}')
  assert.equal(root.pluginCommands.length, 0)
  root.loadPluginCommands("not JSON")
  assert.equal(root.pluginCommands.length, 0)

  for (const [title, picker] of [["Change Theme", "theme"],
    ["Change Background", "background"], ["Change Font", "font"]]) {
    dismissed = false
    root.rows = root.commandRows(title.toLowerCase(), false, false)
    assert.equal(root.rows[0].title, title)
    root.activate(0, false)
    assert.equal(dismissed, true)
    assert.deepEqual(executed, ["python3", "/helper", "open-appearance-menu", picker])
  }
})

test("one list decides which rows take a second Enter", () => {
  const confirmed = entries.filter(c => Commands.needsConfirm("cmd:" + c.key, c.argv)).map(c => c.key)
  assert.deepEqual(confirmed, ["ses.logout", "ses.reboot", "ses.off"])
  assert.ok(entries.every(c => c.confirm === undefined), "a flag beside the list")
  for (const [key, argv, expected] of [
    ["reminder.clear", ["omarchy", "reminder", "clear"], true],
    ["cmd:menu:trigger.reminder.clear", ["omarchy-reminder", "clear"], true],
    ["cmd:menu:trigger.reminder.show", ["omarchy-reminder", "show"], false],
    ["cmd:menu:update.config.tmux", ["omarchy-anything"], true],
    ["menu:update.channel.edge", null, true],
    ["menu:install.development.docker-dbs", null, true],
    ["cmd:menu:remove.gaming.steam", null, true],
    ["cmd:menu:remove.factory-reset", null, true],
    ["cmd:menu:install.style.font.fira", null, true],
    ["cmd:menu:install.package", null, false],
    ["menu:remove.package", null, false],
    ["menu:remove.gaming.vibes", null, false],
    ["cmd:menu:appearance.branding.about.default", ["omarchy-branding-about", "reset"], true],
    ["menu:appearance.branding.screensaver.default", ["omarchy-branding-screensaver", "reset"], true],
    ["menu:appearance.branding.about.text", ["omarchy-branding-about", "text"], false],
    ["menu:update.process.shell", ["omarchy-restart-shell"], false],
    ["menu:system.shutdown", ["omarchy", "system", "shutdown"], true],
    ["menu:system.logout", null, true],
    ["menu:system.lock", ["omarchy", "system", "lock"], false],
    // The same commands under an id of the user's own, in every spelling.
    ["menu:custom.off", "omarchy system shutdown", true],
    ["menu:custom.off", ["omarchy-system", "shutdown"], true],
    ["menu:custom.off", "sleep 1;  omarchy  system reboot", true],
    ["menu:custom.off", ["omarchy-launch-floating-terminal-with-presentation", "omarchy-system logout"], true],
    ["menu:custom.off", "systemctl --no-wall poweroff", true],
    ...["poweroff", "reboot", "shutdown now", "sudo /usr/bin/reboot", "halt -p", "omarchy logout", "omarchy system firmware",
      "sh -c 'sleep 5 && poweroff'", "systemctl isolate poweroff.target", "systemctl soft-reboot", "uwsm stop", "hyprshutdown",
      "hyprctl dispatch exit", "hyprctl dispatch 'hl.dsp.exit()'", "loginctl terminate-user me"
    ].map(command => ["menu:custom.off", command, true]),
    ...["omarchy update firmware", "omarchy system stats", "systemctl suspend", "hyprctl dispatch workspace 1", "uwsm app -- foot",
      "notify-send rebooted", "omarchy-hw-asphalt"
    ].map(command => ["menu:custom.other", command, false]),
    ["menu:custom.reset", "omarchy refresh hyprland", true],
    ["menu:custom.reset", "omarchy-setup-factory-reset", true],
    ["menu:custom.reset", ["omarchy-reinstall-configs"], true],
    ["menu:custom.reset", "omarchy branding about reset", true],
    ["menu:custom.channel", "omarchy channel set edge", true],
    ["menu:custom.steam", "omarchy install gaming steam", true],
    ["menu:custom.steam", ["omarchy-remove-gaming-steam"], true],
    ["menu:custom.vim", "omarchy pkg drop vim", true],
    ["menu:custom.pick", "omarchy pkg install", false],
    // Pickers on their own; with an argument they delete it without asking.
    ["menu:remove.theme", ["omarchy-theme-remove"], false],
    ["menu:remove.theme", "omarchy-theme-remove tokyo-night", true],
    ["menu:custom.theme", "omarchy theme remove tokyo-night", true],
    ["menu:custom.theme", "omarchy-theme-remove; true", false],
    ["menu:custom.lock", "omarchy system lock", false],
    ["menu:custom.channel", "omarchy channel current", false],
    ["menu:custom.mine", "my-omarchy-remove-things", false],
    ["file:/menu:install.x", null, false],
    ["", undefined, false]
  ]) assert.equal(Commands.needsConfirm(key, argv), expected, key)
})
