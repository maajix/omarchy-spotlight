import QtQuick
import QtQuick.Controls
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../../lib/Choices.js" as Choices

Rectangle {
  id: menu

  property SpotlightPalette chrome: SpotlightPalette {}
  property string value: ""
  property var options: []
  property Item bounds: null
  property bool reduceMotion: false
  signal changed(string value)

  readonly property bool hot: menuMouse.containsMouse

  implicitWidth: Style.space(200)
  implicitHeight: Style.space(30)
  radius: menu.chrome.rowRadius
  activeFocusOnTab: true
  color: menu.activeFocus || menu.hot ? menu.chrome.fillHot : menu.chrome.fill
  border.width: menu.chrome.hairline
  border.color: menu.activeFocus ? menu.chrome.lineFocus
    : menu.hot ? menu.chrome.lineHot : menu.chrome.line

  function currentLabel() {
    for (var i = 0; i < menu.options.length; i++)
      if (menu.options[i].value === menu.value) return menu.options[i].label
    return menu.value
  }

  function indexOfValue() {
    for (var i = 0; i < popup.choices.length; i++)
      if (popup.choices[i].value === menu.value) return i
    return 0
  }

  Keys.onPressed: function(event) {
    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
        || event.key === Qt.Key_Space || event.key === Qt.Key_Down) {
      popup.opened ? popup.close() : popup.open()
      event.accepted = true
    } else if (event.text > " " && event.text !== "\u007f"
        && !(event.modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))) {
      popup.typed = event.text
      popup.open()
      event.accepted = true
    }
  }

  ScrollingText {
    active: (menu.hot || menu.activeFocus) && !popup.opened
    reduceMotion: menu.reduceMotion
    anchors { left: parent.left; right: chevron.left; verticalCenter: parent.verticalCenter }
    anchors.leftMargin: Style.space(12)
    anchors.rightMargin: Style.space(8)
    text: menu.currentLabel()
    color: menu.chrome.foreground
    font.family: menu.chrome.fontFamily
    font.pixelSize: Style.font.body
  }

  Text {
    id: chevron
    anchors { right: parent.right; verticalCenter: parent.verticalCenter }
    anchors.rightMargin: Style.space(10)
    text: "󰅀"
    color: menu.chrome.dim
    font.family: menu.chrome.fontFamily
    font.pixelSize: Style.font.body
  }

  MouseArea {
    id: menuMouse
    anchors.fill: parent
    hoverEnabled: true
    cursorShape: Qt.PointingHandCursor
    onClicked: {
      menu.forceActiveFocus()
      popup.opened ? popup.close() : popup.open()
    }
  }

  Popup {
    id: popup
    // The key that opened the menu, when it was a letter to filter by.
    property string typed: ""
    // The choice the user moved to. New options may arrive while the menu is open.
    property var picked: null
    readonly property var choices: Choices.filter(menu.options, field.text)
    y: popup.visible && menu.bounds
       && menu.mapToItem(menu.bounds, 0, menu.height + Style.space(4) + popup.height).y > menu.bounds.height
       ? -popup.height - Style.space(4) : menu.height + Style.space(4)
    width: menu.width
    padding: Style.space(4)
    implicitHeight: Math.min(list.y + Math.max(list.contentHeight, Style.space(28)) + padding * 2, Style.space(270))
    focus: true

    background: Rectangle {
      radius: menu.chrome.rowRadius
      color: Commons.Color.popups.background
      border.width: menu.chrome.hairline
      border.color: menu.chrome.lineHot
    }

    onAboutToShow: field.text = popup.typed
    onOpened: {
      popup.reselect()
      field.forceActiveFocus()
    }
    // Later, because the list resets its own index when its rows change.
    onChoicesChanged: Qt.callLater(popup.reselect)
    function highlight(index) {
      list.currentIndex = index
      popup.picked = popup.choices[index] ? popup.choices[index].value : null
    }
    function reselect() {
      pointerGate.reset()
      var kept = popup.choices.findIndex(function(choice) { return choice.value === popup.picked })
      list.currentIndex = kept >= 0 ? kept : field.text ? 0 : menu.indexOfValue()
      list.positionViewAtIndex(list.currentIndex, ListView.Contain)
    }
    onClosed: {
      popup.typed = ""
      popup.picked = null
    }

    // Filtering slides rows under a resting pointer; only one that moved may
    // take the selection from the keyboard.
    PointerMoveGate {
      id: pointerGate
      referenceItem: menu
    }

    contentItem: Item {
      TextInput {
        id: field
        anchors { left: parent.left; right: parent.right; top: parent.top }
        anchors.leftMargin: Style.space(10)
        anchors.rightMargin: Style.space(10)
        height: Style.space(28)
        verticalAlignment: TextInput.AlignVCenter
        maximumLength: 128
        clip: true
        selectByMouse: true
        onTextChanged: popup.picked = null
        color: menu.chrome.foreground
        selectionColor: menu.chrome.accentFill
        selectedTextColor: menu.chrome.foreground
        font.family: menu.chrome.fontFamily
        font.pixelSize: Style.font.body

        Text {
          anchors.fill: parent
          visible: field.text === "" && field.preeditText === ""
          text: "Type to filter…"
          verticalAlignment: Text.AlignVCenter
          color: menu.chrome.dim
          font: field.font
        }

        BoundedPaste { id: fieldPaste; target: field }

        Keys.priority: Keys.BeforeItem
        Keys.onPressed: function(event) {
          if (fieldPaste.handleKey(event)) return
          if (event.key === Qt.Key_Escape) {
            if (field.text) field.text = ""
            else popup.close()
          }
          else if (event.key === Qt.Key_Down || event.key === Qt.Key_Up) {
            pointerGate.reset()
            popup.highlight(Math.max(0, Math.min(list.count - 1, list.currentIndex + (event.key === Qt.Key_Down ? 1 : -1))))
          }
          else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) list.pick()
          else return
          event.accepted = true
        }
      }

      Rectangle {
        anchors { left: parent.left; right: parent.right; top: field.bottom }
        height: menu.chrome.hairline
        color: menu.chrome.line
      }

      Text {
        anchors { left: parent.left; right: parent.right; top: list.top }
        anchors.leftMargin: Style.space(10)
        height: Style.space(28)
        visible: list.count === 0
        text: "No matches"
        verticalAlignment: Text.AlignVCenter
        color: menu.chrome.dim
        font: field.font
      }

      ListView {
        id: list
        anchors { left: parent.left; right: parent.right; top: field.bottom; bottom: parent.bottom }
        anchors.topMargin: Style.space(4)
        clip: true
        spacing: Style.space(2)
        boundsBehavior: Flickable.StopAtBounds
        model: popup.choices

        // Only reports the pick. Assigning menu.value here would overwrite the
        // owner's binding, and the menu would stop following it from then on.
        function pick() {
          var o = popup.choices[list.currentIndex]
          if (!o) return
          menu.changed(o.value)
          popup.close()
        }

        delegate: Rectangle {
          required property var modelData
          required property int index
          width: list.width
          height: Style.space(28)
          radius: Style.space(5)
          color: index === list.currentIndex ? menu.chrome.fillHot : "transparent"

          ScrollingText {
            active: popup.opened && parent.index === list.currentIndex
            reduceMotion: menu.reduceMotion
            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
            anchors.leftMargin: Style.space(10)
            anchors.rightMargin: Style.space(10)
            text: modelData.label
            color: modelData.value === menu.value ? menu.chrome.accentInk : menu.chrome.foreground
            font.family: menu.chrome.fontFamily
            font.pixelSize: Style.font.body
          }

          MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onPositionChanged: function(mouse) {
              if (pointerGate.moved(this, mouse)) popup.highlight(parent.index)
            }
            onClicked: {
              list.currentIndex = parent.index
              list.pick()
            }
          }
        }
      }
    }
  }
}
