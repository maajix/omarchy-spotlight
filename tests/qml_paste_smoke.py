"""Paste into Spotlight's fields goes through the bounded helper read.

Run: python3 tests/qml_paste_smoke.py
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="spotlight-paste-") as directory:
    directory = Path(directory)
    (directory / "bin").mkdir()
    calls = directory / "calls"
    # Stands in for the helper: records argv, answers with more text than any
    # field accepts. The real helper already caps it; the field trims again.
    (directory / "bin/spotlight-helper").write_text(
        "import json, sys\n"
        "open(" + repr(str(calls)) + ", 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print(json.dumps({'ok': True, 'text': 'EUR and a very long tail'}))\n")
    (directory / "Commons").symlink_to("/usr/share/omarchy/shell/Commons")
    (directory / "ui").symlink_to(ROOT / "ui")
    (directory / "lib").symlink_to(ROOT / "lib")
    (directory / "shell.qml").write_text('''import Quickshell
import QtQuick
import QtQuick.Window
import "ui/components"
ShellRoot {
  id: root
  property var picked: []
  function reader(item) {
    if (typeof item.handleKey === "function") return item
    var children = item.children || []
    for (var i = 0; i < children.length; i++) {
      var found = reader(children[i])
      if (found) return found
    }
    return null
  }
  function chord(isPaste) {
    return { accepted: false, matches: function(key) { return isPaste && key === StandardKey.Paste } }
  }
  FloatingWindow {
    implicitWidth: 400
    implicitHeight: 200
    visible: true
    Column {
      CurrencyField {
        id: currency
        width: 200
        onPicked: function(code) { root.picked.push(code) }
      }
      TextInput {
        id: search
        width: 300
        height: 30
        maximumLength: 512
        text: "hello world"
        BoundedPaste { id: searchPaste; target: search }
      }
    }
  }
  Timer {
    property int stage: 0
    interval: 300
    repeat: true
    running: true
    onTriggered: {
      var paste = root.reader(currency)
      if (stage === 0) {
        if (!paste || paste.acceptedButtons !== Qt.MiddleButton)
          throw new Error("Middle-click paste must not reach Qt's own paste")
        var typed = root.chord(false)
        if (paste.handleKey(typed) || typed.accepted) throw new Error("Ordinary keys were taken")
        currency.forceActiveFocus()
        var event = root.chord(true)
        if (!paste.handleKey(event) || !event.accepted) throw new Error("Paste chord not handled")
        if (currency.text !== "") throw new Error("Clipboard read synchronously")
      } else if (stage === 1) {
        if (currency.text !== "EUR") throw new Error("Currency paste: " + currency.text)
        if (root.picked.indexOf("EUR") < 0) throw new Error("Paste did not report the edit")
        search.forceActiveFocus()
        search.select(6, 11)
        searchPaste.handleKey(root.chord(true))
      } else if (stage === 2) {
        if (search.text !== "hello EUR and a very long tail") throw new Error("Search paste: " + search.text)
        if (search.cursorPosition !== search.text.length) throw new Error("Caret not after the paste")
        // A field that lost focus while the read ran keeps its text.
        searchPaste.handleKey(root.chord(true))
        currency.forceActiveFocus()
      } else {
        if (search.text !== "hello EUR and a very long tail") throw new Error("Unfocused field was edited")
        console.log("PASTE_SMOKE_OK")
        Qt.quit()
      }
      stage++
    }
  }
}
''')
    (directory / "runtime").mkdir(mode=0o700)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QPA_PLATFORMTHEME="",
               QT_STYLE_OVERRIDE="Fusion", XDG_RUNTIME_DIR=str(directory / "runtime"))
    result = subprocess.run(["quickshell", "-p", str(directory / "shell.qml")], env=env,
                            capture_output=True, text=True, timeout=15)
    output = result.stdout + result.stderr
    if (result.returncode or "PASTE_SMOKE_OK" not in output
            or any(marker in output for marker in ("TypeError:", "ReferenceError:", "Unable to assign", "Invalid property", "Binding loop"))):
        raise SystemExit(output)
    argv = [json.loads(line) for line in calls.read_text().splitlines()]
    if argv != [["paste-text", "clipboard", "3"], ["paste-text", "clipboard", "512"], ["paste-text", "clipboard", "512"]]:
        raise SystemExit("unexpected helper calls: %r" % argv)
    print("Quickshell pasted through the bounded helper into both field types")
