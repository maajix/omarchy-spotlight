import QtQuick
import qs.Commons

Rectangle {
  id: pb

  property SpotlightPalette chrome: SpotlightPalette {}
  property string text: ""
  property string glyph: "󰁔"
  signal clicked()

  implicitWidth: pbLabel.implicitWidth + Style.space(36)
  implicitHeight: Style.space(36)
  radius: pb.chrome.rowRadius
  activeFocusOnTab: pb.enabled
  Keys.onSpacePressed: pb.clicked()
  Keys.onReturnPressed: pb.clicked()
  Keys.onEnterPressed: pb.clicked()
  color: (pb.activeFocus || pbMouse.containsMouse) && pb.enabled ? Util.mix(pb.chrome.accentInk, pb.chrome.foreground, 0.12) : pb.chrome.accentInk
  opacity: pb.enabled ? 1 : 0.4

  Behavior on color { ColorAnimation { duration: 100 } }

  Text {
    id: pbLabel
    anchors.centerIn: parent
    text: pb.text + "  " + pb.glyph
    color: pb.chrome.accentLabel
    font.family: pb.chrome.fontFamily
    font.pixelSize: Style.font.subtitle
    font.bold: true
  }

  MouseArea {
    id: pbMouse
    anchors.fill: parent
    hoverEnabled: true
    enabled: pb.enabled
    cursorShape: Qt.PointingHandCursor
    onClicked: pb.clicked()
  }
}
