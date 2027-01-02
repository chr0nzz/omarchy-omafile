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
      + "\n\nA run over 15 seconds is retried with v4. Links over 120,000 bytes are copied instead of opened. Links over 1,000,000 bytes are retried as base64, then fail."
      + "\n\nShift copies only the fragment. From the keyboard, Left or Right picks a mode and Enter opens it. The first Enter only picks safe."
      + "\n\nNeeds Bun or Node.js. Omafile and the encoder are MIT."
      + "\n\nSource: github.com/CommanderTurtle/linkoder"
      + "\ngithub.com/CommanderTurtle/ln.kr"
      + "\ngithub.com/CommanderTurtle/mk.it"
  }
  Column {
    id: memory
    width: panel.width
    spacing: Style.space(4)
    visible: toggle.checked
    readonly property var stops: [1024, 1536, 2048, 3072, 4096]
    readonly property int defaultStop: 0
    property int mb: panel.browser.numberSetting("lnkrMemoryMB", 1024)

    function stopFor(megabytes) {
      var best = 0
      var gap = Math.abs(memory.stops[0] - megabytes)
      for (var i = 1; i < memory.stops.length; ++i) {
        var other = Math.abs(memory.stops[i] - megabytes)
        if (other < gap) { best = i; gap = other }
      }
      return best
    }
    function apply(stop) {
      var chosen = memory.stops[Math.max(0, Math.min(memory.stops.length - 1, Math.round(stop)))]
      if (chosen === memory.mb) return
      memory.mb = chosen
      panel.browser.applySettingNow("lnkrMemoryMB", chosen)
    }

    readonly property int shown: slider.dragging ? Math.round(slider.liveValue) : stopFor(memory.mb)

    PanelSectionHeader {
      width: parent.width
      text: "Memory for one link"
    }
    Text {
      width: parent.width
      textFormat: Text.PlainText
      wrapMode: Text.Wrap
      color: Commons.Color.popups.text
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
      text: "Currently " + memory.stops[memory.shown] + " MB"
        + (memory.shown === memory.defaultStop ? ", the default" : "") + ". "
        + "The encoder stops with a message when a file needs more than this, so a bigger one wants a bigger stop. "
        + "Files over 16 MB are refused. Links made at the same time share 4096 MB, so at 3072 and 4096 MB they "
        + "are made one at a time. 1024 MB is the lowest and the default, since "
        + "Node.js 24 and later reserve around 512 MB before they read a byte, and 4096 MB is the highest. Only "
        + "these stops are offered, because "
        + "a runtime started under a boundary between two of them, 1032 MB for instance, can crash at startup."
    }
    PanelSlider {
      id: slider
      objectName: "memorySlider"
      width: parent.width
      minimum: 0
      maximum: memory.stops.length - 1
      step: 1
      integer: true
      tickCount: memory.stops.length
      value: memory.stopFor(memory.mb)
      onReleased: function (v) { memory.apply(v) }
    }
    Button {
      objectName: "memoryReset"
      bordered: true
      text: "Reset to 1024 MB"
      onClicked: memory.apply(memory.defaultStop)
    }
  }
}
