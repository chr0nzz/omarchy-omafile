import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

Column {
  id: panel
  required property var browser
  spacing: Style.space(4)
  Toggle {
    id: toggle
    width: parent.width
    label: "Enable Linkoder"
    description: "Share one file through Link, Safe or Make"
    checked: panel.browser.boolSetting("lnkrEnabled", false)
    onClicked: panel.browser.applySettingNow("lnkrEnabled", !checked)
  }
  Dropdown {
    width: parent.width
    visible: toggle.checked
    label: "Link codec"
    value: panel.browser.textSetting("lnkrVariant", "v3")
    options: ["v1", "v2", "v3", "v4"].map(v => ({ label: v, value: v }))
    onChanged: v => panel.browser.applySettingNow("lnkrVariant", v)
  }
  Loader {
    width: parent.width
    active: toggle.checked
    visible: active
    sourceComponent: LinkoderLauncher { service: panel.browser.service }
  }
  Repeater {
    model: toggle.checked ? [
      { key: "lnkrLinkBase", label: "Link URL" },
      { key: "lnkrMakeBase", label: "Make URL" }
    ] : []
    Column {
      id: row
      required property var modelData
      width: panel.width
      PanelSectionHeader { width: parent.width; text: row.modelData.label }
      EditField {
        width: parent.width
        clipboardSource: panel.browser.service
        text: panel.browser.textSetting(row.modelData.key, "")
        property bool wasFocused: false
        function save() {
          const value = text.trim().replace(/\/+$/, "")
          if (value !== panel.browser.textSetting(row.modelData.key, ""))
            panel.browser.applySettingNow(row.modelData.key, value)
        }
        onAccepted: save()
        onActiveFocusChanged: {
          if (wasFocused && !activeFocus) save()
          wasFocused = activeFocus
        }
      }
    }
  }
  Text {
    width: parent.width
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
    color: Commons.Color.popups.text
    font.family: Style.font.family
    font.pixelSize: Style.font.caption
    text: "Encodes one file into a URL on this machine and opens it with the app above. The page at the Link or Make URL receives the file's content, and the link stays in browser history. Do not use it for private files."
      + "\n\nlink renders Markdown and HTML and runs JavaScript. safe shows the text without rendering or running it. make opens a Make share link. Image, video, PDF and audio links load the file from the Make URL."
      + "\n\nBoth URLs are empty by default and take https, or http only for localhost. Nothing checks what a viewer serves."
      + "\n\nFiles over 4 MB are refused. A run over 15 seconds is retried with v4. Links over 120,000 bytes are copied instead of opened. Links over 1,000,000 bytes are retried as base64, then fail."
      + "\n\nShift copies only the fragment. From the keyboard, Left or Right picks a mode and Enter opens it. The first Enter only picks safe."
      + "\n\nNeeds Bun or Node.js. Omafile and the encoder are MIT."
      + "\n\nSource: github.com/CommanderTurtle/linkoder"
      + "\ngithub.com/CommanderTurtle/ln.kr"
      + "\ngithub.com/CommanderTurtle/mk.it"
  }
}
