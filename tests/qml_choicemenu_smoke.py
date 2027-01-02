"""Choice menus: long names scroll to their end, and typing filters."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SHOT = os.environ.get("SPOTLIGHT_MENU_SHOT", "")
with tempfile.TemporaryDirectory(prefix="spotlight-choicemenu-") as directory:
    directory = Path(directory)
    (directory / "Commons").symlink_to("/usr/share/omarchy/shell/Commons")
    (directory / "Ui").symlink_to("/usr/share/omarchy/shell/Ui")
    (directory / "ui").symlink_to(ROOT / "ui")
    (directory / "lib").symlink_to(ROOT / "lib")
    (directory / "shell.qml").write_text('''import Quickshell
import QtQuick
import QtQuick.Window
import QtTest
import "ui/components"
ShellRoot {
  id: root
  property int phase: 0
  property string shot: "''' + SHOT + '''"
  function texts(item, out) {
    if (item.scrolling !== undefined && item.overflow !== undefined) out.push(item)
    for (var i = 0; i < item.children.length; i++) root.texts(item.children[i], out)
    return out
  }
  function find(text, scrolling) {
    return root.texts(window.contentItem, []).filter(function(item) {
      return item.text === text && item.scrolling === scrolling
    })[0]
  }
  function check(ok, message) { if (!ok) throw new Error(message) }
  property var picked: []
  function shown() {
    return root.texts(window.contentItem, []).slice(1).filter(function(item) { return item.visible }).map(function(item) { return item.text })
  }
  function highlighted() {
    return root.texts(window.contentItem, []).slice(1).filter(function(item) { return item.visible && item.active })
      .map(function(item) { return item.text }).join()
  }
  function pointAt(text, dx) {
    var row = root.texts(window.contentItem, []).slice(1).filter(function(item) { return item.text === text })[0]
    keys.mouseMove(row, 20 + dx, 5)
  }
  function type(text) { for (var i = 0; i < text.length; i++) keys.keyClick(text[i]) }
  TestCase { id: keys; when: false }
  Window {
    id: window
    width: 300; height: 360; visible: true
    color: "#1f1f28"
    ChoiceMenu {
      id: menu
      x: 20; y: 20
      reduceMotion: true
      value: "long-a"
      options: [{ value: "short", label: "glm-5.3" },
        { value: "long-a", label: "opencode-go/deepseek-v4.1-flash" },
        { value: "long-b", label: "opencode-go/deepseek-v4.1-reasoner" }]
      onChanged: function(value) { root.picked.push(value) }
    }
  }
  Timer {
    interval: 700; running: true; repeat: true
    onTriggered: {
      try {
        var a = "opencode-go/deepseek-v4.1-flash", b = "opencode-go/deepseek-v4.1-reasoner"
        if (root.phase === 0) {
          root.check(!root.find(a, true), "An idle menu scrolls")
          menu.forceActiveFocus()
        } else if (root.phase === 1) {
          var closed = root.find(a, true)
          root.check(closed, "The focused menu does not scroll its long name")
          root.check(closed.children[0].x === -closed.overflow, "The name does not reach its end")
          for (var i = 0; i < menu.children.length; i++)
            if (menu.children[i].containsMouse !== undefined) menu.children[i].clicked(null)
        } else if (root.phase === 2) {
          root.check(root.texts(window.contentItem, []).filter(function(item) { return item.scrolling }).length === 1,
            "Only the selected row may scroll")
          root.check(root.find(a, true), "The selected row does not scroll")
          root.check(root.find(b, false) && root.find(b, false).children[0].x === 0, "Another row moved")
          root.check(!root.find("glm-5.3", true), "A name that fits scrolls")
          if (root.shot) window.contentItem.grabToImage(function(result) { result.saveToFile(root.shot) })
        } else if (root.phase === 3) {
          root.type("reas deep")
        } else if (root.phase === 4) {
          root.check(root.shown().join() === b, "Typing did not filter: " + root.shown())
          if (root.shot) window.contentItem.grabToImage(function(result) { result.saveToFile(root.shot) })
        } else if (root.phase === 5) {
          keys.keyClick(Qt.Key_Return)
        } else if (root.phase === 6) {
          root.check(root.picked.join() === "long-b", "Enter did not pick the match: " + root.picked)
          root.check(root.shown().length === 0, "Picking left the menu open")
          // A letter on the closed menu opens it and starts the filter.
          root.type("g")
        } else if (root.phase === 7) {
          root.type("lm")
        } else if (root.phase === 8) {
          root.check(root.shown().join() === "glm-5.3", "The opening letter was lost: " + root.shown())
          root.type("zzz")
          keys.keyClick(Qt.Key_Return)
        } else if (root.phase === 9) {
          root.check(root.picked.length === 1, "Enter picked something without a match")
          keys.keyClick(Qt.Key_Escape)
        } else if (root.phase === 10) {
          root.check(root.shown().length === 3, "Escape did not clear the filter first: " + root.shown())
          keys.keyClick(Qt.Key_Escape)
        } else if (root.phase === 11) {
          root.check(root.shown().length === 0, "The second Escape did not close the menu")
          // A pointer resting on the list must not take the choice from the keyboard.
          keys.keyClick(Qt.Key_Return)
        } else if (root.phase === 12) {
          // On the second row, where the filter below puts the other model.
          root.pointAt(a, 0)
          root.pointAt(a, 4)
        } else if (root.phase === 13) {
          root.check(root.highlighted() === a, "Moving the pointer did not select its row: " + root.highlighted())
          root.type("deep")
        } else if (root.phase === 14) {
          root.check(root.shown().join() === a + "," + b, "Typing did not filter: " + root.shown())
          root.check(root.highlighted() === a, "The resting pointer took the selection: " + root.highlighted())
          keys.keyClick(Qt.Key_Return)
        } else if (root.phase === 15) {
          root.check(root.picked.join() === "long-b,long-a", "Enter picked the row under the pointer: " + root.picked)
          keys.keyClick(Qt.Key_Return)
        } else if (root.phase === 16) {
          // A click counts even when the pointer has not moved since the menu opened.
          var row = root.find("glm-5.3", false)
          keys.mouseClick(row, 10, 5)
        } else if (root.phase === 17) {
          root.check(root.picked.join() === "long-b,long-a,short", "A click picked another row: " + root.picked)
          // A model list or a saved setting may arrive while the menu is open.
          keys.keyClick(Qt.Key_Return)
        } else if (root.phase === 18) {
          keys.keyClick(Qt.Key_Down)
          root.check(root.highlighted() === b, "Down did not move the selection: " + root.highlighted())
          menu.options = menu.options.slice()
        } else if (root.phase === 19) {
          root.check(root.highlighted() === b, "New options moved the selection: " + root.highlighted())
          keys.keyClick(Qt.Key_Return)
        } else if (root.phase === 20) {
          root.check(root.picked.join() === "long-b,long-a,short,long-b", "Enter picked another row: " + root.picked)
        } else {
          console.log("CHOICEMENU_SMOKE_OK")
          Qt.quit()
        }
        root.phase++
      } catch (error) { console.error(error); Qt.quit() }
    }
  }
}
''')
    (directory / "runtime").mkdir(mode=0o700)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QPA_PLATFORMTHEME="",
               QT_STYLE_OVERRIDE="Fusion", XDG_RUNTIME_DIR=str(directory / "runtime"))
    result = subprocess.run(["quickshell", "-p", str(directory / "shell.qml")],
                            env=env, capture_output=True, text=True, timeout=30)
    output = result.stdout + result.stderr
    assert result.returncode == 0 and "CHOICEMENU_SMOKE_OK" in output, output
    assert not any(error in output for error in ("Error:", "Unable to assign", "Binding loop")), output
    print("Long names scroll, and typing filters, picks and clears")
