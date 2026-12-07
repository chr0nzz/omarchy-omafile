import QtQuick
import Quickshell
import qs.Commons
import qs.Ui
import "../LinkoderApps.js" as Apps

Column {
  id: picker
  required property var service
  readonly property string choice: String(service.settingNow("lnkrLauncher", "") || "")
  spacing: Style.space(4)
  EditField {
    id: filter
    width: parent.width
    clipboardSource: picker.service
    placeholderText: "Filter installed applications"
    Accessible.name: placeholderText
  }
  Dropdown {
    width: parent.width
    label: "Open links with"
    value: picker.choice
    options: Apps.options(DesktopEntries.applications ? DesktopEntries.applications.values : [], picker.choice, filter.text)
    onChanged: function (value) {
      picker.service.updateSetting("lnkrLauncher", value)
      filter.clear()
    }
  }
  EditField {
    width: parent.width
    visible: picker.choice === "command"
    clipboardSource: picker.service
    placeholderText: "Executable and flags; the URL is appended"
    Accessible.name: placeholderText
    text: String(picker.service.settingNow("lnkrLauncherCommand", "") || "")
    property bool wasFocused: false
    function save() {
      if (text.trim() !== picker.service.settingNow("lnkrLauncherCommand", ""))
        picker.service.updateSetting("lnkrLauncherCommand", text.trim())
    }
    onAccepted: save()
    onActiveFocusChanged: {
      if (wasFocused && !activeFocus) save()
      wasFocused = activeFocus
    }
  }
}
