import QtQuick
import QtQuick.Controls as C
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui as Ui
import "../Model.js" as Model

C.Popup {
  id: panel
  required property var browser
  readonly property var service: browser.service
  anchors.centerIn: parent
  width: Math.min(parent.width - Style.space(12), Style.space(960))
  height: Math.min(parent.height - Style.space(12), Style.space(600))
  modal: true
  focus: true
  closePolicy: C.Popup.NoAutoClose
  font.family: Style.font.family
  palette.window: Commons.Color.popups.background
  palette.windowText: Commons.Color.popups.text
  palette.base: Commons.Color.menu.background
  palette.text: Commons.Color.menu.text
  palette.button: Commons.Color.menu.background
  palette.buttonText: Commons.Color.menu.text
  palette.highlight: Commons.Color.menu.selectedBackground
  palette.highlightedText: Commons.Color.menu.selectedText
  property string mode: ""
  property string path: ""
  property string folder: ""
  property string kind: ""
  property string message: ""
  property var sources: []
  property int page: 0
  property int pages: 1
  property int total: 0
  property int generation: 0
  property bool reading: false
  property bool storing: false
  property int percent: -1
  property var chosen: ({})
  property int anchorIndex: -1
  property int job: 0
  property var collision: null
  property string pendingAction: ""
  property var incoming: []
  property bool mutableArchive: false
  property var identity: null
  property string details: ""
  property var filtered: []
  readonly property int count: Object.keys(chosen).length

  property var layers: []
  property int openingInside: 0
  property string logText: ""
  readonly property var layer: layers.length ? layers[layers.length - 1] : null
  readonly property bool warningOpen: !!collision && collision.t === "archiveWarning"
  readonly property string selectedMember: count === 1 ? Object.keys(chosen)[0].slice(1) : ""
  readonly property bool canOpenInside: !!selectedMember && filtered.some(r => r.path === selectedMember && !r.folder && !r.special)
  readonly property bool extracting: mode === "extract" || pendingAction === "copy" || pendingAction === "move"
  property string tarMode: ""
  property var streamFormats: []
  property string singleFileName: ""
  property string suggestedStem: ""
  readonly property string codec: format.currentText === "tar" && compression.currentIndex > 0 ? compression.currentText : ""
  readonly property string archiveSuffix: "." + (browser.sevenFormats[format.currentText] || "7z") + (codec ? "." + browser.sevenFormats[codec] : "")
  readonly property string outputName: {
    const name = output.text.trim(), lower = name.toLowerCase()
    if (streamFormats.includes(format.currentText) && name === singleFileName) return name + archiveSuffix
    if (lower.endsWith(archiveSuffix)) return name
    return name + (codec && lower.endsWith(".tar") ? archiveSuffix.slice(4) : archiveSuffix)
  }
  readonly property bool compressedTar: mode === "extract" && /\.(tar\.(gz|gzip|bz2|bzip2|xz|lz|lzma|zst|zstd)|tgz|tbz2?|txz|tzst|tlz)$/i.test(path)
  readonly property bool choosingLayer: compressedTar && !tarMode

  function start(which, targets) {
    if (job) return
    dropLayers(); logText = ""; tarMode = ""; extractThreads.value = 0
    mode = which; sources = targets.map(t => t.path); folder = ""; kind = ""; page = 0; pages = 1; total = 0; filtered = []; identity = null
    chosen = ({}); anchorIndex = -1; collision = null; pendingAction = ""; incoming = []; search.text = ""
    path = targets[0].path; destination.text = Model.dirname(path); message = ""; details = ""
    singleFileName = targets.length === 1 && !targets[0].isDir && !targets[0].isLink ? targets[0].name || Model.basename(path) : ""
    suggestedStem = Model.compressName(targets)
    format.currentIndex = Math.max(0, format.find("7z")); compression.currentIndex = 0
    level.currentIndex = 0; method.currentIndex = 0; threads.value = 0
    password.clear(); repeatPassword.clear(); dictionary.currentIndex = 0; solid.currentIndex = 0
    hideNames.checked = false; aes.checked = true
    output.text = suggestedStem
    open()
    if (which === "view") reload()
  }
  function clipped(text, limit) {
    const s = String(text ?? "")
    return s.length > limit ? s.slice(0, limit) + "…" : s
  }
  function joined(lines) {
    return clipped((lines || []).slice(0, 60).map(l => clipped(l, 2000)).join("\n"), 8000)
  }
  function browse(where) {
    folder = where; search.clear(); debounce.stop(); reload()
  }
  function closeLayer(token, archive) {
    if (token && service && service.helperReady) service.sendOneWay({op:"sevenzip", action:"closeInside", path:archive, nested:token})
  }
  function dropLayers() {
    if (openingInside) { closeLayer("open-" + openingInside, path); openingInside = 0 }
    for (const entry of layers) closeLayer(entry.token, path)
    layers = []
  }
  function showFolder(where) {
    folder = where; kind = ""; chosen = ({}); filtered = []; mutableArchive = false
    search.clear(); debounce.stop(); reload()
  }
  function openInside(member) {
    if (job || !member) return
    request("openInside", {member:member, threads:extractThreads.value}, m => {
      openingInside = 0
      layers = layers.concat([{token:m.nested, member:member, folder:folder, writable:m.writable}])
      showFolder("")
    })
    openingInside = job
  }
  function up() {
    if (folder) { browse(folder.split("/").slice(0,-1).join("/")); return }
    if (!layer) return
    const previous = layer
    layers = layers.slice(0,-1); closeLayer(previous.token, path)
    showFolder(previous.folder)
  }
  function selectRow(i, mods) {
    let next = (mods & (Qt.ControlModifier | Qt.ShiftModifier)) ? Object.assign({}, chosen) : {}
    if ((mods & Qt.ShiftModifier) && anchorIndex >= 0) {
      for (let j=Math.min(i, anchorIndex); j<=Math.max(i, anchorIndex); j++) next["/" + filtered[j].path] = true
    } else {
      const key = "/" + filtered[i].path
      if ((mods & Qt.ControlModifier) && next[key]) delete next[key]; else next[key] = true
      anchorIndex = i
    }
    chosen = next
    const item = filtered[i]
    details = item.path + (item.crc ? "   CRC: " + item.crc : "") + (item.encrypted ? "   Encrypted" : "")
  }
  function request(action, fields, done) {
    if (job) {
      if (!reading || action !== "list") return
      service.cancel(job)
    }
    const archive = path
    const current = ++generation
    const mutating = ["create", "add", "move"].includes(action)
    reading = action === "list"
    storing = action === "create" || action === "add"
    percent = -1
    message = "7-Zip: " + action + "…"
    job = service.request(Object.assign({ op: "sevenzip", action: action, path: path, folder: folder, nested: layer ? layer.token : "",
      password: password.visible ? password.text : "" }, fields), {
      keepOnCancel: mutating,
      onData: m => {
        if (current !== generation) return
        if (m.t === "archiveWarning") m.message = clipped(m.message, 2000)
        if (m.t === "conflict" || m.t === "archiveWarning") { collision = m; applyAll.checked = false }
        if (m.t === "progress") { percent = Math.max(0, Math.min(100, Number(m.percent) || 0)); if (m.current) message = clipped(Model.basename(m.current), 300) }
      },
      onDone: m => {
        if (current !== generation) { if (m.nested) closeLayer(m.nested, archive); if (mutating) settled(action, archive, m, null); return }
        job = 0; reading = false; collision = null; percent = -1
        let errors = m.errors || []
        if (m.warnings && m.warnings.length) logText = joined(m.warnings)
        message = clipped(errors.length ? errors[0].message : (m.skipped ? m.skipped + " skipped" : ""), 1000)
        if (done) done(m)
      },
      onError: m => {
        if (current !== generation) { if (mutating) settled(action, archive, null, m); return }
        job = 0; reading = false; collision = null; percent = -1; message = clipped(m.message || "7-Zip failed", 1000)
        if (action === "list") { kind = ""; filtered = []; chosen = ({}); total = 0; mutableArchive = false; identity = null }
        if (m.code === "ESTALE" && mode === "view") { pendingAction = ""; reload(message) }
      }
    })
  }
  function settled(action, archive, m, failure) {
    if (!browser) return
    browser.activePane().refresh()
    const name = Model.basename(archive)
    if (failure) {
      browser.statusText = failure.code === "ECANCELED" ? (action === "create" ? "Archive not created" : name + " left unchanged") : clipped(failure.message || "7-Zip failed", 300)
      return
    }
    browser.statusText = action === "create" ? "Created " + archive : action === "add" ? "Added to " + name
      : m.sourceRetained ? "Copied out; " + name + " left unchanged" : "Moved out of " + name
  }
  function reload(note, requestedPage) {
    if (requestedPage === undefined) { chosen = ({}); requestedPage = 0 }
    anchorIndex = -1
    request("list", {page: requestedPage, query: search.text}, m => {
      kind = m.kind; filtered = m.rows; page = m.page; pages = m.pages; total = m.total; folder = m.folder; identity = m.identity || null
      mutableArchive = (!layer || layer.writable) && !m.multipart && !m.protected && ["7z","zip","tar","wim"].includes(kind)
      list.positionViewAtBeginning(); message = clipped(note || joined(m.warnings), 1000)
    })
  }
  function paste() {
    if (job || layer || !mutableArchive || mode !== "view" || pendingAction) return
    const current = generation
    service.readSystemClipboard(sys => {
      if (!opened || job || current !== generation) return
      const clip = sys || service.clipboard
      incoming = clip && clip.paths ? clip.paths.slice() : []
      if (incoming.length) pendingAction = "add"; else message = "No files on the clipboard"
    })
  }
  function transfer(move) {
    if (choosingLayer) return
    const fields = { dest: destination.text, threads: extractThreads.value }
    if (compressedTar) fields.tarMode = tarMode
    if (mode !== "extract") fields.members = Object.keys(chosen).map(k => k.slice(1))
    if (move) fields.identity = identity
    request(move ? "move" : "extract", fields, m => {
      browser.activePane().refresh()
      const note = m.nothingExtracted ? "Nothing extracted to " + destination.text : m.sourceRetained ? "Copied out; archive left unchanged" : message || (move ? "Moved to " : mode === "view" ? "Copied to " : "Extracted to ") + destination.text
      if (m.errors && m.errors.length) return
      if (m.rewritten) { pendingAction = ""; dropLayers(); showFolder(""); browser.statusText = note; return }
      if (mode === "extract") {
        if (sources.length > 1) {
          const oldDir = Model.dirname(path)
          sources = sources.slice(1); path = sources[0]; tarMode = ""
          if (destination.text === oldDir) destination.text = Model.dirname(path)
          password.clear(); message = note
        } else {
          browser.statusText = note
          if (m.warnings && m.warnings.length) { mode = "done"; password.clear(); message = note } else finish()
        }
      } else {
        pendingAction = ""
        if (move) reload(note); else message = note
      }
    })
  }
  function answer(action) {
    service.sendRaw({ id: job, op: "resolve", seq: collision.seq, action: action, applyAll: applyAll.checked })
    collision = null
  }
  function finish() {
    if (job) service.cancel(job)
    generation++; job = 0; close()
  }
  function release() {
    dropLayers()
    generation++; debounce.stop()
    if (job && service) service.cancel(job)
    if (path && mode !== "create" && service && service.helperReady) service.sendOneWay({op:"sevenzip",action:"release",path:path})
    job = 0; path = ""; filtered = []; incoming = []; password.clear(); repeatPassword.clear()
  }
  onClosed: release()
  Component.onDestruction: if (path) release()
  Connections {
    target: panel.service
    function onHelperReadyChanged() {
      if (!panel.service.helperReady && panel.job) { panel.job = 0; panel.collision = null; panel.message = "File helper stopped; reopen the archive" }
    }
  }
  Shortcut { sequence: "Ctrl+V"; enabled: panel.opened && panel.mode === "view" && !panel.pendingAction && !password.activeFocus && !destination.activeFocus && !search.activeFocus; onActivated: panel.paste() }
  Shortcut { sequence: "Esc"; enabled: panel.opened; onActivated: panel.finish() }
  Shortcut { sequence: "A"; enabled: panel.opened && !!panel.collision && !panel.warningOpen && !panel.collision.folders; onActivated: applyAll.checked = !applyAll.checked }
  Timer { id: debounce; interval: 160; onTriggered: if (panel.opened && panel.mode === "view" && !panel.pendingAction) panel.reload() }
  contentItem: ColumnLayout {
    spacing: Style.space(8)
    RowLayout {
      Layout.fillWidth: true
      C.Label { text: panel.mode === "create" ? "Add to archive" : panel.extracting ? (panel.pendingAction === "move" ? "Move out of archive" : "Extract archive") : "7-Zip"; font.bold: true }
      C.Label { Layout.fillWidth: true; textFormat: Text.PlainText; text: [panel.path].concat(panel.layers.map(l => l.member)).join("  ›  "); elide: Text.ElideMiddle }
      Ui.Button { text: panel.job ? "Cancel and close" : "Close"; onClicked: panel.finish() }
    }
    ColumnLayout {
      visible: panel.mode === "create"
      enabled: !panel.job
      C.Label { text: panel.sources.length + " selected · original files are kept" }
      RowLayout {
        C.Label { text: "Archive name" }
        EditField { id: output; clipboardSource: panel.service; Layout.fillWidth: true; placeholderText: "Archive" }
        C.Label { text: panel.outputName.slice(output.text.trim().length) }
      }
      GridLayout {
        columns: 2
        C.Label { text: "Archive format" }
        C.ComboBox { id: format; model: Object.keys(panel.browser.sevenFormats).filter(k => !!panel.singleFileName || !panel.streamFormats.includes(k))
          onActivated: {
            method.currentIndex = 0
            if (output.text === panel.suggestedStem || output.text === panel.singleFileName)
              output.text = panel.streamFormats.includes(currentText) ? panel.singleFileName : panel.suggestedStem
          }
        }
        C.Label { visible: compression.visible; text: "TAR compression" }
        C.ComboBox { id: compression; visible: format.currentText === "tar"; model: ["None"].concat(panel.streamFormats) }
        C.Label { text: "Compression level" }
        C.ComboBox { id: level; model: ["Default", "0 · Store", "1 · Fastest", "3 · Fast", "5 · Normal", "7 · Maximum", "9 · Ultra"] }
        C.Label { text: "Method" }
        C.ComboBox { id: method; model: ["Default"].concat(format.currentText === "7z" ? ["LZMA2","LZMA","PPMd","BZip2","Copy"] : format.currentText === "zip" ? ["Deflate","Deflate64","BZip2","LZMA","PPMd","Copy"] : []) }
        C.Label { text: "CPU threads (0 = automatic)" }
        C.SpinBox { id: threads; from: 0; to: 256; editable: false }
        C.Label { visible: dictRow.visible; text: "Dictionary / solid mode" }
        RowLayout { id: dictRow; visible: format.currentText === "7z"
          C.ComboBox { id: dictionary; enabled: ["Default","LZMA","LZMA2"].includes(method.currentText); model: ["Default","1m","4m","16m","32m","64m","128m"] }
          C.ComboBox { id: solid; model: ["Default","on","off"] }
        }
      }
      Ui.Button {
        text: "Create archive"; enabled: !!format.currentText && !!output.text.trim() && !/[\\/]/.test(output.text) && ![".", ".."].includes(output.text)
          && (!password.visible || password.text === repeatPassword.text)
        onClicked: {
          panel.path = Model.joinPath(Model.dirname(panel.sources[0]), panel.outputName)
          panel.request("create", { sources: panel.sources, format: format.currentText, compression: panel.codec, level: level.currentIndex ? level.currentText[0] : "",
            threads: threads.value || "", method: method.currentIndex ? method.currentText : "",
            dictionary: dictRow.visible && dictionary.enabled && dictionary.currentIndex ? dictionary.currentText : "",
            solid: dictRow.visible && solid.currentIndex ? solid.currentText : "", hideNames: hideNames.checked, aes: aes.checked }, m => {
            if (m.errors && m.errors.length) return
            panel.browser.activePane().refresh(); panel.browser.statusText = "Created " + panel.path; panel.finish()
          })
        }
      }
    }
    RowLayout {
      Layout.fillWidth: true
      visible: !panel.choosingLayer && panel.mode !== "done" && (panel.mode !== "create" || ["zip","7z"].includes(format.currentText))
      enabled: !panel.job
      EditField { id: password; clipboardSource: panel.service; Layout.fillWidth: true; placeholderText: "Password (optional)"; echoMode: TextInput.Password; onAccepted: if (panel.mode === "view" && !panel.extracting) panel.reload() }
      EditField { id: repeatPassword; clipboardSource: panel.service; visible: panel.mode === "create" && !!password.text; placeholderText: "Confirm password"; echoMode: TextInput.Password }
      C.CheckBox { id: hideNames; visible: panel.mode === "create" && format.currentText === "7z" && !!password.text; text: "Encrypt names" }
      C.CheckBox { id: aes; visible: panel.mode === "create" && format.currentText === "zip" && !!password.text; text: "Use AES-256" }
      Ui.Button { visible: panel.mode === "view" && !panel.extracting && !!password.text; text: "Unlock"; onClicked: panel.reload() }
    }
    RowLayout {
      visible: panel.mode === "view" && !panel.extracting
      Ui.Button { text: "↑"; enabled: (!!panel.folder || !!panel.layer) && !panel.job; onClicked: panel.up() }
      C.Label { Layout.fillWidth: true; textFormat: Text.PlainText; text: panel.kind + "  /" + panel.folder; elide: Text.ElideMiddle }
      C.Label { text: "⌕" }
      EditField { id: search; clipboardSource: panel.service; enabled: !panel.job || panel.reading; placeholderText: "ripgrep"; Accessible.name: "ripgrep"; onTextChanged: debounce.restart() }
    }
    RowLayout {
      visible: panel.mode === "view" && !panel.extracting; Layout.fillWidth: true
      C.Label { Layout.fillWidth: true; text: "Name" }
      Repeater { model: ["Size","Packed","Modified","Method"]
        C.Label { required property int index; required property string modelData; Layout.preferredWidth: Style.space([70,70,140,65][index]); text: modelData }
      }
    }
    ListView {
      id: list
      visible: panel.mode === "view" && !panel.extracting
      Layout.fillHeight: true; Layout.fillWidth: true; clip: true
      model: panel.filtered
      C.ScrollBar.vertical: C.ScrollBar {}
      delegate: C.ItemDelegate {
        required property var modelData
        required property int index
        width: ListView.view.width; height: Style.space(32)
        highlighted: !!panel.chosen["/" + modelData.path]
        contentItem: RowLayout {
          C.Label { Layout.fillWidth: true; textFormat: Text.PlainText; text: (modelData.folder ? "▸  " : "") + (search.text ? modelData.path : Model.basename(modelData.path)); elide: Text.ElideMiddle }
          Repeater {
            model: [modelData.size ?? "", modelData.packed || "", modelData.modified || "", modelData.method || ""]
            C.Label { required property int index; required property var modelData; Layout.preferredWidth: Style.space([70,70,140,65][index]); textFormat: Text.PlainText; text: String(modelData); elide: Text.ElideRight }
          }
        }
        MouseArea { anchors.fill: parent; enabled: !panel.job
          onClicked: mouse => panel.selectRow(index, mouse.modifiers)
          onDoubleClicked: if (modelData.folder) panel.browse(modelData.path); else if (!modelData.special) panel.openInside(modelData.path)
        }
      }
    }
    ColumnLayout {
      visible: panel.choosingLayer
      C.Label { text: "Which layer do you want to extract?" }
      RowLayout {
        Ui.Button { text: "Extract TAR file"; onClicked: panel.tarMode = "file" }
        Ui.Button { text: "Extract TAR contents"; onClicked: panel.tarMode = "contents" }
      }
    }
    GridLayout {
      columns: 2; Layout.fillWidth: true
      visible: panel.extracting && !panel.collision && !panel.choosingLayer
      enabled: !panel.job
      C.Label { text: "Destination folder" }
      EditField { clipboardSource: panel.service; id: destination; Layout.fillWidth: true; placeholderText: "Destination folder" }
      C.Label { text: "CPU threads (0 = automatic)" }
      C.SpinBox { id: extractThreads; from: 0; to: 256; editable: visible && activeFocus }
      C.Label { text: panel.mode === "view" ? panel.count + " selected" : panel.sources.length > 1 ? panel.sources.length + " archives remaining" : "Entire archive" }
      RowLayout {
        Ui.Button { visible: panel.compressedTar; text: panel.tarMode === "file" ? "TAR file · Change" : "TAR contents · Change"; onClicked: panel.tarMode = "" }
        Ui.Button { visible: panel.mode === "view"; text: "Back"; onClicked: panel.pendingAction = "" }
        Ui.Button { text: panel.pendingAction === "move" ? "Move out" : "Extract"; enabled: !!destination.text.trim(); onClicked: panel.transfer(panel.pendingAction === "move") }
      }
    }
    RowLayout {
      visible: panel.mode === "view" && !panel.pendingAction && !panel.collision
      enabled: !panel.job && !!panel.kind
      Ui.Button { text: "Open inside"; enabled: panel.canOpenInside; onClicked: panel.openInside(panel.selectedMember) }
      Ui.Button { text: "Copy out"; enabled: panel.count; onClicked: panel.pendingAction = "copy" }
      Ui.Button { text: "Move out"; enabled: panel.mutableArchive && panel.count; onClicked: panel.pendingAction = "move" }
      Ui.Button { text: "Paste files"; enabled: !panel.layer && panel.mutableArchive; onClicked: panel.paste() }
    }
    RowLayout {
      visible: panel.pendingAction === "add"
      C.Label { Layout.fillWidth: true; text: "Add to archive? (" + panel.incoming.length + " items)" }
      Ui.Button { text: "Cancel"; onClicked: panel.pendingAction = "" }
      Ui.Button { text: "Confirm"; onClicked: {
        panel.pendingAction = ""
        panel.request("add", { sources: panel.incoming, identity: panel.identity }, () => panel.reload(panel.message || "Files added"))
      } }
    }
    C.ScrollView {
      id: consoleView; visible: panel.warningOpen || !!panel.logText; Layout.fillWidth: true; Layout.preferredHeight: Style.space(96); contentWidth: availableWidth
      C.Label { width: consoleView.availableWidth; textFormat: Text.PlainText; wrapMode: Text.WrapAnywhere; text: panel.warningOpen ? panel.collision.message : panel.logText }
    }
    ColumnLayout {
      visible: !!panel.collision
      C.Label { Layout.fillWidth: true; textFormat: Text.PlainText; elide: Text.ElideMiddle; text: panel.warningOpen ? (panel.storing ? "Add anyway?" : "Extract anyway?") : panel.collision ? (panel.collision.folders ? "Choose how folders are handled" : "File exists: " + panel.collision.dest) : "" }
      RowLayout {
        Repeater {
          model: panel.warningOpen ? [["Continue","continue"],["Continue for all","continueAll"],["Cancel","cancel"]] : panel.collision && panel.collision.folders ? [["Replace (folders)","overwrite"],["Merge (recursive)","merge"]] : [["Replace","overwrite"],["Keep both","rename"],["Skip","skip"]]
          Ui.Button { required property var modelData; text: modelData[0]; onClicked: panel.answer(modelData[1]) }
        }
        C.CheckBox { id: applyAll; text: "Do for all"; visible: panel.collision && !panel.warningOpen && !panel.collision.folders }
      }
    }
    Rectangle {
      Layout.fillWidth: true
      visible: panel.percent >= 0
      height: Style.space(4)
      radius: height / 2
      color: Commons.Util.alpha(Commons.Color.popups.text, 0.15)
      Rectangle {
        width: parent.width * Math.max(0, Math.min(100, panel.percent)) / 100
        height: parent.height
        radius: parent.radius
        color: Commons.Color.accent
        Behavior on width { NumberAnimation { duration: 120 } }
      }
    }
    Item { Layout.fillHeight: true; visible: panel.mode === "create" || panel.extracting }
    RowLayout {
      Layout.fillWidth: true
      C.Label { Layout.fillWidth: true; textFormat: Text.PlainText; wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
        text: panel.message || (panel.extracting ? "Automatic uses the threads supported by the archive codec." : panel.mode === "create" ? "Default delegates to 7-Zip." : panel.total + " entries · " + panel.count + " selected" + (panel.count === 1 ? "  |  " + panel.details : "")) }
      Ui.Button { visible: !panel.extracting && panel.pages > 1; text: "Previous"; enabled: !panel.job && panel.page > 0; onClicked: panel.reload("", panel.page-1) }
      C.Label { visible: !panel.extracting && panel.pages > 1; text: (panel.page+1) + " / " + panel.pages }
      Ui.Button { visible: !panel.extracting && panel.pages > 1; text: "Next"; enabled: !panel.job && panel.page+1 < panel.pages; onClicked: panel.reload("", panel.page+1) }
    }
  }
}
