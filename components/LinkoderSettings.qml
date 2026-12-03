import QtQuick
import qs.Commons as Commons
import qs.Ui

Column {
  id: panel
  required property var browser
  spacing: Commons.Style.space(4)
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
      { key: "lnkrLinkBase", label: "Link URL", base: "a.shel.sh" },
      { key: "lnkrMakeBase", label: "Make URL", base: "app.shel.sh/make" }
    ] : []
    Column {
      id: row
      required property var modelData
      width: panel.width
      PanelSectionHeader { width: parent.width; text: row.modelData.label }
      EditField {
        width: parent.width
        clipboardSource: panel.browser.service
        text: panel.browser.textSetting(row.modelData.key, row.modelData.base)
        placeholderText: row.modelData.base
        property bool wasFocused: false
        function save() {
          const value = text.trim().replace(/\/+$/, "") || row.modelData.base
          if (value !== panel.browser.textSetting(row.modelData.key, row.modelData.base))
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
    font.family: Commons.Style.font.family
    font.pixelSize: Commons.Style.font.caption
    text: "Chromium Browsers can understand 1mil characters in the URL. "
      + "\nThese are made for sharing small (< ~1mb) files, and/or pretty-viewing markdown."
      + "\nLnKr is a static link previewer, along with MkIt. "
      + "\nThey are repo-agnostic forks of p2r3's ha.mr (link compressor) and convert.to.it (file converter). Both are static github pages sites. "
      + "\nYour own fork's LnKr can be made aware of MkIt's baseURL if choosing to self-host."
      + "\nThey can be put on any subdomain or site of your own."
      + "\nYou can host them yourself (enable github pages, use CommanderTurtle/ln.kr & CommanderTurtle/mk.it and turn pages on). "
      + "\nOr, use the fork's native static pages (a.shel.sh and app.shel.sh/make)"
      + "\nThey're static html pages with no backend, entirely reliant on js and utilizing no network-activity."
      + "\nLast checked good sha-hashes at 0a814e8 + 28842c9"
  }
}
