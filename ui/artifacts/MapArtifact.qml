import QtQuick
import Quickshell.Io
import QtQuick.Layouts
import qs.Commons
import "../components"

ColumnLayout {
  id: map
  required property var artifact
  required property SpotlightPalette chrome
  signal openRequested(string url)
  spacing: Style.space(9)

  readonly property real latitude: artifact.latitude
  readonly property real longitude: artifact.longitude
  readonly property int zoom: artifact.zoom
  property bool approved: false
  onArtifactChanged: approved = false
  Loader {
    id: request
    active: map.approved
    visible: false
    sourceComponent: Item {
      id: result
      property string thumbnail: ""
      property bool finished: false
      Process {
        id: fetcher
        // The approved location goes over stdin; a process listing shows only
        // the command name.
        command: ["python3", decodeURIComponent(String(Qt.resolvedUrl("../../bin/spotlight-helper")).replace(/^file:\/\//, "")),
                  "map-preview"]
        Component.onCompleted: {
          fetcher.stdinEnabled = true
          fetcher.running = true
          fetcher.write(JSON.stringify({ latitude: map.latitude, longitude: map.longitude, zoom: map.zoom }))
          fetcher.stdinEnabled = false
        }
        stdout: StdioCollector {
          onStreamFinished: {
            try {
              const reply = JSON.parse(text)
              if (reply.ok && reply.thumbnail)
                result.thumbnail = "data:image/jpeg;base64," + reply.thumbnail
            } catch (error) {
              result.thumbnail = ""
            } finally {
              result.finished = true
            }
          }
        }
      }
    }
  }
  readonly property string openUrl: "https://www.openstreetmap.org/?mlat=" + latitude
    + "&mlon=" + longitude + "#map=" + zoom + "/" + latitude + "/" + longitude

  Rectangle {
    id: preview
    Layout.fillWidth: true
    implicitHeight: 300
    radius: 18
    color: map.chrome.surface
    border.width: 1
    border.color: map.chrome.lineHot
    clip: true

    Image {
      id: mapImage
      objectName: "map-preview-image"
      anchors.fill: parent
      anchors.margins: 8
      source: request.item ? request.item.thumbnail : ""
      sourceSize: Qt.size(720, 300)
      fillMode: Image.PreserveAspectFit
      asynchronous: true
      cache: false
    }

    Text {
      anchors.centerIn: parent
      visible: map.approved && mapImage.status !== Image.Ready
      text: (mapImage.status === Image.Error || (request.item && request.item.finished && !request.item.thumbnail)) ? "Map preview unavailable" : "Loading map…"
      color: map.chrome.secondary
      font.family: "sans-serif"
      font.pixelSize: Style.font.body
    }

    MouseArea {
      anchors.fill: parent
      enabled: mapImage.source !== ""
      cursorShape: Qt.PointingHandCursor
      onClicked: map.openRequested(map.openUrl)
    }

    Column {
      anchors.centerIn: parent
      spacing: Style.space(8)
      visible: !map.approved

      Text {
        text: "Loading a preview sends these coordinates to mapmap.ai"
        textFormat: Text.PlainText
        color: map.chrome.secondary
        font.family: "sans-serif"
        font.pixelSize: Style.font.body
      }
      TextButton {
        anchors.horizontalCenter: parent.horizontalCenter
        chrome: map.chrome
        text: "Load map preview"
        Accessible.role: Accessible.Button
        Accessible.name: "Load map preview from mapmap.ai"
        onClicked: map.approved = true
      }
    }

    Rectangle {
      anchors { left: parent.left; top: parent.top; margins: 20 }
      width: Math.min(preview.width - 40, titleText.implicitWidth + 34)
      height: 44
      radius: 12
      color: map.chrome.surface
      border.width: 1
      border.color: map.chrome.lineHot

      RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 12
        anchors.rightMargin: 12
        spacing: 8
        Text {
          text: "󰍎"
          color: map.chrome.accentInk
          font.family: map.chrome.fontFamily
          font.pixelSize: Style.font.subtitle + 2
        }
        Text {
          id: titleText
          Layout.fillWidth: true
          text: map.artifact.title
          textFormat: Text.PlainText
          color: map.chrome.foreground
          font.family: "sans-serif"
          font.pixelSize: Style.font.subtitle
          font.bold: true
          elide: Text.ElideRight
        }
      }
    }

  }

  RowLayout {
    Layout.fillWidth: true
    spacing: Style.space(8)

    Text {
      Layout.fillWidth: true
      text: map.latitude.toFixed(4) + "°, " + map.longitude.toFixed(4) + "°"
      color: map.chrome.dim
      font.family: map.chrome.fontFamily
      font.pixelSize: Style.font.caption
    }

    TextButton {
      chrome: map.chrome
      text: "Open in OpenStreetMap ↗"
      color: map.chrome.accentInk
      font.family: "sans-serif"
      onClicked: map.openRequested(map.openUrl)
    }
  }
}
