import QtQuick 6.11
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../Icons.js" as Icons

Rectangle {
  id: trashBar

  property var service: null
  property var recentPane: null
  signal forgetRequested(bool all)
  readonly property int count: service ? Number(service.trashCount) || 0 : 0
  readonly property real bytes: service && service.trashBytes !== undefined ? Number(service.trashBytes) || 0 : 0
  readonly property bool full: count > 0
  signal emptyRequested()

  height: Style.space(36)
  color: Util.alpha(Commons.Color.foreground, 0.03)

  Rectangle {
    anchors.bottom: parent.bottom
    width: parent.width
    height: Math.max(1, Style.space(1))
    color: Util.alpha(Commons.Color.foreground, 0.08)
  }

  Row {
    anchors.left: parent.left
    anchors.right: removeButton.visible ? removeButton.left : emptyButton.left
    anchors.leftMargin: Style.space(12)
    anchors.rightMargin: Style.space(10)
    anchors.verticalCenter: parent.verticalCenter
    spacing: Style.space(8)
    clip: true

    Text {
      textFormat: Text.PlainText
      anchors.verticalCenter: parent.verticalCenter
      text: Icons.placeGlyph(trashBar.recentPane ? "recent" : trashBar.full ? "trashfull" : "trash")
      color: Util.alpha(Commons.Color.foreground, 0.6)
      font.family: Style.font.family
      font.pixelSize: Style.font.iconSmall
    }

    Text {
      textFormat: Text.PlainText
      anchors.verticalCenter: parent.verticalCenter
      text: trashBar.recentPane ? "Recent" : "Trash"
      color: Commons.Color.foreground
      font.family: Style.font.family
      font.pixelSize: Style.font.bodySmall
    }

    Text {
      textFormat: Text.PlainText
      objectName: "trashSummary"
      visible: !trashBar.recentPane
      anchors.verticalCenter: parent.verticalCenter
      text: {
        if (!trashBar.full) return "Empty"
        var label = Model.formatCount(trashBar.count, "item", "items")
        return trashBar.bytes > 0 ? label + ", " + Model.formatSize(trashBar.bytes) : label
      }
      color: Util.alpha(Commons.Color.foreground, 0.5)
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
    }
  }

  Button {
    id: removeButton
    objectName: "removeRecentButton"
    anchors.right: emptyButton.left
    anchors.rightMargin: Style.space(6)
    anchors.verticalCenter: parent.verticalCenter
    visible: !!trashBar.recentPane
    enabled: !!trashBar.recentPane && trashBar.recentPane.selectedCount > 0
    opacity: enabled ? 1 : 0.35
    text: "Remove from Recent"
    fontSize: Style.font.bodySmall
    bordered: true
    tooltipText: "Forget the selected files and folders without deleting them"
    onClicked: trashBar.forgetRequested(false)
  }

  Button {
    id: emptyButton
    objectName: trashBar.recentPane ? "clearRecentButton" : "emptyTrashButton"
    anchors.right: parent.right
    anchors.rightMargin: Style.space(8)
    anchors.verticalCenter: parent.verticalCenter
    text: trashBar.recentPane ? "Clear Recent" : "Empty trash"
    iconText: Icons.actionGlyph(trashBar.recentPane ? "close" : "delete")
    iconSize: Style.font.iconSmall
    fontSize: Style.font.bodySmall
    bordered: true
    enabled: !!trashBar.recentPane || trashBar.full
    opacity: enabled ? 1 : 0.35
    foreground: enabled && !trashBar.recentPane ? Commons.Color.urgent : Commons.Color.foreground
    tooltipText: trashBar.recentPane ? "Clear local file history without deleting files" : trashBar.full ? "Delete everything in the trash for good" : "The trash is already empty"
    onClicked: if (trashBar.recentPane) trashBar.forgetRequested(true); else trashBar.emptyRequested()
  }
}
