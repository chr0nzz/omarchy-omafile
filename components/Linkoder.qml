import QtQuick

QtObject {
  id: tool
  required property var browser
  readonly property bool available: !!browser && !!browser.service && !browser.picking && browser.boolSetting("lnkrEnabled", false)
  readonly property var modes: ["rich", "safe", "make"]
  property int cursor: 0
  property var jobs: ({})

  function canLink(entry) {
    return available && entry && (entry.kind === "f" || entry.kind === "l")
      && browser.activePane().selectedCount <= 1
  }
  function launch(index, fragment) {
    const entry = browser.menuEntry
    if (!canLink(entry) || !modes[index]) return
    browser.closeMenu()
    const service = browser.service
    const name = entry.name
    const version = browser.textSetting("lnkrVariant", "v3")
    browser.statusText = "Encoding " + name
    const id = service.request({ op: "linkoder", path: entry.path, mode: modes[index], fragment: !!fragment,
      variant: ["v1", "v2", "v3", "v4"].includes(version) ? version : "v3", linkBase: browser.textSetting("lnkrLinkBase", ""),
      makeBase: browser.textSetting("lnkrMakeBase", ""),
      memoryMB: browser.numberSetting("lnkrMemoryMB", 1024) }, {
      onDone: m => {
        if (!jobs[m.id]) return
        delete jobs[m.id]
        if (!available) return
        const error = m.url ? service.openLinkoderUrl(m.url) : ""
        const message = m.url ? (error || "Opened link for " + name)
          : m.copied === "fragment" ? "Copied fragment for " + name
          : "Link for " + name + " is over 120,000 bytes, copied instead of opened"
        browser.statusText = m.note && !error ? message + " (" + m.note + ")" : message
      },
      onError: m => {
        if (!jobs[m.id]) return
        delete jobs[m.id]
        browser.statusText = m.message || "Link encoding failed"
      }
    })
    jobs[id] = service
  }
  function cancelJobs() {
    const pending = jobs
    jobs = ({})
    for (const id of Object.keys(pending)) pending[id].cancel(Number(id))
  }
  onAvailableChanged: if (!available) cancelJobs()
  Component.onDestruction: cancelJobs()
}
