import QtQuick
import QtQuick.Layouts
import QtQuick.Effects
import Quickshell.Io
import qs.Commons
import "../components"

ArtifactCard {
  id: gallery
  glyph: "󰋩"
  subtitle: artifact.note
  property var actions: ({})
  property bool actionBusy: false
  signal imageActionRequested(string identity, string action)

  // Fetching a preview tells the image host this user's address, so nothing
  // is fetched until the user asks; a new answer asks again.
  property bool approved: false
  onArtifactChanged: approved = false
  readonly property string hosts: (artifact.images || []).map(function(image) {
    return String(image.imageUrl).split("/")[2] || ""
  }).filter(function(host, index, all) { return host && all.indexOf(host) === index }).join(", ")

  // The helper's reply is the only source of previews and action ids; ids
  // and URLs from the AI answer itself are never trusted.
  function preview(index) {
    var image = request.item ? request.item.images[index] || {} : {}
    return {
      id: /^[0-9a-f]{64}$/.test(image.id) ? image.id : "",
      previewUrl: /^file:\/\//.test(image.previewUrl) ? image.previewUrl : "",
      error: typeof image.error === "string" ? image.error : ""
    }
  }

  Loader {
    id: request
    active: gallery.approved
    visible: false
    sourceComponent: Item {
      id: result
      property var images: []
      property string error: ""
      property bool finished: false
      Process {
        id: fetcher
        command: ["python3", decodeURIComponent(String(Qt.resolvedUrl("../../bin/spotlight-helper")).replace(/^file:\/\//, "")),
                  "gallery-preview"]
        Component.onCompleted: {
          fetcher.stdinEnabled = true
          fetcher.running = true
          fetcher.write(JSON.stringify({ imageUrls: gallery.artifact.images.map(function(image) { return image.imageUrl }) }))
          fetcher.stdinEnabled = false
        }
        stdout: StdioCollector {
          onStreamFinished: {
            try {
              var reply = JSON.parse(text)
              if (reply.ok && Array.isArray(reply.images)) result.images = reply.images
              else result.error = typeof reply.error === "string" ? reply.error : ""
            } catch (error) {
              result.images = []
            } finally {
              result.finished = true
            }
          }
        }
      }
    }
  }

  RowLayout {
    Layout.fillWidth: true
    visible: !gallery.approved
    spacing: 12
    ArtifactText {
      Layout.fillWidth: true
      text: "Image previews load from " + gallery.hosts + "."
      color: gallery.secondaryText
    }
    Pill {
      chrome: gallery.actionChrome
      text: "Load previews"
      Accessible.role: Accessible.Button
      Accessible.name: "Load image previews from " + gallery.hosts
      onClicked: gallery.approved = true
    }
  }

  GridLayout {
    Layout.fillWidth: true
    columns: width < 500 ? 1 : 2
    columnSpacing: 14
    rowSpacing: 14
    Repeater {
      model: gallery.artifact.images
      delegate: Rectangle {
        id: tile
        required property var modelData
        required property int index
        readonly property var shown: gallery.preview(index)
        readonly property bool ready: shown.id !== "" && picture.status === Image.Ready
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        Layout.fillHeight: true
        implicitHeight: details.implicitHeight + 28
        radius: 16
        color: gallery.chrome.fill
        border.color: gallery.chrome.line
        ColumnLayout {
          id: details
          anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
          spacing: 10
          Rectangle {
            Layout.fillWidth: true
            implicitHeight: Math.round(width * 0.75)
            radius: 12
            color: gallery.chrome.background
            clip: true
            Image {
              id: picture
              objectName: "gallery-preview"
              anchors.fill: parent
              // Only the broker's sanitized local JPEG reaches Qt's image decoder.
              source: tile.shown.previewUrl
              sourceSize { width: 1280; height: 720 }
              fillMode: Image.PreserveAspectFit
              asynchronous: true
              visible: false
            }
            Rectangle {
              id: imageMask
              anchors.fill: parent
              radius: 12
              layer.enabled: true
              visible: false
            }
            MultiEffect {
              anchors.fill: parent
              source: picture
              maskEnabled: true
              maskSource: imageMask
              visible: picture.status === Image.Ready
            }
            ArtifactText {
              anchors { fill: parent; margins: 16 }
              horizontalAlignment: Text.AlignHCenter
              verticalAlignment: Text.AlignVCenter
              visible: picture.status !== Image.Ready
              text: !gallery.approved ? "Preview not loaded"
                : tile.shown.error || (request.item && request.item.error)
                || (picture.status === Image.Loading || !(request.item && request.item.finished) ? "Loading preview…" : "Preview unavailable")
              color: gallery.mutedText
            }
          }
          ArtifactText { Layout.fillWidth: true; text: tile.modelData.title; font.weight: Font.DemiBold; font.pixelSize: Style.font.title }
          ArtifactText { Layout.fillWidth: true; text: tile.modelData.description; color: gallery.secondaryText }
          ArtifactText { Layout.fillWidth: true; text: tile.modelData.credit; color: gallery.mutedText; font.pixelSize: Style.font.caption + 1 }
          RowLayout {
            spacing: 8
            Pill {
              chrome: gallery.actionChrome
              text: "Save"
              enabled: tile.ready && !gallery.actionBusy
              opacity: enabled ? 1 : 0.45
              Accessible.role: Accessible.Button
              Accessible.name: "Save " + tile.modelData.title
              onClicked: gallery.imageActionRequested(tile.shown.id, "save")
            }
            Pill {
              chrome: gallery.actionChrome
              text: "Apply"
              enabled: tile.ready && !gallery.actionBusy
              opacity: enabled ? 1 : 0.45
              Accessible.role: Accessible.Button
              Accessible.name: "Apply " + tile.modelData.title + " as wallpaper"
              onClicked: gallery.imageActionRequested(tile.shown.id, "apply")
            }
            TextButton {
              chrome: gallery.actionChrome
              text: "Source ↗"
              font.family: "sans-serif"
              onClicked: gallery.openRequested(tile.modelData.sourceUrl)
            }
          }
          ArtifactText {
            Layout.fillWidth: true
            text: gallery.actions[tile.shown.id] || ""
            visible: text !== ""
            color: gallery.secondaryText
            font.pixelSize: Style.font.caption + 1
          }
        }
      }
    }
  }
  ArtifactText {
    Layout.fillWidth: true
    text: "Save keeps a copy in Pictures/Spotlight. Apply saves it and changes your wallpaper. Check the source license before reuse."
    color: gallery.mutedText
    font.pixelSize: Style.font.caption + 1
  }
}
