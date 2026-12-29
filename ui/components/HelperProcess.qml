import QtQuick
import Quickshell.Io

// Another local account can read a process's argv, so the helper's operands
// travel over stdin. They are written once the process has started: a run
// that replaces one still exiting would otherwise write into the old one.
Process {
  id: helper
  property string input: ""

  function run(command, operands) {
    helper.input = JSON.stringify(operands)
    helper.command = command
    helper.stdinEnabled = true
    helper.running = true
  }

  onStarted: {
    helper.write(helper.input)
    helper.stdinEnabled = false
  }
}
