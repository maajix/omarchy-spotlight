const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const test = require("node:test")

// Quickshell's image:// providers (theme icons from Quickshell.iconPath or
// Omarchy's app library) call QIcon, which shares Qt's icon cache with the GUI
// thread and isn't safe off it: an asynchronous Image runs them on Qt Quick's
// loader thread, and the two threads crash the shell (omacom/omarchy#16176,
// quickshell-mirror/quickshell#1373). Pictures from files can stay async.
function asynchronousFor(file, imageId) {
  const qml = fs.readFileSync(path.join(__dirname, "..", file), "utf8")
  const start = qml.indexOf("id: " + imageId)
  assert.ok(start >= 0, file + " has no Image " + imageId)
  const line = qml.slice(start).match(/\n\s*asynchronous:\s*(.+)/)
  assert.ok(line, imageId + " sets no asynchronous")
  const expression = line[1].trim()
  return source => new Function("source", "return " + expression)(source)
}

const images = [
  ["Spotlight.qml", "rowImageItem"],
  ["ui/panels/PreviewPane.qml", "picture"]
]

for (const [file, imageId] of images) {
  test(imageId + " loads theme icons on the GUI thread and files off it", () => {
    const asynchronous = asynchronousFor(file, imageId)
    assert.equal(asynchronous("image://icon/application-x-executable"), false)
    assert.equal(asynchronous("image://icon/org.gnome.Nautilus?fallback=folder"), false)
    assert.equal(asynchronous("file:///usr/share/icons/hicolor/48x48/apps/firefox.png"), true)
    assert.equal(asynchronous("file:///home/user/Pictures/photo.jpg"), true)
    assert.equal(asynchronous(""), true)
  })
}
