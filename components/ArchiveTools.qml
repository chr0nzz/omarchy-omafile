import QtQuick

Loader {
  id: tools
  required property var browser
  readonly property var service: browser.service
  readonly property bool optedIn: !!service && browser.boolSetting("sevenZipEnabled", false)
  readonly property bool available: optedIn && Object.keys(formats).length > 0
  property var formats: ({})
  property var streams: []
  property string error: ""
  property string readable: ""
  property int probe: 0
  property int identification: 0
  property int cursor: 1
  readonly property var actions: ["extract", "create", "view"]
  active: false
  sourceComponent: ArchivePanel {
    parent: tools.browser
    browser: tools.browser
    formats: tools.formats
    streamFormats: tools.streams
    onClosed: Qt.callLater(function () { if (tools.item && !tools.item.opened) tools.active = false })
  }
  Component.onCompleted: Qt.callLater(checkPackage)
  onOptedInChanged: Qt.callLater(checkPackage)
  Component.onDestruction: {
    if (service && identification) service.cancel(identification)
    if (service && probe) service.cancel(probe)
  }
  Connections {
    target: tools.browser
    function onMenuOpenChanged() { Qt.callLater(tools.checkEntry) }
    function onMenuEntryChanged() { Qt.callLater(tools.checkEntry) }
  }
  function checkPackage() {
    if (probe && service) service.cancel(probe)
    probe = 0; formats = ({}); streams = []; error = ""
    if (!optedIn) { active = false; checkEntry(); return }
    probe = service.request({op: "sevenzip", action: "probe"}, {
      onDone: m => {
        if (m.id !== probe) return
        probe = 0; formats = m.formats; streams = m.streams || []; browser.refreshEntryMenu(); checkEntry()
      },
      onError: m => { if (m.id === probe) { probe = 0; error = m.message } }
    })
  }
  function checkEntry() {
    if (identification && service) service.cancel(identification)
    identification = 0; readable = ""; cursor = 1
    const e = browser.menuEntry
    if (!available || !browser.menuOpen || browser.menuKind !== "" || browser.picking
        || !e || e.isDir || e.isBroken || e.isLink || browser.compressTargets(e).length !== 1) return
    const path = e.path
    identification = service.request({op: "sevenzip", action: "identify", path: path}, {
      onDone: m => { if (m.id === identification) { identification = 0; readable = m.readable ? path : "" } },
      onError: m => { if (m.id === identification) identification = 0 }
    })
  }
  function allowed(index) {
    return index === 1 || (!!readable && browser.menuEntry && browser.menuEntry.path === readable)
  }
  function step(direction) {
    for (let i = 0; i < 3; i++) {
      cursor = (cursor + direction + 3) % 3
      if (allowed(cursor)) return
    }
  }
  function launch(index) {
    if (!available || browser.picking || !allowed(index)) return
    const targets = browser.compressTargets(browser.menuEntry)
    if (!targets.length || (index !== 1 && targets.length !== 1)) return
    browser.closeMenu()
    active = true
    item.start(actions[index], targets)
  }
}
