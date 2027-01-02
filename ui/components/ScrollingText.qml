import QtQuick
import qs.Commons

// One line of plain text. Text too long for its width ends in an ellipsis, and
// while `active` it scrolls to its end and back to the start, so all of it can
// be read.
Item {
  id: view

  property alias text: label.text
  property alias color: label.color
  property alias font: label.font
  property bool active: false
  property bool reduceMotion: false

  // Measured apart from the label: its own size changes when it stops eliding.
  readonly property real overflow: Math.ceil(metrics.advanceWidth) + 2 - view.width
  readonly property bool scrolling: view.active && view.visible && view.width > 0 && view.overflow > 2

  implicitWidth: Math.ceil(metrics.advanceWidth) + 2
  implicitHeight: label.implicitHeight
  clip: true

  TextMetrics {
    id: metrics
    font: label.font
    text: label.text
  }

  Text {
    id: label
    width: view.scrolling ? view.width + view.overflow : view.width
    textFormat: Text.PlainText
    elide: view.scrolling ? Text.ElideNone : Text.ElideRight
  }

  // With motion reduced the text jumps between its start and its end.
  SequentialAnimation {
    running: view.scrolling
    loops: Animation.Infinite
    onStopped: label.x = 0
    PropertyAction { target: label; property: "x"; value: 0 }
    PauseAnimation { duration: 500 }
    NumberAnimation {
      target: label
      property: "x"
      to: -view.overflow
      duration: view.reduceMotion ? 0 : Style.duration(Math.max(1, view.overflow) * 14)
    }
    PauseAnimation { duration: 1500 }
  }
}
