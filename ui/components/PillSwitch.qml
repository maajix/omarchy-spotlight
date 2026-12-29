import QtQuick
import qs.Commons
import qs.Commons as Commons

// Colours come from the caller rather than the theme: the tour paints on the
// card and the result list on the menu palette, which are different tokens.
Item {
  id: sw

  property bool checked: false
  property color accent: Commons.Color.accent
  property color foreground: Commons.Color.foreground
  property color knobOn: Commons.Color.background

  implicitWidth: Style.space(40)
  implicitHeight: Style.space(22)

  Rectangle {
    anchors.fill: parent
    radius: height / 2
    color: sw.checked ? sw.accent : Util.alpha(sw.foreground, 0.18)

    Behavior on color { ColorAnimation { duration: 120 } }

    Rectangle {
      width: parent.height - Style.space(6)
      height: width
      radius: width / 2
      anchors.verticalCenter: parent.verticalCenter
      x: sw.checked ? parent.width - width - Style.space(3) : Style.space(3)
      color: sw.checked ? sw.knobOn : Util.alpha(sw.foreground, 0.75)

      Behavior on x { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
      Behavior on color { ColorAnimation { duration: 120 } }
    }
  }
}
