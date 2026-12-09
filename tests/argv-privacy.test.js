const assert = require("node:assert/strict")
const test = require("node:test")
const fs = require("node:fs")
const path = require("node:path")

// Another local account can read any process's argv from /proc/<pid>/cmdline,
// so private operands (queries, paths, copied text) must travel over stdin.
const root = path.join(__dirname, "..")
function sources(dir) {
  return fs.readdirSync(path.join(root, dir), { withFileTypes: true }).flatMap(entry =>
    entry.isDirectory() ? sources(path.join(dir, entry.name))
      : /\.(qml|js)$/.test(entry.name) ? [[path.join(dir, entry.name), fs.readFileSync(path.join(root, dir, entry.name), "utf8")]] : [])
}
const code = [["Spotlight.qml", fs.readFileSync(path.join(root, "Spotlight.qml"), "utf8")]]
  .concat(sources("ui"), sources("lib"))

test("helper commands with private operands are never given them in argv", () => {
  for (const command of ["suggest", "files", "tldr", "browse-directory", "spotify-jam", "preview-file", "reveal-file"]) {
    for (const [name, text] of code)
      assert.doesNotMatch(text, new RegExp('(helperArgv\\(|args:\\s*)\\[\\s*"' + command + '"'), name + " passes operands to " + command)
  }
})

test("copied text and the weather location stay out of argv", () => {
  for (const [name, text] of code) {
    assert.doesNotMatch(text, /"wl-copy"\s*,/, name + " passes text to wl-copy")
    const ai = text.match(/helperArgv\(\["ai"[^\]]*\]/)
    if (ai) assert.doesNotMatch(ai[0], /weatherLocation/, name)
  }
})
