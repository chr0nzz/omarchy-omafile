import QtQuick
import qs.Commons

Row {
  id: bar
  required property var tool
  required property bool current
  spacing: Style.space(4)
  Repeater {
    model: ["link", "safe", "make"]
    Rectangle {
      id: linkChoice
      required property int index
      required property string modelData
      width: caption.implicitWidth + Style.space(16)
      height: bar.height
      radius: Style.cornerRadius
      readonly property bool marked: mouse.containsMouse || (bar.current && bar.tool.cursor === index)
      color: marked ? Color.menu.selectedBackground : "transparent"
      Accessible.role: Accessible.Button
      Accessible.name: ["Open rich link", "Open safe link", "Open Make link"][index]
      Accessible.description: "Shift-click to copy just the fragment"
      Accessible.onPressAction: bar.tool.launch(index, false)
      Text {
        id: caption
        anchors.centerIn: parent
        textFormat: Text.PlainText
        text: linkChoice.modelData
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        color: linkChoice.marked ? Color.menu.selectedText : Color.menu.text
      }
      MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        onClicked: event => bar.tool.launch(linkChoice.index, event.modifiers & Qt.ShiftModifier)
      }
    }
  }
}
