const assert = require("node:assert/strict")
const { spawnSync } = require("node:child_process")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const test = require("node:test")

const source = fs.readFileSync(path.join(__dirname, "../Spotlight.qml"), "utf8")
const openPath = source.match(/  function openPath\(path\) \{([\s\S]*?)\n  \}/)
assert.ok(openPath)
const openContainingFolder = source.match(/  function openContainingFolder\(path, fallbackDir\) \{([\s\S]*?)\n  \}/)
assert.ok(openContainingFolder)
const runOpenPath = new Function("openProcessComponent", "root", "console", "path", openPath[1])
const runOpenContainingFolder = new Function("openProcessComponent", "root", "console", "path", "fallbackDir", openContainingFolder[1])

function recorder() {
  const calls = { launches: [], warnings: [] }
  const component = { createObject(_parent, properties) { calls.launches.push(properties) } }
  const log = { warn(...args) { calls.warnings.push(args.join(" ")) } }
  const root = { openPath: target => runOpenPath(component, root, log, target) }
  return {
    calls,
    open: target => root.openPath(target),
    openContainingFolder: (target, dir) => runOpenContainingFolder(component, root, log, target, dir)
  }
}

test("files and folders get independent opener processes", () => {
  const { calls, open } = recorder()
  open("/home/user/Projects")
  open("/home/user/notes.md")
  assert.deepEqual(calls.launches.map(launch => launch.target), [
    "/home/user/Projects", "/home/user/notes.md"
  ])
  assert.deepEqual(calls.warnings, [])
})

test("an empty path is refused", () => {
  const { calls, open } = recorder()
  open("")
  open(undefined)
  assert.deepEqual(calls.launches, [])
  assert.equal(calls.warnings.length, 2)
})

test("gio receives a literal path and null stdio, and its exit code survives", t => {
  const bin = fs.mkdtempSync(path.join(os.tmpdir(), "spotlight-open-"))
  t.after(() => fs.rmSync(bin, { recursive: true, force: true }))
  fs.writeFileSync(path.join(bin, "gio"), `#!/bin/sh
[ "$#" -eq 3 ] && [ "$1" = open ] && [ "$2" = -- ] && [ "$3" = "$EXPECTED_PATH" ] || exit 90
for fd in 0 1 2; do
  [ "/proc/$$/fd/$fd" -ef /dev/null ] || exit 91
done
exit 37
`, { mode: 0o755 })

  const { calls, open } = recorder()
  const target = "--name with spaces 'and $(exit 1)'"
  open(target)
  const [shell, ...args] = calls.launches[0].command
  const result = spawnSync(shell, args, {
    env: { ...process.env, PATH: bin + path.delimiter + process.env.PATH, EXPECTED_PATH: target },
    stdio: "inherit",
    timeout: 5000
  })
  assert.ifError(result.error)
  assert.equal(result.status, 37)
})

test("openContainingFolder calls FileManager1 ShowItems with an encoded file URI and skips gio on success", t => {
  const bin = fs.mkdtempSync(path.join(os.tmpdir(), "spotlight-reveal-"))
  t.after(() => fs.rmSync(bin, { recursive: true, force: true }))
  fs.writeFileSync(path.join(bin, "busctl"), `#!/bin/sh
[ "$#" -eq 11 ] && [ "$1" = --user ] && [ "$2" = --timeout=3s ] && [ "$3" = call ] \\
  && [ "$4" = org.freedesktop.FileManager1 ] && [ "$5" = /org/freedesktop/FileManager1 ] \\
  && [ "$6" = org.freedesktop.FileManager1 ] && [ "$7" = ShowItems ] \\
  && [ "$8" = ass ] && [ "$9" = 1 ] && [ "\${10}" = "$EXPECTED_URI" ] && [ "\${11}" = "" ] || exit 90
for fd in 0 1 2; do
  [ "/proc/$$/fd/$fd" -ef /dev/null ] || exit 91
done
exit 0
`, { mode: 0o755 })
  fs.writeFileSync(path.join(bin, "gio"), `#!/bin/sh
exit 99
`, { mode: 0o755 })

  const { calls, openContainingFolder } = recorder()
  const target = "/home/user/100% #real? 'and $(exit 1)'.txt"
  const expectedUri = "file:///home/user/100%25%20%23real%3F%20'and%20%24(exit%201)'.txt"
  openContainingFolder(target, "/home/user")
  assert.equal(calls.launches.length, 1)
  assert.equal(calls.launches[0].target, "/home/user")
  const [shell, ...args] = calls.launches[0].command
  const result = spawnSync(shell, args, {
    env: { ...process.env, PATH: bin + path.delimiter + process.env.PATH, EXPECTED_URI: expectedUri },
    stdio: "inherit",
    timeout: 5000
  })
  assert.ifError(result.error)
  assert.equal(result.status, 0)
})

test("openContainingFolder strips trailing slashes and falls back to gio open when busctl fails", t => {
  const bin = fs.mkdtempSync(path.join(os.tmpdir(), "spotlight-reveal-fallback-"))
  t.after(() => fs.rmSync(bin, { recursive: true, force: true }))
  fs.writeFileSync(path.join(bin, "busctl"), `#!/bin/sh
[ "\${10}" = "file:///home/user/Downloads" ] || exit 90
exit 1
`, { mode: 0o755 })
  fs.writeFileSync(path.join(bin, "gio"), `#!/bin/sh
[ "$#" -eq 3 ] && [ "$1" = open ] && [ "$2" = -- ] && [ "$3" = "$EXPECTED_DIR" ] || exit 90
for fd in 0 1 2; do
  [ "/proc/$$/fd/$fd" -ef /dev/null ] || exit 91
done
exit 41
`, { mode: 0o755 })

  const { calls, openContainingFolder } = recorder()
  openContainingFolder("/home/user/Downloads/", "")
  assert.equal(calls.launches[0].target, "/home/user")
  const [shell, ...args] = calls.launches[0].command
  const result = spawnSync(shell, args, {
    env: { ...process.env, PATH: bin + path.delimiter + process.env.PATH, EXPECTED_DIR: "/home/user" },
    stdio: "inherit",
    timeout: 5000
  })
  assert.ifError(result.error)
  assert.equal(result.status, 41)
})

test("openContainingFolder falls back directly to openPath for root, relative or empty paths", () => {
  const { calls, openContainingFolder } = recorder()
  openContainingFolder("/", "/")
  openContainingFolder("relative/file.txt", "/home/user")
  openContainingFolder("", "/home/user")
  openContainingFolder("", "")
  assert.deepEqual(calls.launches.map(launch => launch.target), ["/", "/home/user", "/home/user"])
  for (const launch of calls.launches)
    assert.doesNotMatch(launch.command[2], /busctl/)
  assert.equal(calls.warnings.length, 1)
})

test("secondary activation of a file row opens its containing folder focused on the item", () => {
  const activate = source.match(/  function activate\(index, secondary\) \{([\s\S]*?)\n  \}/)
  assert.ok(activate)
  const runActivate = new Function("root", "Query", "Frecency", "Util", "index", "secondary", activate[1])
  const events = []
  const root = {
    rows: [{ kind: "file", payload: { path: "/home/user/notes.md", dir: "/home/user" } }],
    dismiss() { events.push(["dismiss"]) },
    bumpUsage() {},
    openPath(target) { events.push(["openPath", target]) },
    openContainingFolder(target, dir) { events.push(["openContainingFolder", target, dir]) }
  }
  runActivate(root, { isView: () => false }, {}, {}, 0, false)
  runActivate(root, { isView: () => false }, {}, {}, 0, true)
  assert.deepEqual(events, [
    ["dismiss"], ["openPath", "/home/user/notes.md"],
    ["dismiss"], ["openContainingFolder", "/home/user/notes.md", "/home/user"]
  ])
})
