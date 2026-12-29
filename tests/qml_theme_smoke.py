"""Every card follows the theme, live. SPOTLIGHT_THEME_SHOTS=<dir> also saves a PNG per theme and panel."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
THEMES = Path("/usr/share/omarchy/themes")
SHOTS = os.environ.get("SPOTLIGHT_THEME_SHOTS", "")
NAMES = os.environ.get("SPOTLIGHT_THEMES", "tokyo-night,catppuccin-latte").split(",")
fixtures = json.loads((ROOT / "tests/artifact-fixtures.json").read_text())
fixtures.append({"type": "map", "title": "Test location", "latitude": 52.52, "longitude": 13.405, "zoom": 12})
answer = {"kind": "answer", "artifacts": [], "commands": [{"command": "omarchy theme list", "explanation": "List themes"}],
          "text": "Use `omarchy theme set` or read [the manual](https://example.org/).\n\n```bash\nomarchy theme list\n```"}

with tempfile.TemporaryDirectory(prefix="spotlight-theme-") as directory:
    directory = Path(directory)
    # A home of its own: the user's active theme is neither read nor changed.
    current = directory / "home/.local/state/omarchy/current/theme"
    current.mkdir(parents=True)
    (current / "colors.toml").write_text((THEMES / NAMES[0] / "colors.toml").read_text())
    for name in ("ui", "lib"):
        (directory / name).symlink_to(ROOT / name)
    (directory / "Commons").symlink_to("/usr/share/omarchy/shell/Commons")
    (directory / "Ui").symlink_to("/usr/share/omarchy/shell/Ui")
    (directory / "shell.qml").write_text('''import Quickshell
import Quickshell.Io
import QtQuick
import QtQuick.Window
import qs.Commons
import qs.Commons as Commons
import "ui/artifacts"
import "ui/components"
import "ui/panels"
import "lib/ThemeColors.js" as ThemeColors
ShellRoot {
  id: root
  property var themes: ''' + json.dumps([[name, (THEMES / name / "colors.toml").read_text()] for name in NAMES]) + '''
  property string shots: ''' + json.dumps(SHOTS) + '''
  property int step: 0
  property int saving: 0
  property var seen: []
  function shoot(item, name) {
    if (!root.shots) return
    root.saving++
    item.grabToImage(function(result) {
      if (!result.saveToFile(root.shots + "/" + name + ".png")) console.log("SHOT_FAILED", name)
      root.saving--
    })
  }
  FileView { id: themeFile; path: Commons.Color.currentThemePath + "/colors.toml"; blockWrites: true }
  Window {
    width: 2300; height: 5200; visible: true
    color: Commons.Color.menu.background
    Rectangle {
      id: sheet
      width: 1480; height: 5200
      color: Commons.Color.menu.background
      Flow {
        width: parent.width; height: parent.height
        flow: Flow.TopToBottom
        spacing: 20
        Repeater {
          id: cards
          model: ''' + json.dumps(fixtures) + '''
          delegate: ArtifactHost {
            required property var modelData
            width: 714; height: implicitHeight
            artifact: modelData
            checklistCompleted: [0]
            chrome: ai.chrome
          }
        }
      }
    }
    Rectangle {
      id: panels
      x: 1500; width: 780; height: 2100
      color: Commons.Color.menu.background
      AiPanel { id: ai; width: 760; height: 460; result: (''' + json.dumps(answer) + ''') }
      SettingsPanel { id: settings; y: 480; x: 20; width: 700; availableHeight: 700; settings: ({ searchEngine: "g", maxResults: 20, maxApps: 8, maxSuggestions: 4, verticalPosition: 50, horizontalPosition: 50, cardOpacity: 0.60, aiEnabled: true, aiProvider: "claude" }) }
      SetupTour { y: 1220; x: 20; width: 700 }
    }
  }
  Timer {
    interval: 500; running: true; repeat: true
    onTriggered: {
      if (root.saving) return
      var index = Math.floor(root.step / 3), theme = root.themes[index]
      if (index === root.themes.length) {
        console.log("THEME_SMOKE_OK", root.seen.join(","))
        Qt.quit()
        return
      }
      // The middle tick lets the controls' colour fades finish before the shot.
      var phase = root.step++ % 3
      if (phase === 1) return
      if (phase === 0) {
        // The same order as omarchy theme set: files first, then the shell.
        themeFile.setText(theme[1])
        Commons.Color.loadColors(theme[1])
        Commons.Color.loadShell("")
        root.check(theme)
        return
      }
      root.shoot(sheet, theme[0] + "-cards")
      root.shoot(panels, theme[0] + "-panels")
    }
  }
  // Called in the turn that switched, so a late reread cannot pass.
  function check(theme) {
    var expected = ThemeColors.tokens(Object.assign(ThemeColors.parse(theme[1]), {
      foreground: Commons.Color.foreground, background: Commons.Color.background, accent: Commons.Color.accent,
      warning: Commons.Color.warning, urgent: Commons.Color.urgent }))
    for (var role of ["surface", "dim", "accentInk", "accentLabel", "success", "warning", "error"])
      if (String(ai.chrome[role]) !== (role === "accentLabel" ? expected.background : expected[role]))
        throw new Error(role + " did not follow " + theme[0] + ": " + ai.chrome[role])
    root.seen = root.seen.concat(theme[0])
  }
}
''')
    (directory / "runtime").mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(directory / "home"), QT_QPA_PLATFORM="offscreen", QT_QPA_PLATFORMTHEME="",
               QT_STYLE_OVERRIDE="Fusion", XDG_RUNTIME_DIR=str(directory / "runtime"))
    result = subprocess.run(["quickshell", "-p", str(directory / "shell.qml")], env=env,
                            capture_output=True, text=True, timeout=30)
    output = result.stdout + result.stderr
    if (result.returncode or "THEME_SMOKE_OK " + ",".join(NAMES) not in output
            or any(marker in output for marker in ("Error:", "Unable to assign", "Binding loop", "SHOT_FAILED"))):
        raise SystemExit(output)
    print(f"{len(fixtures)} cards and the panels followed {' and '.join(NAMES)} without a reload")
