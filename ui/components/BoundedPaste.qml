import QtQuick
import Quickshell.Io

// Paste for Spotlight's editable fields. Qt's own paste reads the whole
// clipboard on the shell thread and only then applies maximumLength, so a
// huge or stalled clipboard owner could freeze the desktop. Here the helper
// reads at most four bytes per allowed character under a deadline in a child
// process, and the field only ever sees that bounded prefix.
//
// Place it inside the field and route the field's key presses through
// handleKey(). It also takes the middle button (primary-selection paste). A
// Controls field also needs ContextMenu.menu: null, since that menu's Paste is
// Qt's own.
MouseArea {
  id: paste
  required property Item target
  readonly property int maxChars: 4096
  readonly property string helper: decodeURIComponent(
    String(Qt.resolvedUrl("../../bin/spotlight-helper")).replace(/^file:\/\//, ""))

  anchors.fill: parent
  acceptedButtons: Qt.MiddleButton
  onPressed: {
    paste.target.forceActiveFocus()
    paste.start(true)
  }

  function handleKey(event) {
    if (!event.matches(StandardKey.Paste)) return false
    event.accepted = true
    paste.start(false)
    return true
  }

  function start(primary) {
    if (!paste.target || paste.target.readOnly || reader.running) return
    var limit = Math.max(1, Math.min(paste.maxChars, paste.target.maximumLength))
    reader.command = ["python3", paste.helper, "paste-text", primary ? "primary" : "clipboard", String(limit)]
    reader.running = true
  }

  // Lands where the caret or selection is when the text arrives, the way an
  // immediate paste would; the field's maximumLength still trims it.
  function deliver(raw) {
    var reply = null
    try { reply = JSON.parse(raw) } catch (error) { return }
    var field = paste.target
    if (!reply || !reply.ok || typeof reply.text !== "string" || !reply.text
        || !field || field.readOnly || !field.activeFocus) return
    var selected = field.selectedText.length > 0
    var at = selected ? Math.min(field.selectionStart, field.selectionEnd) : field.cursorPosition
    if (selected) field.remove(at, Math.max(field.selectionStart, field.selectionEnd))
    var before = field.text.length
    field.insert(at, reply.text)
    field.cursorPosition = at + field.text.length - before
  }

  Process {
    id: reader
    stdout: StdioCollector {
      onStreamFinished: paste.deliver(text)
    }
  }
}
