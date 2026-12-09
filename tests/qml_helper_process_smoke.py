"""A helper run that replaces one still exiting receives its own operands.

Run: python3 tests/qml_helper_process_smoke.py
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="spotlight-helper-process-") as directory:
    directory = Path(directory)
    helper = directory / "helper.py"
    # The first run is still working when the next keystroke replaces it.
    helper.write_text("import sys, time\ndata = sys.stdin.read()\nif 'slow' in data: time.sleep(5)\nprint(data)\n")
    (directory / "ui").symlink_to(ROOT / "ui")
    (directory / "shell.qml").write_text('''import Quickshell
import QtQuick
import Quickshell.Io
import "ui/components"
ShellRoot {
  id: root
  property string output: ""
  readonly property var command: ["python3", "''' + str(helper) + '''"]
  HelperProcess {
    id: helper
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.output += text
    }
  }
  Timer {
    property int stage: 0
    interval: 300
    repeat: true
    running: true
    onTriggered: {
      if (stage === 0) {
        helper.run(root.command, ["slow"])
      } else if (stage === 1) {
        helper.running = false
        helper.run(root.command, ["fast"])
      } else if (root.output.trim() === '["fast"]' && !helper.running) {
        console.log("HELPER_PROCESS_SMOKE_OK")
        Qt.quit()
      } else if (stage > 12) {
        console.log("HELPER_PROCESS_SMOKE_FAIL replacement run got " + JSON.stringify(root.output) + ", running " + helper.running)
        Qt.quit()
      }
      stage++
    }
  }
}
''')
    (directory / "runtime").mkdir(mode=0o700)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_RUNTIME_DIR=str(directory / "runtime"))
    try:
        result = subprocess.run(["quickshell", "-p", str(directory / "shell.qml")], env=env,
                                capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired as expired:
        raise SystemExit("timed out: " + str(expired.stdout or "")[-2000:])
    output = result.stdout + result.stderr
    if (result.returncode or "HELPER_PROCESS_SMOKE_OK" not in output
            or any(marker in output for marker in ("TypeError:", "ReferenceError:", "Unable to assign", "Invalid property"))):
        raise SystemExit(output[-3000:])
    print("A replaced helper run received its own operands over stdin")
