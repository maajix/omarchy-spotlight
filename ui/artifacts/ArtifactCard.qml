import QtQuick
import QtQuick.Layouts
import qs.Commons
import "../components"

Rectangle {
  id: card
  required property var artifact
  required property SpotlightPalette chrome
  default property alias contents: body.data
  property string subtitle: ""
  property string sourceUrl: ""
  property string retrievedAt: ""
  property string glyph: ""
  readonly property color secondaryText: card.chrome.secondary
  readonly property color mutedText: card.chrome.dim
  readonly property SpotlightPalette actionChrome: SpotlightPalette {
    foreground: card.chrome.foreground
    accent: card.chrome.accent
    named: card.chrome.named
    fontFamily: "sans-serif"
    rowRadius: 16
  }
  signal openRequested(string url)
  signal copyRequested(string value)

  implicitHeight: layout.implicitHeight + 40
  radius: 20
  clip: true
  gradient: card.chrome.cardGradient
  border.color: card.chrome.lineHot
  border.width: 1

  data: [Rectangle {
    anchors { right: parent.right; top: parent.top; rightMargin: -80; topMargin: -130 }
    width: 320
    height: 320
    radius: 160
    color: card.chrome.glow
  }, ColumnLayout {
    id: layout
    anchors { left: parent.left; right: parent.right; top: parent.top; margins: 20 }
    spacing: 20

    ColumnLayout {
      Layout.fillWidth: true
      spacing: 5
      RowLayout {
        Layout.fillWidth: true
        spacing: 10
        IconTile {
          visible: card.glyph !== ""
          chrome: card.actionChrome
          glyph: card.glyph
          size: 32
          radius: 10
          color: card.chrome.fillHot
        }
        ArtifactText {
          Layout.fillWidth: true
          text: card.artifact.title || ""
          font.pixelSize: Style.font.title + 3
          font.weight: Font.DemiBold
        }
      }
      ArtifactText {
        Layout.fillWidth: true
        visible: card.subtitle !== ""
        text: card.subtitle
        color: card.secondaryText
        font.pixelSize: Style.font.body
      }
    }

    ColumnLayout {
      id: body
      Layout.fillWidth: true
      spacing: 16
    }

    RowLayout {
      Layout.fillWidth: true
      visible: card.sourceUrl !== "" || card.retrievedAt !== ""
      ArtifactText {
        Layout.fillWidth: true
        text: card.retrievedAt ? "Checked " + card.retrievedAt.slice(0, 16).replace("T", " ") + " UTC" : ""
        font.pixelSize: Style.font.caption
        color: card.mutedText
      }
      TextButton {
        visible: card.sourceUrl !== ""
        chrome: card.actionChrome
        text: card.sourceUrl.split("/")[2] + " ↗"
        color: card.chrome.accentInk
        font.family: "sans-serif"
        onClicked: card.openRequested(card.sourceUrl)
      }
    }
  }]
}
