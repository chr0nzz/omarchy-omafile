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
    font.family: Commons.Style.font.family
    font.pixelSize: Commons.Style.font.caption
    text: "Chromium Browsers can understand 1mil characters in the URL. These are made for sharing small (less than ~1mb) files, and/or pretty-viewing markdown."
      + "\nLnKr is a static link previewer, along with MkIt."
      + "\nThey are repo-agnostic forks of p2r3's ha.mr (link compressor) and convert.to.it (file converter). Both are static github pages sites."
      + "\n\nYour own fork's LnKr can be made aware of MkIt's baseURL if choosing to self-host."
      + "\nThey can be put on any subdomain or site of your own."
      + "\n\nYou can host them yourself (fork both github project pages for link & make and turn pages on)."
      + "\nOr, use the repositories' static pages, both github project page URLs remain completely static with no network-activity."
      + "\n\nEven though these remain static html pages with no backend, entirely reliant on js, URLs may be cached by your browser, so just note that these only exist as a framework effectively designed for sharing non-private files with friends (essentially, they're no different than if you shared your friend base64 for a document). Therefore, it's important to note that whatever remains in history as a URL effectively is the raw bytes for a file, so be careful, as anything encoded carries these bytes in plaintext, and as such it's not meant for private documents."
      + "\n\nChecked sha-hashes for the example configurations were last verified at 0a814e8 + 28842c9. BaseURLs are left intentionally not configured by default when enabling this feature."
      + "\n\nEncoding runs locally any js runtime such as Bun or Node.js 18+. Open links with defaults to the system handler. Choose an installed application by name or desktop ID, or select Custom command for an executable and optional flags. The encoding framework passed as an argument. This setting only affects Linkoder. The source freely remains copyleft in this repository. Take a look at the upstream project's source-code here."
      + "\n\nShift-click copies just the URL fragment. From the keyboard, choose a mode with Left or Right and press Enter or Shift+Enter."
      + "\n\nClick link to attempt to open a rich viewer in the browser. safe opens an iframe with no network action, unlike the former which also tries to Preview html files. The last option, make, will attempt to open a base64+deflated share link with the file, keeping it in as little bytes as possible."
      + "\n\nA link over 120,000 bytes is copied in full instead of opened, due to limitations of the linux kernel for piping to argv with over 125k bytes. So, rather than failing, a share hash-code will be copied to clipboard for manual entry. Likewise, for over 1m character links (1MB post-encoding), a timer explicitly prints the non-disruptive failure."
      + "\n\nSource: github.com/CommanderTurtle/ln.kr"
      + "\ngithub.com/CommanderTurtle/mk.it"
      + "\ngithub.com/CommanderTurtle/linkoder"
  }
}
