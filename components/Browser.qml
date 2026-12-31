import QtQuick 6.11
import QtQuick.Controls
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../Icons.js" as Icons

Item {
  id: root
  property var shell: null
  property var manifest: null
  property var service: null
  readonly property string pluginId: "xyzlab.omafile"
  readonly property string home: Quickshell.env("HOME") || ""
  signal openRequested()
  signal closeRequested()
  signal dismissRequested()

  property bool pickerWindow: false
  property var pickerRequest: null
  Linkoder { id: linkoder; browser: root }

  property bool split: false
  property int activeSide: 0
  property bool sidebarVisible: true
  property var tabsA: []
  property var tabsB: []
  property int activeA: 0
  property int activeB: 0
  property string dialogMode: ""
  property string dialogValue: ""
  property string dialogTitle: ""
  property string dialogError: ""
  property var dialogPayload: null
  property bool conflictAll: false
  readonly property bool folderConflict: dialogMode === "conflict" && !!(dialogPayload && dialogPayload.info && dialogPayload.info.folders)
  property string confirmAction: ""
  property string settingsSection: "opening"
  readonly property real viewScale: clampViewScale(service ? service.settingNow("viewScale", 1) : 1)
  property var pendingDrop: null
  onMenuOpenChanged: { if (!menuOpen) pendingDrop = null; Qt.callLater(checkArchiveEntry) }
  onMenuEntryChanged: Qt.callLater(checkArchiveEntry)
  property bool menuOpen: false
  property int menuCursor: -1
  property var menuActions: []
  property bool shiftHeld: false
  onShiftHeldChanged: refreshEntryMenu()
  property string focusZone: "pane"
  property int appCursor: 0
  property real menuX: 0
  property real menuY: 0
  property var menuEntry: null
  property string menuKind: ""
  property string statusText: ""
  readonly property bool sevenEnabled: !!service && boolSetting("sevenZipEnabled", false)
  property var sevenFormats: ({})
  property var sevenExtensions: []
  property string sevenStatus: ""
  property int sevenGeneration: 0
  property int sevenProbe: 0
  property string sevenReadablePath: ""
  function checkArchiveEntry() {
    if (sevenProbe && service) service.cancel(sevenProbe)
    sevenProbe = 0; sevenReadablePath = ""
    sevenCursor = 1
    if (!menuOpen || menuKind !== "" || !sevenEnabled || !sevenExtensions.length || picking || !menuEntry || menuEntry.isDir || menuEntry.isBroken || menuEntry.isLink) return
    const entries = compressTargets(menuEntry)
    if (entries.length !== 1) return
    const path = menuEntry.path
    sevenProbe = service.request({op:"sevenzip", action:"identify", path:path}, {
      onDone: m => {
        if (m.id !== sevenProbe) return
        sevenProbe = 0; sevenReadablePath = m.readable ? path : ""; refreshEntryMenu()
      },
      onError: m => { if (m.id === sevenProbe) sevenProbe = 0 }
    })
  }
  onSevenEnabledChanged: Qt.callLater(probeSeven)
  function probeSeven() {
    const generation = ++sevenGeneration
    sevenFormats = ({}); sevenExtensions = []; sevenStatus = ""
    if (!sevenEnabled) return
    service.request({op: "sevenzip", action: "probe"}, {
      onDone: m => { if (generation === sevenGeneration) { sevenFormats = m.formats; sevenExtensions = m.extensions; archivePanel.streamFormats = m.streams || []; refreshEntryMenu(); checkArchiveEntry() } },
      onError: m => { if (generation === sevenGeneration) sevenStatus = m.message }
    })
  }
  function sevenAction(action) {
    const targets = compressTargets(menuEntry)
    if (!targets.length || !pickAllows(action === "create" ? "compress" : "extract")) return
    closeMenu()
    archivePanel.start(action, targets)
  }
  readonly property bool sevenAvailable: sevenEnabled && Object.keys(sevenFormats).length > 0
  property int sevenCursor: 1
  readonly property var sevenActions: ["extract", "create", "view"]
  function sevenAllowed(index) {
    return index === 1 || (!!sevenReadablePath && !!menuEntry && menuEntry.path === sevenReadablePath)
  }
  function sevenLaunch(index) {
    if (!sevenAvailable || picking || !sevenAllowed(index)) return
    const targets = compressTargets(menuEntry)
    if (!targets.length || (index !== 1 && targets.length !== 1)) return
    closeMenu()
    archivePanel.start(sevenActions[index], targets)
  }
  ArchivePanel {
    id: archivePanel
    browser: root
  }
  property bool transfersOpen: false
  property bool transfersMinimized: false
  property bool transfersAutoOpened: false
  readonly property int transferCount: service && service.transfers ? service.transfers.length : 0
  readonly property int runningTransfers: service ? Number(service.activeTransfers) || 0 : 0

  onStatusTextChanged: if (statusText !== "") statusTimer.restart()
  onRunningTransfersChanged: {
    if (runningTransfers > 0) {
      transfersCloseTimer.stop()
      if (!transfersPopTimer.running && !transfersOpen) transfersPopTimer.start()
    } else if (transfersAutoOpened) {
      transfersCloseTimer.restart()
    }
  }
  onTransferCountChanged: if (transferCount === 0) transfersOpen = false

  readonly property var captionOptions: [
    { label: "None", value: "none" },
    { label: "Size, or items in a folder", value: "size" },
    { label: "Type", value: "type" },
    { label: "Modified", value: "modified" },
    { label: "Permissions", value: "permissions" }
  ]
  readonly property var gridCaptions: [
    textSetting("gridCaption1", "none"), textSetting("gridCaption2", "none"), textSetting("gridCaption3", "none")
  ]

  function showTransfers(open) {
    transfersOpen = open && transferCount > 0
    transfersAutoOpened = false
    transfersMinimized = !open
    transfersCloseTimer.stop()
  }

  Timer {
    id: statusTimer
    interval: 4000
    onTriggered: root.statusText = ""
  }

  Timer {
    id: transfersPopTimer
    interval: 900
    onTriggered: {
      if (root.runningTransfers > 0 && !root.transfersMinimized && !root.transfersOpen) {
        root.transfersOpen = true
        root.transfersAutoOpened = true
      }
    }
  }

  Timer {
    id: transfersCloseTimer
    interval: 4000
    onTriggered: {
      if (root.runningTransfers === 0 && root.transfersAutoOpened) {
        root.transfersOpen = false
        root.transfersAutoOpened = false
      }
    }
  }
  property string appFilter: ""
  property bool appAlways: false
  readonly property bool appChoiceReady: {
    var count = filteredApps().length
    if (canRunTyped && (appCursor < 0 || count === 0)) return true
    return appCursor >= 0 && appCursor < count
  }
  readonly property bool canRunTyped: dialogMode === "openwith"
    && Model.tokenizeCommand(appFilter).length > 0
  property bool findMode: false
  property bool connectAnonymous: false
  property string connectStatus: ""
  property bool connectFailed: false
  property string unlockStatus: ""
  property bool unlockFailed: false
  property bool unlockBusy: false
  function startPath() {
    return service ? service.startPath() : (home || "/")
  }
  function defaultTab(path) {
    return {
      path: path || startPath(),
      view: Model.normalizeViewMode(service ? String(service.settingNow("defaultView", "list")) : "list"),
      sortBy: service ? String(service.settingNow("sortBy", "name")) : "name",
      descending: false,
      hidden: service ? service.settingNow("showHidden", false) === true : false,
      filter: ""
    }
  }
  function inheritedTab(fromSide, path) {
    var p = paneFor(fromSide)
    var tab = defaultTab(path || p.path)
    if (!p.ready) return tab
    tab.view = Model.normalizeViewMode(p.view)
    tab.sortBy = p.sortBy
    tab.descending = p.descending
    tab.hidden = p.showHidden
    return tab
  }
  function paneFor(side) {
    return side === 1 ? paneB : paneA
  }
  function tabsFor(side) {
    return side === 1 ? tabsB : tabsA
  }
  function setTabs(side, value) {
    if (side === 1) tabsB = value
    else tabsA = value
  }
  function activeIndexFor(side) {
    return side === 1 ? activeB : activeA
  }
  function setActiveIndex(side, value) {
    if (side === 1) activeB = value
    else activeA = value
  }
  function activePane() {
    return paneFor(activeSide)
  }
  function captureTab(side) {
    var p = paneFor(side)
    return {
      path: p.path, view: p.view, sortBy: p.sortBy,
      descending: p.descending, hidden: p.showHidden, filter: p.filter
    }
  }
  function storeCurrentTab(side) {
    var list = tabsFor(side).slice()
    var idx = activeIndexFor(side)
    if (idx < 0 || idx >= list.length) return
    list[idx] = captureTab(side)
    setTabs(side, list)
  }
  function applyTab(side, tab) {
    var p = paneFor(side)
    p.ready = false
    p.view = Model.normalizeViewMode(tab.view)
    p.sortBy = tab.sortBy || "name"
    p.descending = tab.descending === true
    p.filter = tab.filter || ""
    p.showHidden = tab.hidden === true
    p.dirsFirst = service ? service.settingNow("sortDirsFirst", true) === true : true
    p.thumbnails = service ? service.settingNow("thumbnails", true) !== false : true
    p.ready = true
    p.navigate(tab.path, true)
  }
  function selectTab(side, index) {
    var list = tabsFor(side)
    if (index < 0 || index >= list.length) return
    storeCurrentTab(side)
    setActiveIndex(side, index)
    applyTab(side, tabsFor(side)[index])
    activeSide = side
    rememberSession()
  }
  function newTab(side, path) {
    storeCurrentTab(side)
    var list = tabsFor(side).slice()
    list.push(inheritedTab(side, path))
    setTabs(side, list)
    setActiveIndex(side, list.length - 1)
    applyTab(side, list[list.length - 1])
    activeSide = side
    rememberSession()
  }
  property var closedTabs: []

  function closeTab(side, index) {
    storeCurrentTab(side)
    var list = tabsFor(side).slice()
    if (list.length <= 1) {
      if (split) closePaneSide(side)
      else requestClose()
      return
    }
    var gone = closedTabs.slice()
    gone.push({ side: side, index: index, tab: list[index] })
    if (gone.length > 20) gone.shift()
    closedTabs = gone
    list.splice(index, 1)
    var idx = activeIndexFor(side)
    if (idx >= list.length) idx = list.length - 1
    else if (index < idx) idx = idx - 1
    setTabs(side, list)
    setActiveIndex(side, idx)
    applyTab(side, list[idx])
    rememberSession()
  }
  function restoreClosedTab() {
    if (closedTabs.length === 0) { statusText = "No closed tabs"; return }
    var gone = closedTabs.slice()
    var last = gone.pop()
    closedTabs = gone
    var side = last.side === 1 && split ? 1 : 0
    storeCurrentTab(side)
    var list = tabsFor(side).slice()
    var at = Math.max(0, Math.min(list.length, Number(last.index) || 0))
    list.splice(at, 0, last.tab)
    setTabs(side, list)
    setActiveIndex(side, at)
    applyTab(side, list[at])
    activeSide = side
    rememberSession()
  }

  function jumpToTab(index) {
    var list = tabsFor(activeSide)
    if (index < 0 || index >= list.length) return
    selectTab(activeSide, index)
  }

  function moveTab(delta) {
    var side = activeSide
    storeCurrentTab(side)
    var list = tabsFor(side).slice()
    var from = activeIndexFor(side)
    var to = from + delta
    if (to < 0 || to >= list.length) return
    var tab = list.splice(from, 1)[0]
    list.splice(to, 0, tab)
    setTabs(side, list)
    setActiveIndex(side, to)
    rememberSession()
  }

  function closePaneSide(side) {
    if (side === 0) {
      storeCurrentTab(1)
      tabsA = tabsB
      activeA = activeB
      applyTab(0, tabsA[activeA])
    }
    tabsB = []
    activeB = 0
    split = false
    activeSide = 0
    rememberSession()
  }

  function toggleSplit() {
    split = !split
    if (split && tabsB.length === 0) {
      tabsB = [inheritedTab(0, paneA.path)]
      activeB = 0
      applyTab(1, tabsB[0])
    }
    if (!split) activeSide = 0
    rememberSession()
  }
  function otherSide() {
    return activeSide === 1 ? 0 : 1
  }
  function rememberSession() {
    if (!service || !sessionRestored || pickerWindow) return
    storeCurrentTab(activeSide)
    service.rememberSession({
      split: split, activeSide: activeSide, sidebar: sidebarVisible,
      tabsA: tabsFor(0), tabsB: tabsFor(1), activeA: activeA, activeB: activeB
    })
  }
  function restoreSession() {
    var s = service && !pickerWindow ? service.session : null
    if (s && s.tabsA && s.tabsA.length > 0) {
      tabsA = s.tabsA
      activeA = Math.max(0, Math.min(s.tabsA.length - 1, Number(s.activeA) || 0))
      sidebarVisible = s.sidebar !== false
      split = s.split === true
      if (s.tabsB && s.tabsB.length > 0) {
        tabsB = s.tabsB
        activeB = Math.max(0, Math.min(s.tabsB.length - 1, Number(s.activeB) || 0))
      }
    } else {
      tabsA = [defaultTab(startPath())]
      activeA = 0
    }
    applyTab(0, tabsA[activeA])
    if (split && tabsB.length > 0) applyTab(1, tabsB[activeB])
  }
  function open(payloadJson) {
    closingFromHost = false
    var target = ""
    var wantDialog = ""
    var wantSelect = ""
    var wantPick = false
    if (payloadJson) {
      try {
        var parsed = JSON.parse(String(payloadJson))
        if (parsed && typeof parsed.path === "string") target = parsed.path
        if (parsed && typeof parsed.dialog === "string") wantDialog = parsed.dialog
        if (parsed && typeof parsed.select === "string") wantSelect = parsed.select
        if (parsed && parsed.pick === true) wantPick = true
      } catch (e) {
      }
    }
    ensureSession()
    root.openRequested()
    Qt.callLater(function () {
      if (target) activePane().navigate(target)
      keyCatcher.forceActiveFocus()
      if (wantSelect) {
        var pane = activePane()
        selectTimer.pendingName = wantSelect
        selectTimer.pendingPane = pane
        selectTimer.restart()
      }
      if (wantDialog === "shortcuts") showDialog("shortcuts", "Keyboard shortcuts", "", null)
      if (wantPick) beginPickSession()
    })
  }
  function close() {
    root.closeRequested()
  }
  readonly property bool holdsUnsaved: textEditor.dirty
  function requestClose() {
    if (textEditor.dirty) {
      textEditor.requestClose()
      return
    }
    if (pickerRequest) answerPick({ ok: false })
    rememberSession()
    root.dismissRequested()
  }

  readonly property var pick: pickerRequest
  readonly property bool picking: pick !== null && pick !== undefined
  readonly property bool pickSaving: picking && (pick.mode === "save" || pick.mode === "savefiles")
  readonly property bool pickNeedsName: picking && pick.mode === "save"
  property int pickFilter: -1
  property bool pickInputHeld: false
  property bool pickTypedEarly: false
  readonly property int pickKeyDelay: 600
  readonly property var pickBlockedActions: ({
    cut: true, paste: true, rename: true, trash: true, delete: true, restore: true, emptytrash: true,
    extract: true, compress: true, transcode: true, edittext: true, duplicates: true, properties: true, newfile: true, newlink: true, terminal: true, agent: true,
    openwith: true, editor: true, undo: true, redo: true, drop: true, transfer: true,
    "place:emptytrash": true, "place:clearrecent": true, "place:properties": true
  })

  function pickAllows(action) {
    if (!picking || pickBlockedActions[action] !== true) return true
    statusText = "Not available while choosing for an app"
    return false
  }

  function withoutPickBlocked(items) {
    if (!picking) return items
    var out = []
    for (var i = 0; i < items.length; i++) {
      var item = items[i]
      if (pickBlockedActions[item.key] === true) continue
      if (item.label === "" && (out.length === 0 || out[out.length - 1].label === "")) continue
      out.push(item)
    }
    while (out.length > 0 && out[out.length - 1].label === "") out.pop()
    return out
  }

  Component.onDestruction: {
    if (sevenProbe && service) service.cancel(sevenProbe)
    if (pickerRequest) answerPick({ ok: false })
    stopUsageScan()
    releasePropsPin()
  }

  onDialogModeChanged: if (dialogMode !== "properties") {
    stopUsageScan()
    releasePropsPin()
  }

  function answerPick(result) {
    var request = pickerRequest
    pickerRequest = null
    if (service && request) service.finishPick(result, request)
  }

  function pickFilters() {
    return picking && pick.filters && pick.filters.length ? pick.filters : []
  }

  function pickPatterns() {
    var list = pickFilters()
    if (pickFilter < 0 || pickFilter >= list.length) return []
    return list[pickFilter].patterns || []
  }

  function pickTitle() {
    if (!picking) return ""
    var app = pickAppLabel()
    return app ? pickBaseTitle() + " (" + app + ")" : pickBaseTitle()
  }

  function pickBaseTitle() {
    if (pick.title) return String(pick.title)
    if (pick.mode === "save") return "Save file"
    if (pick.mode === "savefiles") return "Choose a folder to save into"
    if (pick.directory) return "Choose a folder"
    return pick.multiple ? "Choose files" : "Choose a file"
  }

  function pickAppLabel() {
    var id = String((picking && pick.appId) || "")
    return /^[A-Za-z0-9._-]{1,255}$/.test(id) ? "for " + id : ""
  }

  function pickLinkNames(entries) {
    var out = []
    for (var i = 0; i < entries.length; i++) if (entries[i].isLink || entries[i].isBroken) out.push(entries[i].name)
    return out
  }

  function askPickReplace(name, target) {
    confirmAction = "pickreplace"
    confirm.message = "\"" + name + "\" already exists. Replace it?"
    confirm.confirmText = "Replace"
    dialogPayload = [target]
    confirm.opened = true
    keyCatcher.forceActiveFocus()
  }

  function pickAcceptLabel() {
    if (picking && pick.acceptLabel) return String(pick.acceptLabel).replace(/_/g, "")
    if (pickSaving) return "Save"
    return "Select"
  }

  function beginPickSession() {
    if (!picking) return
    closeMenu()
    if (dialogMode !== "") closeDialog()
    if (previewOpen) closePreview()
    var filters = pickFilters()
    var wanted = Number(pick.currentFilter)
    pickFilter = filters.length === 0 ? -1
      : (isFinite(wanted) && wanted >= 0 && wanted < filters.length ? wanted : 0)
    var folder = String(pick.currentFolder || "")
    if (!folder && pick.currentFile) folder = Model.dirname(String(pick.currentFile))
    var p = activePane()
    if (folder) p.navigate(folder)
    var name = String(pick.currentName || "")
    if (!name && pick.currentFile) name = Model.basename(String(pick.currentFile))
    pickNameField.text = name
    keyCatcher.forceActiveFocus()
    pickTypedEarly = false
    pickInputHeld = true
    pickHoldTimer.restart()
  }

  function holdPickKey() {
    pickTypedEarly = true
    pickHoldTimer.restart()
  }

  function releasePickInput() {
    pickInputHeld = false
    if (!picking) return
    if (pickTypedEarly)
      statusText = pickNeedsName ? "Ignored typing from before the chooser opened. Click the name to type one"
        : "Ignored typing from before the chooser opened"
    else if (pickNeedsName) focusPickName()
  }

  function focusPickName() {
    var name = String(pickNameField.text || "")
    pickNameField.forceActiveFocus()
    var dot = name.lastIndexOf(".")
    if (dot > 0) pickNameField.select(0, dot)
    else pickNameField.selectAll()
  }

  function completePick(paths) {
    if (!picking) return
    answerPick({ ok: true, paths: paths, filter: pickFilter })
    rememberSession()
    root.dismissRequested()
  }

  function cancelPick() {
    if (!picking) return
    answerPick({ ok: false })
    rememberSession()
    root.dismissRequested()
  }

  function pickTargetFolder() {
    var p = activePane()
    var sel = p.selectedEntries
    if (sel.length === 1 && sel[0].isDir) {
      if (!sel[0].isLink) return sel[0].path
      statusText = "\"" + sel[0].name + "\" is a link. Open it and choose from inside"
      return null
    }
    return p.virtualView ? "" : (p.realPath || p.path)
  }

  function acceptPick(entries) {
    if (!picking || pickInputHeld) return
    var p = activePane()
    if (pick.mode === "save") {
      var name = String(pickNameField.text || "").trim()
      if (!name) { statusText = "Type a name to save as"; pickNameField.forceActiveFocus(); return }
      if (name.indexOf("/") >= 0) { statusText = "The name cannot contain a slash"; return }
      if (!Model.isPlainFileName(name)) { statusText = "That name is not allowed"; return }
      if (p.virtualView) { statusText = "Pick a folder to save into"; return }
      var target = Model.joinPath(p.realPath || p.path, name)
      var request = pick
      service.statPaths([target], function (items) {
        if (root.pick !== request) return
        var item = items && items.length > 0 ? items[0] : null
        if (item && item.error === "ENOENT") {
          root.completePick([target])
          return
        }
        if (item && !item.error && item.linkTarget !== null && item.linkTarget !== undefined) {
          root.statusText = "\"" + name + "\" is a link. Choose another name"
          return
        }
        if (!item || item.error) {
          root.statusText = "Could not check \"" + name + "\""
          return
        }
        root.askPickReplace(name, target)
      })
      return
    }
    if (pick.mode === "savefiles") {
      var folder = pickTargetFolder()
      if (folder === null) return
      if (!folder) { statusText = "Pick a folder to save into"; return }
      var names = pick.files || []
      var out = []
      for (var n = 0; n < names.length; n++) {
        if (!Model.isPlainFileName(names[n])) {
          statusText = "The app asked to save under a name that is not allowed"
          cancelPick()
          return
        }
        out.push(Model.joinPath(folder, String(names[n])))
      }
      completePick(out)
      return
    }
    if (pick.directory) {
      var dir = pickTargetFolder()
      if (dir) completePick([dir])
      return
    }
    var chosen = entries || p.selectedEntries
    var links = pickLinkNames(chosen)
    if (links.length > 0) {
      statusText = "\"" + links[0] + "\" is a link. Choose the file it points to instead"
      return
    }
    var files = []
    for (var k = 0; k < chosen.length; k++) if (!chosen[k].isDir) files.push(chosen[k].path)
    if (files.length === 0) {
      var cursor = p.cursorEntry()
      if (cursor && cursor.isDir && chosen.length <= 1) p.openEntry(cursor)
      else statusText = "Select a file"
      return
    }
    completePick(pick.multiple ? files : [files[0]])
  }
  function showDialog(mode, title, value, payload) {
    if (propsApplying) return
    if (dialogMode === "unlock") forgetUnlock()
    if (mode === "settings") {
      editorOwnTyping = false
      if (service) service.refreshDefaults()
    }
    dialogMode = mode
    dialogTitle = title
    dialogValue = value || ""
    dialogPayload = payload || null
    dialogError = ""
    appFilter = ""
    appAlways = false
    Qt.callLater(function () {
      if (dialogMode === "newlink") {
        dialogField.text = root.dialogValue
        linkTargetField.text = ""
        linkTargetField.forceActiveFocus()
      } else if (dialogMode === "rename" || dialogMode === "newfolder" || dialogMode === "newfile" || dialogMode === "path"
          || dialogMode === "bookmarkname" || dialogMode === "compress") {
        dialogField.text = root.dialogValue
        dialogField.forceActiveFocus()
        if (dialogMode === "rename") {
          var dot = root.dialogValue.lastIndexOf(".")
          if (dot > 0) dialogField.select(0, dot)
          else dialogField.selectAll()
        } else dialogField.selectAll()
      } else if (dialogMode === "openwith") {
        appField.text = ""
        root.appCursor = 0
        appField.forceActiveFocus()
      } else if (dialogMode === "connect") {
        var saved = root.service ? root.service.settingsForServer(root.dialogValue) : null
        root.connectStatus = root.dialogPayload && root.dialogPayload.error ? String(root.dialogPayload.error) : ""
        root.connectFailed = root.connectStatus !== ""
        serverField.text = root.dialogValue
        userField.text = saved ? String(saved.user || "") : ""
        domainField.text = saved ? String(saved.domain || "") : ""
        passwordField.text = ""
        root.connectAnonymous = saved ? saved.anonymous === true : false
        if (root.connectFailed && !root.connectAnonymous) passwordField.forceActiveFocus()
        else serverField.forceActiveFocus()
      } else if (dialogMode === "unlock") {
        root.forgetPassphrase()
        unlockField.forceActiveFocus()
      } else if (dialogMode === "editorpick") {
        editorCustomField.text = ""
        keyCatcher.forceActiveFocus()
      }
    })
  }
  function forgetPassphrase() {
    unlockField.text = ""
  }
  function forgetUnlock() {
    forgetPassphrase()
    unlockStatus = ""
    unlockFailed = false
  }
  function closeDialog() {
    if (propsApplying) return
    if (dialogMode === "unlock") forgetUnlock()
    dialogMode = ""
    dialogPayload = null
    dialogError = ""
    keyCatcher.forceActiveFocus()
    if (pendingConflicts.length > 0) Qt.callLater(showNextConflict)
  }
  property string quickConnecting: ""
  function openServer(uri) {
    var address = String(uri || "")
    if (!service || !address || !service.isRememberedServer(address)) {
      showDialog("connect", "Connect to a server", address, null)
      return
    }
    if (quickConnecting === address) return
    var saved = service.settingsForServer(address)
    var label = Model.serverLabel(address)
    var key = Model.serverKeyOf(address)
    var mounts = service.networkMounts()
    var connected = false
    for (var i = 0; i < mounts.length; i++)
      if (mounts[i].host && Model.serverKey(mounts[i].user, mounts[i].host, mounts[i].port) === key) connected = true
    quickConnecting = address
    statusText = (connected ? "Opening " : "Connecting to ") + label
    service.connectToServer(address, saved.user, saved.domain, "", saved.anonymous === true,
      function (m) {
        root.quickConnecting = ""
        root.statusText = connected ? "" : "Connected to " + label
        var target = String(m.path || "")
        if (target) root.activePane().navigate(target)
      },
      function (m) {
        root.quickConnecting = ""
        var message = String(m.message || "Could not connect")
        if (root.dialogMode !== "") {
          root.statusText = "Could not connect to " + label + ": " + message
          return
        }
        root.statusText = ""
        root.showDialog("connect", "Connect to " + label, address,
          { error: message + ". Check the details and try again." })
      })
  }
  function submitConnect() {
    if (!service) return
    var uri = String(serverField.text || "").trim()
    if (!uri) {
      connectStatus = "Enter an address"
      connectFailed = true
      return
    }
    connectStatus = "Connecting"
    connectFailed = false
    service.connectToServer(uri, userField.text, domainField.text, passwordField.text,
      connectAnonymous,
      function (m) {
        root.connectStatus = ""
        root.connectFailed = false
        passwordField.text = ""
        var target = String(m.path || "")
        root.closeDialog()
        if (target) root.activePane().navigate(target)
      },
      function (m) {
        root.connectStatus = String(m.message || "Could not connect")
        root.connectFailed = true
      })
  }
  function submitDialog() {
    var p = activePane()
    if (dialogMode === "transcode") {
      var job = dialogPayload
      closeDialog()
      if (!job || !job.targets || job.targets.length === 0) return
      var remembered = {}
      for (var k in transcodeLast) remembered[k] = transcodeLast[k]
      remembered[job.kind] = { format: transcodeFormat, size: transcodeResolution }
      transcodeLast = remembered
      transcodeNow(job.targets)
      return
    }
    var value = String(dialogField.text || "").trim()
    if (dialogMode === "path") {
      closeDialog()
      p.navigate(value)
      return
    }
    if (dialogMode === "bookmarkname") {
      var place = dialogPayload
      closeDialog()
      if (place && place.path) service.renameBookmark(place.path, value)
      return
    }
    if (dialogMode === "newlink") {
      var target = Model.resolveTargetPath(String(linkTargetField.text || ""), p.path, root.home)
      if (target === "" || target === "/") {
        dialogError = "Enter the path to link to"
        return
      }
      var linkName = value !== "" ? value : Model.basename(target)
      if (linkName === "" || linkName === "." || linkName === ".." || linkName.indexOf("/") >= 0) {
        dialogError = "Name cannot contain a slash"
        return
      }
      var link = Model.joinPath(p.path, linkName)
      if (link === target) {
        dialogError = "A link cannot point at itself"
        return
      }
      service.makeLink(link, target,
        function () { closeDialog(); p.refresh() },
        function (m) { root.dialogError = String(m.message || "Could not create the link") })
      return
    }
    if (!value) {
      dialogError = "Name cannot be empty"
      return
    }
    if (value.indexOf("/") >= 0) {
      dialogError = "Name cannot contain a slash"
      return
    }
    if (dialogMode === "compress") {
      var targets = dialogPayload || []
      var archiveName = value + compressFormat
      closeDialog()
      if (targets.length > 0) compressNow(targets, archiveName)
      return
    }
    if (dialogMode === "newfolder") {
      var folder = Model.joinPath(p.path, value)
      service.makeDirectory(folder,
        function () {
          closeDialog()
          if (!root.picking) { p.refresh(); return }
          p.navigate(folder)
          if (root.pickNeedsName) pickNameField.forceActiveFocus()
        },
        function (m) { root.dialogError = String(m.message || "Could not create the folder") })
    } else if (dialogMode === "newfile") {
      service.makeFile(Model.joinPath(p.path, value),
        function () { closeDialog(); p.refresh() },
        function (m) { root.dialogError = String(m.message || "Could not create the file") })
    } else if (dialogMode === "rename") {
      var entry = dialogPayload
      if (!entry) return closeDialog()
      service.renamePath(entry.path, value,
        function () { closeDialog(); p.refresh() },
        function (m) { root.dialogError = String(m.message || "Could not rename") })
    }
  }
  function doCopy() {
    var p = activePane()
    var paths = p.selectedPaths()
    if (paths.length === 0) return
    service.setClipboard("copy", paths)
    statusText = Model.formatCount(paths.length, "item copied", "items copied")
  }
  function doCut() {
    if (!pickAllows("cut")) return
    var p = activePane()
    var paths = p.selectedPaths()
    if (paths.length === 0) return
    service.setClipboard("cut", paths)
    statusText = Model.formatCount(paths.length, "item cut", "items cut")
  }
  function doPaste() {
    if (!service || !pickAllows("paste")) return
    var pane = activePane()
    if (pane.virtualView || !pane.path) return
    var dest = pane.path
    service.readSystemClipboard(function (sys) {
      var clip = sys || service.clipboard
      if (clip && clip.image && (!clip.paths || clip.paths.length === 0)) {
        service.pasteImage(dest, clip.image, function (path) {
          root.statusText = "Pasted " + Model.basename(path)
        }, function (m) {
          root.statusText = String(m.message || "Could not paste the image")
        })
        return
      }
      if (!clip || !clip.paths || clip.paths.length === 0) {
        root.statusText = "Nothing to paste"
        return
      }
      service.beginTransfer(clip.mode === "cut" ? "move" : "copy", clip.paths, dest, "ask", root)
      if (clip.mode === "cut") {
        service.clearClipboard()
        service.clearSystemClipboard()
      }
    })
  }

  function handleDrop(urls, dest, position) {
    closeMenu()
    if (!service || !pickAllows("drop")) return
    var paths = []
    for (var i = 0; i < urls.length; i++) {
      var u = String(urls[i])
      if (u.indexOf("file://") !== 0) continue
      var path
      try { path = decodeURIComponent(u.substring(7)) } catch (e) { continue }
      if (dest !== "trash:") {
        if (path === dest || dest.indexOf(path + "/") === 0) continue
        if (Model.parentPath(path) === dest) continue
      }
      paths.push(path)
    }
    if (paths.length === 0) return
    if (dest === "trash:") {
      if (allGvfs(paths)) askDelete(paths)
      else performTrash(paths)
      return
    }
    var action = service.settingNow("dropAction", "auto")
    if (action === "copy" || action === "move") {
      transferDrop(action, paths, dest)
      return
    }
    if (action !== "ask") {
      service.sameDevice(paths[0], dest, function (same) {
        root.transferDrop(same ? "move" : "copy", paths, dest)
      })
      return
    }
    pendingDrop = { paths: paths, dest: dest }
    menuEntry = null
    menuKind = "drop"
    menuActions = [
      { key: "drop:copy", label: "Copy", glyph: Icons.actionGlyph("copy") },
      { key: "drop:move", label: "Move", glyph: Icons.actionGlyph("cut") },
      { key: "drop:cancel", label: "Cancel" }
    ]
    var pt = position ? keyCatcher.mapFromGlobal(position.x, position.y) : Qt.point(width / 2, height / 2)
    menuX = pt.x
    menuY = pt.y
    menuCursor = -1
    menuOpen = true
    keyCatcher.forceActiveFocus()
  }

  function transferDrop(action, paths, dest) {
    if (!pickAllows("drop")) return
    service.beginTransfer(action, paths, dest, "ask", root)
    statusText = (action === "move" ? "Moving " : "Copying ") + Model.formatCount(paths.length, "item", "items")
      + " to " + Model.basename(dest)
  }
  function clampViewScale(value) {
    var n = Number(value)
    if (!isFinite(n) || n <= 0) return 1
    return Math.max(minViewScale, Math.min(maxViewScale, Math.round(n * 20) / 20))
  }
  readonly property real minViewScale: 0.5
  readonly property real maxViewScale: 3
  function setViewScale(value) {
    var next = clampViewScale(value)
    if (next !== viewScale) applySettingNow("viewScale", next)
    statusText = "View size " + Math.round(next * 100) + "%"
  }
  function nudgeViewScale(delta) {
    setViewScale(viewScale + delta)
  }
  function transferToOtherPane(op) {
    if (!split || !pickAllows("transfer")) return
    var from = activePane()
    var to = paneFor(otherSide())
    var paths = from.selectedPaths()
    if (paths.length === 0) return
    service.beginTransfer(op, paths, to.path, "ask", root)
  }
  function trashRoot() {
    return service && typeof service.trashFilesPath === "function" ? service.trashFilesPath() : ""
  }
  function allGvfs(paths) {
    if (!service || typeof service.isGvfsPath !== "function") return false
    var list = paths || []
    if (list.length === 0) return false
    for (var i = 0; i < list.length; i++)
      if (!service.isGvfsPath(String(list[i]))) return false
    return true
  }
  function paneInTrash(p) {
    return p !== null && p !== undefined && !p.virtualView && Model.isTrashPath(p.path, trashRoot())
  }
  function doTrash(given) {
    if (!pickAllows("trash")) return
    var paths = given || activePane().selectedPaths()
    if (paths.length === 0) return
    if (Model.allInTrash(paths, trashRoot())) return askDelete(paths)
    if (allGvfs(paths)) return askDelete(paths)
    if (service.settingNow("useTrash", true) !== true) return askDelete(paths)
    if (service.settingNow("confirmTrash", true) !== true) return performTrash(paths)
    confirmAction = "trash"
    confirm.message = "Move " + Model.formatCount(paths.length, "item", "items") + " to trash?"
    confirm.confirmText = "Move to trash"
    dialogPayload = paths
    confirm.opened = true
  }
  function performTrash(paths) {
    if (!pickAllows("trash")) return
    var p = activePane()
    service.trashPaths(paths, function (m) {
      p.refresh()
      var results = m && m.results ? m.results : []
      var ok = root.countOk(results)
      root.statusText = ok === paths.length
        ? Model.formatCount(ok, "item moved to trash", "items moved to trash")
        : (ok === 0 ? "Could not move to trash" : "Moved " + ok + " of " + paths.length + " to trash") + root.firstProblem(results)
    }, function (m) {
      root.statusText = "Could not move to trash: " + String((m && m.message) || "unknown error")
    })
  }
  function askDelete(paths) {
    if (!pickAllows("delete")) return
    var targets = paths || activePane().selectedPaths()
    if (targets.length === 0) return
    if (service.settingNow("confirmDelete", true) !== true) return performDelete(targets)
    confirmAction = "delete"
    confirm.message = "Permanently delete " + Model.formatCount(targets.length, "item", "items") + "? This cannot be undone."
    confirm.confirmText = "Delete"
    dialogPayload = targets
    confirm.opened = true
  }
  function performDelete(paths) {
    if (!pickAllows("delete")) return
    service.deletePaths(paths, function (m) {
      root.refreshPanes()
      var results = m && m.results ? m.results : []
      var ok = root.countOk(results)
      root.statusText = ok === paths.length
        ? Model.formatCount(ok, "item deleted", "items deleted")
        : (ok === 0 ? "Could not delete" : "Deleted " + ok + " of " + paths.length) + root.firstProblem(results)
    }, function (m) {
      root.statusText = "Could not delete: " + String((m && m.message) || "unknown error")
    })
  }
  function countOk(results) {
    var ok = 0
    var list = results || []
    for (var i = 0; i < list.length; i++) if (list[i] && list[i].ok) ok++
    return ok
  }
  function firstProblem(results) {
    var list = results || []
    for (var i = 0; i < list.length; i++)
      if (list[i] && list[i].ok === false) return ": " + String(list[i].message || "failed")
    return ""
  }
  function restorablePaths() {
    var p = activePane()
    var paths = p.selectedPaths()
    if (paths.length === 0 && p.cursorEntry()) paths = [p.cursorEntry().path]
    var top = trashRoot()
    return paths.filter(function (path) { return Model.trashItemNames([path], top).length === 1 })
  }
  function doRestore() {
    if (!pickAllows("restore")) return
    var paths = restorablePaths()
    if (paths.length === 0 || !service) return
    service.restoreFromTrash(paths, function (m) {
      var ok = 0
      var results = m && m.results ? m.results : []
      for (var i = 0; i < results.length; i++) if (results[i].ok) ok++
      root.statusText = ok === paths.length
        ? Model.formatCount(ok, "item restored", "items restored")
        : "Restored " + ok + " of " + paths.length + root.firstProblem(results)
      root.refreshPanes()
    }, function (m) {
      root.statusText = String(m && m.message ? m.message : "Could not restore")
    })
  }
  function askEmptyTrash() {
    if (!pickAllows("emptytrash")) return
    if (!service || service.trashCount <= 0) return
    if (service.settingNow("confirmDelete", true) !== true) return performEmptyTrash()
    confirmAction = "emptytrash"
    confirm.message = "Permanently delete all " + Model.formatCount(service.trashCount, "item", "items")
      + " in the trash? This cannot be undone."
    confirm.confirmText = "Empty trash"
    dialogPayload = null
    confirm.opened = true
  }
  function askClearRecent() {
    if (picking || !service) return
    confirmAction = "clearrecent"
    confirm.message = "Clear all local files and folders from Recent, and Omafile's recent folders? The files and folders will stay on disk."
    confirm.confirmText = "Clear Recent"
    dialogPayload = null
    confirm.opened = true
  }
  function forgetRecent(paths) {
    if (picking || !service || (paths !== null && !paths.length)) return
    service.forgetRecent(paths, function (m) {
      if (paths === null) root.statusText = m.removed > 0 ? "Recent cleared" : "No files in Recent, recent folders cleared"
      else root.statusText = m.removed > 0 ? "Removed from Recent" : "Nothing removed, already gone from Recent"
    }, function (m) { root.statusText = m.message || "Could not update Recent" })
  }
  function performEmptyTrash() {
    if (!service) return
    service.emptyTrash(function (m) {
      var panes = split ? [paneA, paneB] : [paneA]
      for (var i = 0; i < panes.length; i++) {
        var p = panes[i]
        var top = Model.trashRootOf(p.path, root.trashRoot())
        if (!p.virtualView && top !== "" && Model.normalizePath(p.path) !== top) p.navigate(top)
        else p.refresh()
      }
      var left = Number(m && m.left) || 0
      var failed = m && m.failed ? m.failed : []
      root.statusText = left === 0 ? "Trash emptied"
        : "Could not empty the trash: " + Model.formatCount(left, "item", "items") + " left"
          + (failed.length > 0 ? ". " + String(failed[0].message || "") : "")
    }, function (m) {
      root.statusText = "Could not empty the trash: " + String((m && m.message) || "unknown error")
    })
  }
  function doRename() {
    if (!pickAllows("rename")) return
    var p = activePane()
    var entry = p.cursorEntry()
    var sel = p.selectedEntries
    if (sel.length === 1) entry = sel[0]
    if (!entry) return
    showDialog("rename", "Rename", entry.name, entry)
  }
  function openSelection() {
    activePane().activateCursor()
  }
  function handleOpenRequest(entry) {
    if (!entry || !service) return
    if (picking) {
      if (pickNeedsName) pickNameField.text = entry.name
      else if (!pickSaving && !pick.directory) acceptPick([entry])
      return
    }
    if (extractsOnOpen(entry)) {
      extractArchives([entry])
      return
    }
    service.openExternally(entry.path)
    afterLaunch()
  }

  function extractsOnOpen(entry) {
    return boolSetting("extractOnOpen", false) && Model.isArchive(entry)
  }

  function selectionTargets(entry) {
    if (!entry) return []
    var p = activePane()
    var sel = p ? p.selectedEntries : []
    for (var i = 0; i < sel.length; i++) if (sel[i].path === entry.path) {
      var out = []
      for (var j = 0; j < sel.length; j++) out.push(sel[j])
      return out
    }
    return [entry]
  }

  function targetPaths(entries) {
    var out = []
    for (var i = 0; i < entries.length; i++) out.push(entries[i].path)
    return out
  }

  function archiveTargets(entry) {
    var source = selectionTargets(entry)
    var list = []
    for (var j = 0; j < source.length; j++) if (Model.isArchive(source[j])) list.push(source[j])
    return list
  }

  function extractArchives(entries) {
    if (!service || entries.length === 0 || !pickAllows("extract")) return
    var p = activePane()
    var pending = entries.length
    var failed = 0
    var last = ""
    statusText = entries.length === 1 ? "Extracting " + entries[0].name
      : "Extracting " + Model.formatCount(entries.length, "archive", "archives")
    function finished() {
      pending--
      if (pending > 0 || last === "") return
      root.statusText = failed > 0
        ? "Extracted to " + Model.basename(last) + ", " + Model.formatCount(failed, "archive failed", "archives failed")
        : "Extracted to " + Model.basename(last)
      if (p.path !== Model.parentPath(last)) return
      p.refresh()
      selectTimer.pendingName = Model.basename(last)
      selectTimer.pendingPane = p
      selectTimer.restart()
    }
    for (var i = 0; i < entries.length; i++) {
      (function (entry) {
        service.extractArchive(entry.path, function (m) {
          last = String(m.path || "")
          finished()
        }, function (m) {
          failed++
          root.statusText = m && m.code === "ECANCELED" ? "Extraction of " + entry.name + " cancelled"
            : "Could not extract " + entry.name + ": " + String((m && m.message) || "")
          finished()
        })
      })(entries[i])
    }
  }

  property string compressFormat: ".zip"

  function compressTargets(entry) {
    var p = activePane()
    if (!entry || !p || p.virtualView || paneInTrash(p)) return []
    var sel = p.selectedEntries
    var inSelection = false
    for (var i = 0; i < sel.length; i++) if (sel[i].path === entry.path) inSelection = true
    var list = inSelection ? sel : [entry]
    var folder = Model.parentPath(list[0].path)
    for (var j = 1; j < list.length; j++) if (Model.parentPath(list[j].path) !== folder) return []
    var out = []
    for (var k = 0; k < list.length; k++) out.push(list[k])
    return out
  }

  function askCompress(entry) {
    if (!pickAllows("compress")) return
    var targets = compressTargets(entry)
    if (targets.length === 0) return
    showDialog("compress", "Compress " + (targets.length === 1 ? targets[0].name : Model.formatCount(targets.length, "item", "items")),
      Model.compressName(targets), targets)
  }

  function compressNow(targets, name) {
    var p = activePane()
    var paths = []
    for (var i = 0; i < targets.length; i++) paths.push(targets[i].path)
    statusText = "Compressing " + name
    service.compressPaths(paths, name, function (m) {
      var out = String(m.path || "")
      root.statusText = "Compressed to " + Model.basename(out)
      if (p.path !== Model.parentPath(out)) return
      p.refresh()
      selectTimer.pendingName = Model.basename(out)
      selectTimer.pendingPane = p
      selectTimer.restart()
    }, function (m) {
      root.statusText = m && m.code === "ECANCELED" ? "Compressing " + name + " cancelled"
        : "Could not compress: " + String((m && m.message) || "")
    })
  }

  property string transcodeFormat: "jpg"
  property string transcodeResolution: "medium"
  property var transcodeLast: ({})
  readonly property var transcodeChoices: ({
    picture: {
      formats: [{ label: "JPG, smaller", value: "jpg" }, { label: "PNG, lossless", value: "png" },
        { label: "WebP, small, keeps transparency", value: "webp" }, { label: "AVIF, smallest, keeps transparency", value: "avif" },
        { label: "JPEG XL, small, best for keeping", value: "jxl" }],
      sizes: [{ label: "High, up to 3160 px wide", value: "high" }, { label: "Medium, up to 2160 px wide", value: "medium" },
        { label: "Low, up to 1080 px wide", value: "low" }, { label: "Original size", value: "original" }],
      format: "jpg", size: "medium"
    },
    video: {
      formats: [{ label: "MP4, plays anywhere", value: "mp4" }, { label: "GIF, for chat and docs", value: "gif" }],
      sizes: [{ label: "4K", value: "4k" }, { label: "1080p", value: "1080p" }, { label: "720p", value: "720p" },
        { label: "Original size", value: "original" }],
      format: "mp4", size: "1080p"
    }
  })

  function allJpeg(targets) {
    for (var i = 0; i < targets.length; i++) {
      var ext = String(targets[i].ext || "").toLowerCase()
      if (ext !== "jpg" && ext !== "jpeg") return false
    }
    return targets.length > 0
  }

  function transcodeSizeOptions() {
    if (dialogMode !== "transcode" || !dialogPayload) return []
    var sizes = transcodeChoices[dialogPayload.kind].sizes
    if (dialogPayload.kind !== "picture" || transcodeFormat !== "jxl" || !allJpeg(dialogPayload.targets)) return sizes
    return sizes.concat([{ label: "Lossless repack of the JPG, can be turned back exactly", value: "lossless" }])
  }

  function setTranscodeFormat(value) {
    transcodeFormat = value
    if (transcodeResolution === "lossless" && (value !== "jxl" || !dialogPayload || !allJpeg(dialogPayload.targets)))
      transcodeResolution = "original"
  }

  function transcodeTargets(entry) {
    var kind = Model.transcodeKind(entry)
    var p = activePane()
    if (!kind || !p || p.virtualView || paneInTrash(p)) return []
    var source = selectionTargets(entry)
    var out = []
    for (var i = 0; i < source.length; i++) if (Model.transcodeKind(source[i]) === kind) out.push(source[i])
    return out
  }

  function askTranscode(entry) {
    if (!pickAllows("transcode")) return
    var targets = transcodeTargets(entry)
    if (targets.length === 0) return
    var kind = Model.transcodeKind(entry)
    var last = transcodeLast[kind] || transcodeChoices[kind]
    transcodeFormat = last.format
    transcodeResolution = last.size === "lossless" && (last.format !== "jxl" || !allJpeg(targets)) ? "original" : last.size
    showDialog("transcode", "Transcode " + (targets.length === 1 ? targets[0].name : Model.formatCount(targets.length, "item", "items")),
      "", { kind: kind, targets: targets })
  }

  function transcodeNow(targets) {
    var p = activePane()
    statusText = "Transcoding " + (targets.length === 1 ? targets[0].name : Model.formatCount(targets.length, "item", "items"))
    service.transcodePaths(targetPaths(targets), transcodeFormat, transcodeResolution, function (m) {
      var outputs = m.outputs || []
      var failed = (m.failures || []).length
      root.statusText = "Transcoded " + Model.formatCount(outputs.length, "file", "files")
        + (failed > 0 ? ", " + failed + " could not be" : "")
      if (outputs.length === 0 || p.path !== Model.parentPath(String(outputs[0]))) return
      p.refresh()
      selectTimer.pendingName = Model.basename(String(outputs[0]))
      selectTimer.pendingPane = p
      selectTimer.restart()
    }, function (m) {
      root.statusText = m && m.code === "ECANCELED" ? "Transcoding cancelled"
        : "Could not transcode: " + String((m && m.message) || "")
    })
  }

  function afterLaunch() {
    if (popupMode) requestClose()
  }

  function editText(entry) {
    if (!entry || !service || !pickAllows("edittext")) return
    if (!Model.textEditable(entry)) {
      statusText = entry.isDir ? "Folders cannot be edited as text" : "Omafile only edits text files up to 1 MB"
      return
    }
    closeMenu()
    if (previewOpen) closePreview()
    textEditor.openFile(entry.path, entry.name)
  }

  function findDuplicates(entry) {
    if (!service || !pickAllows("duplicates")) return
    var p = activePane()
    closeMenu()
    if (previewOpen) closePreview()
    if (entry && !entry.isDir) {
      var folder = Model.dirname(entry.path)
      var look = home && Model.isWithin(entry.path, home) ? home : folder
      duplicates.start(entry.path, look, p.showHidden)
      return
    }
    duplicates.start("", entry && entry.isDir ? entry.path : (p.realPath || p.path), p.showHidden)
  }

  function revealFile(path) {
    var p = activePane()
    var folder = Model.dirname(path)
    if (p.path !== folder) p.navigate(folder)
    selectTimer.pendingName = Model.basename(path)
    selectTimer.pendingPane = p
    selectTimer.restart()
  }

  property string editorPick: "omarchy"
  property bool editorPickAlso: false
  property string editorPickError: ""
  property bool editorOwnTyping: false
  readonly property bool editorPickCanAlso: {
    if (editorPick.indexOf("app:") !== 0 || !service) return false
    var known = Model.knownEditor(editorPick.substring(4))
    return known !== null && known.omarchy === true && known.id !== service.omarchyEditor
  }
  readonly property string editorSettingValue: {
    if (!service) return ""
    if (service.editorChoice === "omarchy") return "omarchy"
    if (service.editorChoice === "omafile") return "omafile"
    var command = service.editorCommand
    if (!editorOwnTyping && command && Model.knownEditor(command) && service.programsFound[command] === true) return "app:" + command
    return command || editorOwnTyping ? "own" : ""
  }

  function requestEditor(entries) {
    if (!service || entries.length === 0) return
    service.editorPlan(function (plan) {
      if (plan.ask) {
        root.askEditor(entries, String(plan.error || ""))
        return
      }
      root.openInEditor(plan, entries)
    })
  }

  function openInEditor(plan, entries) {
    var paths = targetPaths(entries)
    if (plan.mode === "omafile") {
      if (entries.length === 1 && Model.textEditable(entries[0])) {
        editText(entries[0])
        return
      }
      service.launchEditor({ mode: "omarchy" }, paths)
      statusText = "Opened in Omarchy's default editor. Omafile's editor edits one text file at a time"
      afterLaunch()
      return
    }
    service.launchEditor(plan, paths)
    afterLaunch()
  }

  function askEditor(entries, badCommand) {
    if (service) service.refreshDefaults()
    editorPick = "omarchy"
    editorPickAlso = false
    editorPickError = badCommand ? "\u201c" + badCommand + "\u201d is not a command Omafile can find. Pick an editor instead." : ""
    showDialog("editorpick", "Open in editor", "", { entries: entries })
  }

  function editorPickOptions() {
    var out = [{ value: "omarchy", label: "Omarchy's default, " + Model.editorName(service ? service.omarchyEditor : "nvim"),
      description: "Follows omarchy default editor" },
      { value: "omafile", label: "Omafile's editor",
        description: "Edits a text file right here. Folders and other files open in Omarchy's default" }]
    var apps = service ? service.editorApps : []
    for (var i = 0; i < apps.length; i++)
      out.push({ value: "app:" + apps[i].id, label: apps[i].name, description: apps[i].terminal ? "Opens in your terminal" : "" })
    out.push({ value: "own", label: "A command you type", description: "Anything on your PATH, such as code --new-window" })
    return out
  }

  function chooseEditorPick(value) {
    editorPick = value
    editorPickAlso = false
    if (value === "own") Qt.callLater(function () { editorCustomField.forceActiveFocus() })
    else keyCatcher.forceActiveFocus()
  }

  function moveEditorPick(delta) {
    var options = editorPickOptions()
    var index = 0
    for (var i = 0; i < options.length; i++) if (options[i].value === editorPick) index = i
    chooseEditorPick(options[Math.max(0, Math.min(options.length - 1, index + delta))].value)
  }

  function finishEditorPick(job, plan) {
    if (dialogMode === "editorpick" && dialogPayload === job) closeDialog()
    openInEditor(plan, job.entries)
  }

  function submitEditorPick() {
    var job = dialogPayload
    if (!service || !job || !job.entries) return
    if (editorPick === "omarchy" || editorPick === "omafile") {
      applySettingNow("editorChoice", editorPick)
      finishEditorPick(job, { mode: editorPick })
      return
    }
    if (editorPick.indexOf("app:") === 0) {
      var id = editorPick.substring(4)
      if (editorPickAlso && editorPickCanAlso) service.setOmarchyEditor(id)
      applySettingNow("editor", id)
      applySettingNow("editorChoice", "own")
      finishEditorPick(job, { mode: "own", command: id })
      return
    }
    var typed = String(editorCustomField.text || "").trim()
    if (!typed) {
      editorPickError = "Type a command, or pick an editor."
      return
    }
    service.checkProgram(typed, function (found) {
      if (root.dialogMode !== "editorpick" || root.dialogPayload !== job) return
      if (!found) {
        root.editorPickError = "\u201c" + typed + "\u201d is not a command Omafile can find."
        return
      }
      root.applySettingNow("editor", typed)
      root.applySettingNow("editorChoice", "own")
      root.finishEditorPick(job, { mode: "own", command: typed })
    })
  }

  function editorSettingOptions() {
    var out = [{ label: "Ask the first time", value: "" },
      { label: "Omarchy's default, " + Model.editorName(service ? service.omarchyEditor : "nvim"), value: "omarchy" },
      { label: "Omafile's editor", value: "omafile" }]
    var apps = service ? service.editorApps : []
    for (var i = 0; i < apps.length; i++) out.push({ label: apps[i].name, value: "app:" + apps[i].id })
    out.push({ label: "A command you type", value: "own" })
    return out
  }

  function chooseEditorSetting(value) {
    editorOwnTyping = value === "own"
    if (value === "") {
      applySettingNow("editorChoice", "")
      applySettingNow("editor", "")
    } else if (value === "omarchy" || value === "omafile") applySettingNow("editorChoice", value)
    else if (value.indexOf("app:") === 0) {
      applySettingNow("editor", value.substring(4))
      applySettingNow("editorChoice", "own")
    } else applySettingNow("editorChoice", "own")
  }

  function saveEditorCommand(text) {
    applySettingNow("editor", String(text || "").trim())
    applySettingNow("editorChoice", "own")
  }

  function agentPlaceholder() {
    if (!service) return ""
    var fallback = Model.agentChoice("", service.omarchyAgent, service.omarchyAgentFound, service.claudeAvailable)
    if (fallback.source === "omarchy") return "Omarchy's default, " + fallback.name
    if (fallback.source === "claude") return "Claude Code"
    return "None installed. Type a command"
  }
  function isBookmarked(path) {
    if (!service) return false
    var list = service.pinned
    for (var i = 0; i < list.length; i++) if (String(list[i]) === String(path)) return true
    return false
  }
  function revealSymlink(entry) {
    if (!entry || !entry.linkTarget) return
    var p = activePane()
    var target = String(entry.linkTarget)
    if (target.charAt(0) !== "/") target = Model.normalizePath(Model.joinPath(Model.dirname(entry.path), target))
    if (entry.isDir) {
      p.navigate(target, true)
      return
    }
    p.navigate(Model.dirname(target), true)
    selectTimer.pendingName = Model.basename(target)
    selectTimer.pendingPane = p
    selectTimer.restart()
  }

  function contextActions(entry) {
    var p = activePane()
    var hasEntry = entry !== null && entry !== undefined
    var items = []
    var sep = 0
    function separator() { items.push({ key: "sep" + (++sep), label: "", glyph: "" }) }
    var agent = service && service.agentAvailable
    var agentLabel = agent ? "Open " + service.agentName + " here" : ""
    if (hasEntry) {
      items.push({ key: "open", label: "Open", glyph: Icons.actionGlyph("open"), hint: "Enter" })
      items.push({ key: "openwith", label: "Open with", glyph: Icons.actionGlyph("open") })
      items.push({ key: "editor", label: "Open in editor", glyph: Icons.actionGlyph("editor") })
      var inTrash = Model.isTrashPath(entry.path, trashRoot())
      if (!inTrash && Model.textEditable(entry))
        items.push({ key: "edittext", label: "Edit", glyph: Icons.actionGlyph("rename"), hint: "Ctrl+E" })
      if (linkoder.canLink(entry))
        items.push({ key: "linkoder", kind: "linkoder", label: "", glyph: "" })
      if (!picking && sevenEnabled && sevenExtensions.length) {
        const targets = compressTargets(entry)
        if (targets.length) {
          const single = targets.length === 1 && !entry.isDir && !entry.isBroken && !entry.isLink
          const readable = single && sevenReadablePath === entry.path
          items.push({ key: "sevenzip", label: "", kind: "sevenzip", readable: readable })
        }
      }
      if (entry.isDir)
        items.push({ key: "opentab", label: "Open in new tab", glyph: Icons.actionGlyph("add"), hint: "Ctrl+Enter" })
      else
        items.push({ key: "preview", label: "Preview", glyph: Icons.actionGlyph("search"), hint: "Space" })
      separator()
      items.push({ key: "cut", label: "Cut", glyph: Icons.actionGlyph("cut"), hint: "Ctrl+X" })
      items.push({ key: "copy", label: "Copy", glyph: Icons.actionGlyph("copy"), hint: "Ctrl+C" })
      items.push({ key: "paste", label: "Paste", glyph: Icons.actionGlyph("paste"), hint: "Ctrl+V", disabled: !service })
      items.push({ key: "copypath", label: "Copy path", glyph: Icons.actionGlyph("copy") })
      if (entry.isLink && !entry.isBroken && entry.linkTarget)
        items.push({ key: "reveallink", label: "Go to link target", glyph: Icons.actionGlyph("open") })
      separator()
      var trashed = Model.allInTrash([entry.path], trashRoot())
      if (trashed && Model.trashItemNames([entry.path], trashRoot()).length > 0)
        items.push({ key: "restore", label: "Restore", glyph: Icons.actionGlyph("restore") })
      items.push({ key: "rename", label: "Rename", glyph: Icons.actionGlyph("rename"), hint: "F2" })
      if (archiveTargets(entry).length > 0)
        items.push({ key: "extract", label: "Extract here", glyph: Icons.actionGlyph("extract") })
      if (compressTargets(entry).length > 0)
        items.push({ key: "compress", label: "Compress\u2026", glyph: Icons.actionGlyph("extract") })
      if (transcodeTargets(entry).length > 0)
        items.push({ key: "transcode", label: "Transcode\u2026", glyph: Icons.actionGlyph("transcode") })
      if (!inTrash && !p.virtualView && (entry.isDir || (!entry.isBroken && (Number(entry.size) || 0) > 0)))
        items.push({ key: "duplicates", label: entry.isDir ? "Find duplicates in this folder" : "Find duplicates\u2026",
          glyph: Icons.actionGlyph("copy") })
      if (entry.isDir) {
        items.push({
          key: "bookmark",
          label: root.isBookmarked(entry.path) ? "Remove bookmark" : "Add to bookmarks",
          glyph: Icons.placeGlyph("pinned")
        })
        separator()
        items.push({ key: "terminal", label: "Open in terminal", glyph: Icons.actionGlyph("terminal") })
        if (agent)
          items.push({ key: "agent", label: agentLabel, glyph: Icons.actionGlyph("terminal") })
      }
      separator()
      if (trashed)
        items.push({ key: "delete", label: "Delete permanently", glyph: Icons.actionGlyph("delete"), hint: "Delete" })
      else if (shiftHeld || allGvfs([entry.path]))
        items.push({ key: "delete", label: "Delete permanently", glyph: Icons.actionGlyph("delete"), hint: shiftHeld ? "Shift+Delete" : "Delete" })
      else
        items.push({ key: "trash", label: "Move to trash", glyph: Icons.actionGlyph("trash"), hint: "Delete" })
      items.push({ key: "properties", label: "Properties", glyph: Icons.actionGlyph("properties"), hint: "Ctrl+I" })
    } else {
      items.push({ key: "newfolder", label: "New folder", glyph: Icons.actionGlyph("newfolder"), hint: "Ctrl+Shift+N" })
      items.push({ key: "newfile", label: "New file", glyph: Icons.actionGlyph("newfile"), hint: "Ctrl+N" })
      items.push({ key: "newlink", label: "New link", glyph: Icons.actionGlyph("link") })
      items.push({ key: "paste", label: "Paste", glyph: Icons.actionGlyph("paste"), hint: "Ctrl+V", disabled: !service })
      separator()
      items.push({ key: "terminal", label: "Open in terminal", glyph: Icons.actionGlyph("terminal"), hint: "Ctrl+." })
      if (agent)
        items.push({ key: "agent", label: agentLabel, glyph: Icons.actionGlyph("terminal") })
      separator()
      items.push({
        key: "bookmark",
        label: root.isBookmarked(p.path) ? "Remove this bookmark" : "Bookmark this folder",
        glyph: Icons.placeGlyph("pinned")
      })
      items.push({ key: "copypath", label: "Copy path", glyph: Icons.actionGlyph("copy") })
      if (!p.virtualView && !paneInTrash(p))
        items.push({ key: "duplicates", label: "Find duplicates here", glyph: Icons.actionGlyph("copy") })
      items.push({ key: "refresh", label: "Refresh", glyph: Icons.actionGlyph("refresh"), hint: "F5" })
      if (paneInTrash(p)) {
        separator()
        items.push({ key: "emptytrash", label: "Empty trash", glyph: Icons.actionGlyph("delete"),
          disabled: !service || service.trashCount <= 0 })
      }
    }
    return withoutPickBlocked(items)
  }
  function placeOrderActions(row) {
    var items = []
    if (!row || !row.section) return items
    if (row.orderId) {
      items.push({ key: "place:moveup", label: "Move up", glyph: Icons.actionGlyph("chevronUp"),
        disabled: Number(row.orderIndex) <= 0 })
      items.push({ key: "place:movedown", label: "Move down", glyph: Icons.actionGlyph("chevronDown"),
        disabled: Number(row.orderIndex) >= Number(row.orderCount) - 1 })
    }
    items.push({ key: "place:resetorder", label: "Reset order", glyph: Icons.actionGlyph("restore"),
      disabled: !service || typeof service.hasPlaceOrder !== "function" || !service.hasPlaceOrder(row.section) })
    return items
  }
  function sectionMenuActions(row) {
    var items = []
    items.push({ key: "place:sectionup", label: "Move section up", glyph: Icons.actionGlyph("chevronUp"),
      disabled: !(Number(row.sectionIndex) > 0) })
    items.push({ key: "place:sectiondown", label: "Move section down", glyph: Icons.actionGlyph("chevronDown"),
      disabled: !(Number(row.sectionIndex) < Number(row.sectionCount) - 1) })
    items.push({ key: "sep-place-section", label: "", glyph: "" })
    items = items.concat(placeOrderActions(row))
    items.push({ key: "place:resetsections", label: "Reset section order", glyph: Icons.actionGlyph("restore"),
      disabled: !service || typeof service.hasPlaceOrder !== "function" || !service.hasPlaceOrder("sections") })
    return items
  }
  function withPlaceOrderActions(items, row) {
    var order = placeOrderActions(row)
    if (order.length === 0) return items
    if (items.length > 0) items.push({ key: "sep-place-order", label: "", glyph: "" })
    return items.concat(order)
  }
  function placeMenuActions(row) {
    var items = []
    if (!row || row.unhide === true) return items
    if (row.header === true) return sectionMenuActions(row)
    var real = row.path && row.path !== "recent:"
    if (row.unmounted === true) {
      if (row.locked === true)
        items.push({ key: "place:unlock", label: "Unlock…", glyph: Icons.actionGlyph("lock") })
      else
        items.push({ key: "place:mount", label: "Mount", glyph: Icons.placeGlyph(row.key) })
      items.push({ key: "sep-place1", label: "", glyph: "" })
      items.push({ key: "place:hidedrive", label: "Hide", glyph: Icons.actionGlyph("hidden") })
      return withPlaceOrderActions(items, row)
    }
    if (row.server === true || row.connect === true) {
      items.push({ key: "place:connect", label: "Connect", glyph: Icons.placeGlyph("network") })
      if (row.remembered === true && row.uri)
        items.push({ key: "place:editserver", label: "Edit\u2026", glyph: Icons.actionGlyph("rename") })
      if (row.remembered === true && row.uri)
        items.push({ key: "place:forget", label: "Forget this server", glyph: Icons.actionGlyph("close") })
      return withPlaceOrderActions(items, row)
    }
    items.push({ key: "place:open", label: "Open", glyph: Icons.actionGlyph("open") })
    items.push({ key: "place:tab", label: "Open in new tab", glyph: Icons.actionGlyph("add") })
    if (split) items.push({ key: "place:other", label: "Open in the other pane", glyph: Icons.actionGlyph("split") })
    var extra = []
    if (row.bookmark === true) {
      extra.push({ key: "place:renamebookmark", label: "Rename bookmark", glyph: Icons.actionGlyph("rename") })
      extra.push({ key: "place:unbookmark", label: "Remove bookmark", glyph: Icons.actionGlyph("close") })
    }
    if (row.mounted === true)
      extra.push({ key: "place:disconnect", label: "Disconnect", glyph: Icons.actionGlyph("eject") })
    if (row.key === "drive" || row.key === "usb") {
      extra.push({ key: "place:unmount", label: "Unmount", glyph: Icons.actionGlyph("eject"),
        disabled: row.unmountable !== true })
      if (row.removable === true)
        extra.push({ key: "place:eject", label: "Eject", glyph: Icons.actionGlyph("eject") })
    }
    if (row.hideKey)
      extra.push({ key: "place:hidedrive", label: "Hide", glyph: Icons.actionGlyph("hidden") })
    if (row.connected === true && row.remembered === true && row.uri)
      extra.push({ key: "place:forget", label: "Forget this server", glyph: Icons.actionGlyph("close") })
    if (row.trash === true)
      extra.push({ key: "place:emptytrash", label: "Empty trash", glyph: Icons.actionGlyph("delete"),
        disabled: !service || service.trashCount <= 0 })
    if (row.path === "recent:")
      extra.push({ key: "place:clearrecent", label: "Clear All Recent", glyph: Icons.actionGlyph("close") })
    if (extra.length > 0) {
      items.push({ key: "sep-place1", label: "", glyph: "" })
      items = items.concat(extra)
    }
    if (real) {
      items.push({ key: "sep-place2", label: "", glyph: "" })
      items.push({ key: "place:copypath", label: "Copy path", glyph: Icons.actionGlyph("copy") })
      items.push({ key: "place:properties", label: "Properties", glyph: Icons.actionGlyph("properties") })
    }
    return withoutPickBlocked(withPlaceOrderActions(items, row))
  }
  function openPlaceMenu(row, x, y) {
    var pt = sidebar.mapToItem(keyCatcher, x, y)
    menuKind = "sidebar"
    menuEntry = row
    menuActions = placeMenuActions(row)
    menuCursor = -1
    menuX = pt.x
    menuY = pt.y
    menuOpen = true
  }
  function runPlaceAction(action, row) {
    if (!row || !pickAllows("place:" + action)) return
    var path = String(row.path || "")
    if (action === "open") activePane().navigate(path)
    else if (action === "tab") newTab(activeSide, path)
    else if (action === "other" && split) {
      activeSide = otherSide()
      activePane().navigate(path)
    }
    else if (action === "unbookmark") service.togglePinned(path)
    else if (action === "renamebookmark") showDialog("bookmarkname", "Rename bookmark", String(row.label || ""), row)
    else if (action === "forget") {
      var key = Model.serverKeyOf(String(row.uri || ""))
      var saved = service.servers.slice()
      for (var i = 0; i < saved.length; i++)
        if (Model.serverKeyOf(String(saved[i])) === key) service.forgetServer(String(saved[i]))
      statusText = "Forgot " + String(row.label || row.uri || "")
    }
    else if (action === "disconnect") service.disconnectServer(path, null, null)
    else if (action === "mount") mountDriveAndOpen(String(row.device || ""))
    else if (action === "unlock") askUnlock(row)
    else if (action === "unmount") unmountDriveRow(row, false)
    else if (action === "eject") unmountDriveRow(row, true)
    else if (action === "hidedrive") service.toggleHiddenDrive(String(row.hideKey || ""))
    else if (action === "emptytrash") askEmptyTrash()
    else if (action === "clearrecent" && path === "recent:") askClearRecent()
    else if (action === "copypath") {
      service.copyToClipboardText(path)
      statusText = "Path copied"
    }
    else if (action === "properties") showPlaceProperties(row)
    else if (action === "connect") openServer(String(row.uri || ""))
    else if (action === "editserver") showDialog("connect", "Connect to a server", String(row.uri || ""), null)
    else if (action === "moveup") sidebar.moveRow(row, -1)
    else if (action === "movedown") sidebar.moveRow(row, 1)
    else if (action === "resetorder") service.resetPlaceOrder(String(row.section || ""))
    else if (action === "sectionup") sidebar.moveSection(String(row.section || ""), -1)
    else if (action === "sectiondown") sidebar.moveSection(String(row.section || ""), 1)
    else if (action === "resetsections") service.resetPlaceOrder("sections")
  }
  function driveNotice(title, m) {
    var detail = String((m && m.message) || "")
    statusText = detail ? title + ": " + detail : title
  }
  function mountDriveAndOpen(device) {
    if (!service || !device) return
    service.mountDrive(device, function (m) {
      if (m.path) root.activePane().navigate(String(m.path))
    }, function (m) {
      root.driveNotice(m && m.code === "ETIMEDOUT" ? device : "Could not mount " + device, m)
    })
  }
  function askUnlock(row) {
    if (!service || !row || !row.device) return
    unlockStatus = ""
    unlockFailed = false
    unlockBusy = false
    showDialog("unlock", "Unlock " + String(row.label || row.device), "", row)
  }
  function submitUnlock() {
    var row = dialogPayload
    if (!service || !row || unlockBusy) return
    var passphrase = String(unlockField.text || "")
    if (!passphrase) {
      unlockStatus = "Enter the passphrase"
      unlockFailed = true
      return
    }
    var label = String(row.label || row.device)
    unlockBusy = true
    unlockStatus = "Unlocking"
    unlockFailed = false
    service.unlockDrive(String(row.device), passphrase, function (m) {
      root.unlockBusy = false
      if (root.dialogMode === "unlock" && root.dialogPayload === row) root.closeDialog()
      var target = String(m.path || "")
      if (target) root.activePane().navigate(target)
      else root.driveNotice("Unlocked " + label + ", but could not mount it", m)
    }, function (m) {
      root.unlockBusy = false
      var wrong = m.code === "EPASSPHRASE"
      var message = wrong ? "Wrong passphrase. Try again." : String(m.message || "Could not unlock")
      if (root.dialogMode !== "unlock" || root.dialogPayload !== row) {
        root.statusText = "Could not unlock " + label + ": " + message
        return
      }
      if (wrong) root.forgetPassphrase()
      root.unlockStatus = message
      root.unlockFailed = true
      unlockField.forceActiveFocus()
    })
  }
  function unmountDriveRow(row, powerOff) {
    if (!service || row.unmountable !== true) return
    var mount = String(row.path)
    var p = activePane()
    if (p && (p.path === mount || p.path.indexOf(mount + "/") === 0)) p.navigate(home)
    var failed = function (m) {
      if (m && m.code === "ELOCK") root.driveNotice("Unmounted " + mount + ", but could not lock it", m)
      else if (m && m.code === "ETIMEDOUT") root.driveNotice(mount, m)
      else root.driveNotice((powerOff === true ? "Could not eject " : "Could not unmount ") + mount, m)
    }
    if (powerOff === true) service.ejectDrive(row.device, null, failed)
    else service.unmountDrive(row.device, null, failed)
  }
  function bookmarkFolders(paths) {
    service.statPaths(paths, function (items) {
      var dirs = []
      for (var i = 0; i < items.length; i++)
        if (items[i] && !items[i].error && (items[i].kind === "d" || items[i].kind === "L")) dirs.push(String(items[i].path))
      if (dirs.length === 0) {
        root.statusText = "Only folders can be bookmarked"
        return
      }
      var added = service.addBookmarks(dirs)
      root.statusText = added > 0 ? Model.formatCount(added, "folder bookmarked", "folders bookmarked") : "Already bookmarked"
    })
  }
  function showPlaceProperties(row) {
    var path = String(row.path || "")
    service.statPaths([path], function (items) {
      var info = items && items.length > 0 ? items[0] : null
      if (!info || info.error) {
        root.statusText = "Could not read " + row.label
        return
      }
      var entry = Model.decodeEntry([path === "/" ? "/" : Model.basename(path), info.kind, info.size,
        info.mtime, info.mode, info.linkTarget, path], Model.dirname(path))
      entry.placeLabel = String(row.label || "")
      entry.skipUsage = path === "/"
      root.showProperties(entry)
    })
  }
  function runAction(key) {
    if (key === "sevenzip") { sevenLaunch(sevenCursor); return }
    if (key.indexOf("drop:") === 0) {
      var drop = pendingDrop
      var action = key.substring(5)
      closeMenu()
      if (drop && (action === "copy" || action === "move")) transferDrop(action, drop.paths, drop.dest)
      return
    }
    if (key.indexOf("zoom:") === 0) {
      runZoom(key.substring(5))
      return
    }
    if (key.indexOf("place:") === 0) {
      var row = menuEntry
      menuOpen = false
      menuKind = ""
      runPlaceAction(key.substring(6), row)
      focusZone = "pane"
      keyCatcher.forceActiveFocus()
      return
    }
    var p = activePane()
    var entry = menuEntry
    menuOpen = false
    menuKind = ""
    if (!pickAllows(key)) return
    if (key.indexOf("sort:") === 0) applySortPreset(key.substring(5))
    else if (key.indexOf("view:") === 0) setView(key.substring(5))
    else if (key === "preview") showPreview(entry)
    else if (key === "open") {
      var several = selectionTargets(entry)
      if (several.length > 1 && !picking) openSeveral(several)
      else p.openEntry(entry)
    }
    else if (key === "openwith") showDialog("openwith", "Open " + openWithLabel(entry) + " with", "", entry)
    else if (key === "editor") requestEditor(entry ? selectionTargets(entry) : [{ path: p.path, name: Model.basename(p.path), isDir: true }])
    else if (key === "opentab") newTab(activeSide, entry.path)
    else if (key === "copy") doCopy()
    else if (key === "cut") doCut()
    else if (key === "paste") doPaste()
    else if (key === "rename") doRename()
    else if (key === "trash") doTrash()
    else if (key === "delete") askDelete(null)
    else if (key === "restore") doRestore()
    else if (key === "emptytrash") askEmptyTrash()
    else if (key === "copypath") service.copyToClipboardText(entry ? entry.path : p.path)
    else if (key === "reveallink") revealSymlink(entry)
    else if (key === "extract") extractArchives(archiveTargets(entry))
    else if (key === "compress") askCompress(entry)
    else if (key === "transcode") askTranscode(entry)
    else if (key === "edittext") editText(entry)
    else if (key === "duplicates") findDuplicates(entry)
    else if (key === "properties") showProperties(entry)
    else if (key === "newfolder") showDialog("newfolder", "New folder", "untitled folder", null)
    else if (key === "newfile") showDialog("newfile", "New file", "untitled", null)
    else if (key === "newlink") showDialog("newlink", "New link", "", null)
    else if (key === "bookmark") service.togglePinned(entry && entry.isDir ? entry.path : p.path)
    else if (key === "terminal") service.openTerminal(entry && entry.isDir ? entry.path : p.path, function (m) { statusText = m })
    else if (key === "agent") service.openAgent(entry && entry.isDir ? entry.path : p.path, function (m) { statusText = m })
    else if (key === "refresh") p.refresh()
    else if (key === "togglehidden") { p.showHidden = !p.showHidden; rememberSession() }
    else if (key === "settings") showDialog("settings", "Settings", "", null)
    else if (key === "captions") {
      settingsSection = "view"
      showDialog("settings", "Settings", "", null)
    }
    else if (key === "shortcuts") showDialog("shortcuts", "Keyboard shortcuts", "", null)
  }
  function runZoom(action) {
    if (action === "in") nudgeViewScale(0.1)
    else if (action === "out") nudgeViewScale(-0.1)
    else setViewScale(1)
  }
  property bool previewOpen: false
  property var previewEntry: null
  property string previewText: ""
  property bool previewBinary: false
  property bool previewTruncated: false
  property bool previewLoading: false
  property int previewToken: 0
  property real previewVolume: 1
  property bool previewMuted: false
  function previewThumbable() {
    var e = previewEntry
    if (!e || !service || !service.thumbExts || !boolSetting("thumbnails", true)) return false
    return (Number(e.size) || 0) > 0 && service.thumbExts[e.ext] === true
  }

  readonly property string previewKind: {
    var kind = Model.previewKind(previewEntry)
    if (kind === "audio" && service && typeof service.isRemotePath === "function" && service.isRemotePath(previewEntry.path))
      return "remoteaudio"
    return kind
  }

  function showPreview(entry) {
    if (!entry) return
    var token = ++previewToken
    previewEntry = entry
    previewText = ""
    previewBinary = false
    previewTruncated = false
    previewLoading = false
    previewOpen = true
    if (Model.previewKind(entry) !== "text" || !service) return
    previewLoading = true
    service.peekFile(entry.path, 262144, function (m) {
      if (token !== root.previewToken) return
      root.previewLoading = false
      root.previewText = String(m.text || "")
      root.previewBinary = m.binary === true
      root.previewTruncated = m.truncated === true
    }, function (m) {
      if (token !== root.previewToken) return
      root.previewLoading = false
      root.previewBinary = true
    })
  }

  function togglePreview() {
    if (previewOpen) closePreview()
    else showPreview(activePane().cursorEntry())
  }

  function closePreview() {
    previewToken++
    previewOpen = false
    previewEntry = null
    previewText = ""
    resetPreviewZoom()
    keyCatcher.forceActiveFocus()
  }

  property real previewZoom: 1
  property real previewPanX: 0
  property real previewPanY: 0
  readonly property real previewZoomMax: 8
  onPreviewEntryChanged: {
    previewPanX = 0
    previewPanY = 0
  }

  function resetPreviewZoom() {
    previewZoom = 1
    previewPanX = 0
    previewPanY = 0
  }

  readonly property int previewSide: Model.previewSide(textSetting("previewSize", "auto"),
    Math.max(previewBody.width, previewBody.height) * Screen.devicePixelRatio)
  readonly property bool previewImageReady: previewImage.status === Image.Ready
    || (previewBase.active && previewBase.status === Image.Ready)
  readonly property bool previewImageFailed: previewImage.failed && (!previewBase.active || previewBase.failed)

  function previewPaintedSize(zoom) {
    var shown = previewImage.status === Image.Ready ? previewImage : previewBase
    var w = shown.implicitWidth
    var h = shown.implicitHeight
    if (w <= 0 || h <= 0 || previewBody.width <= 0 || previewBody.height <= 0) return { w: 0, h: 0 }
    var fit = Math.min(previewBody.width / w, previewBody.height / h)
    return { w: w * fit * zoom, h: h * fit * zoom }
  }

  function panPreview(x, y) {
    var size = previewPaintedSize(previewZoom)
    var maxX = Math.max(0, (size.w - previewBody.width) / 2)
    var maxY = Math.max(0, (size.h - previewBody.height) / 2)
    previewPanX = Math.max(-maxX, Math.min(maxX, x))
    previewPanY = Math.max(-maxY, Math.min(maxY, y))
  }

  function zoomPreviewAt(factor, px, py) {
    var old = previewZoom
    var next = Math.max(1, Math.min(previewZoomMax, old * factor))
    if (next === old) return
    if (next === 1) {
      resetPreviewZoom()
      return
    }
    var keep = 1 - next / old
    var dx = px - (previewBody.width / 2 + previewPanX)
    var dy = py - (previewBody.height / 2 + previewPanY)
    previewZoom = next
    panPreview(previewPanX + dx * keep, previewPanY + dy * keep)
  }

  function stepPreview(delta) {
    var p = activePane()
    p.moveCursor(delta, false)
    var entry = p.cursorEntry()
    if (entry) showPreview(entry)
  }

  function handleAudioKey(event) {
    var player = audioPreview.item
    if (!player) return false
    var shift = (event.modifiers & Qt.ShiftModifier) !== 0
    var plain = (event.modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) === 0
    if (plain && (event.key === Qt.Key_K || event.key === Qt.Key_P)) { player.togglePlay(); return true }
    if (plain && event.key === Qt.Key_M) { previewMuted = !previewMuted; return true }
    if (plain && shift && event.key === Qt.Key_Left) { player.seekBy(-5000); return true }
    if (plain && shift && event.key === Qt.Key_Right) { player.seekBy(5000); return true }
    return false
  }

  function handlePreviewKey(event) {
    var p = activePane()
    if (event.key === Qt.Key_Escape || event.key === Qt.Key_Space) { closePreview(); return true }
    if (previewKind === "audio" && handleAudioKey(event)) return true
    if (previewKind === "image") {
      if (event.key === Qt.Key_Plus || event.key === Qt.Key_Equal) {
        zoomPreviewAt(1.25, previewBody.width / 2, previewBody.height / 2)
        return true
      }
      if (event.key === Qt.Key_Minus) {
        zoomPreviewAt(0.8, previewBody.width / 2, previewBody.height / 2)
        return true
      }
      if (event.key === Qt.Key_0) { resetPreviewZoom(); return true }
    }
    if (event.key === Qt.Key_Right) { stepPreview(1); return true }
    if (event.key === Qt.Key_Left) { stepPreview(-1); return true }
    if (event.key === Qt.Key_Down) { stepPreview(p.columnsPerRow()); return true }
    if (event.key === Qt.Key_Up) { stepPreview(-p.columnsPerRow()); return true }
    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
      var entry = previewEntry
      closePreview()
      p.openEntry(entry)
      return true
    }
    return false
  }

  function previewDetails() {
    var entry = previewEntry
    if (!entry) return ""
    var parts = [Model.kindLabel(entry)]
    if (!entry.isDir) parts.push(Model.formatSize(entry.size))
    parts.push(Model.formatFullDate(entry.mtime))
    return parts.join("   ")
  }

  property var propsInfo: null
  property int propsGeneration: 0
  property real propsBytes: 0
  property int propsFiles: 0
  property int propsDirs: 0
  property int propsDuId: 0
  property bool propsUsageDone: false
  property var propsIdentity: null
  property string propsOpenerMime: ""
  property string propsOpenerHandler: ""
  property int propsOpenerGeneration: 0
  function refreshOpener(path) {
    var generation = ++propsOpenerGeneration
    service.openerFor(path, function (m) {
      if (generation !== root.propsOpenerGeneration || root.dialogMode !== "properties" || !root.dialogPayload
          || root.dialogPayload.path !== path) return
      root.propsOpenerMime = String(m.mime || "")
      root.propsOpenerHandler = String(m.handler || "")
    })
  }
  function chooseOpener(handler) {
    if (!handler || propsOpenerMime === "") return
    service.setOpener(propsOpenerMime, handler, function () {
      root.propsOpenerHandler = handler
    }, function (m) {
      root.statusText = "Could not change the default application"
    })
  }
  readonly property bool propsApplying: dialogMode === "properties" && propsPanel.busy
  function refreshPropsInfo(path, settled) {
    var generation = ++propsGeneration
    service.statPaths([path], function (items) {
      var item = items && items.length > 0 ? items[0] : null
      if (item && (generation !== root.propsGeneration || root.dialogMode !== "properties" || !root.dialogPayload
          || root.dialogPayload.path !== path)) {
        if (item.pin) service.unpin(item.pin)
      } else if (item) {
        root.releasePropsPin()
        root.propsInfo = item
      }
      if (settled) settled()
    }, true, function () {
      if (settled) settled()
    })
  }
  function releasePropsPin() {
    if (!propsInfo || !propsInfo.pin) return
    if (service) service.unpin(propsInfo.pin)
    propsInfo.pin = ""
  }
  function stopUsageScan() {
    if (propsDuId && service) service.cancel(propsDuId)
    propsDuId = 0
  }
  function showProperties(entry) {
    if (!entry || !pickAllows("properties") || propsApplying) return
    stopUsageScan()
    releasePropsPin()
    propsInfo = null
    propsBytes = 0
    propsFiles = 0
    propsDirs = 0
    propsUsageDone = false
    propsOpenerMime = ""
    propsOpenerHandler = ""
    showDialog("properties", "Properties", "", entry)
    refreshPropsInfo(entry.path)
    if (!entry.isDir) refreshOpener(entry.path)
    if (!propsIdentity) service.identity(function (m) { root.propsIdentity = m })
    if (entry.isDir && !entry.skipUsage) {
      propsDuId = service.diskUsage(entry.path, function (m) {
        root.propsBytes = Number(m.bytes) || 0
        root.propsFiles = Number(m.files) || 0
        root.propsDirs = Number(m.dirs) || 0
      }, function () {
        root.propsUsageDone = true
        root.propsDuId = 0
      })
    }
  }
  function enterFind() {
    var p = activePane()
    if (p) p.filter = ""
    findMode = true
    pathBar.clearFilter()
    pathBar.openFilter()
  }
  function exitFind() {
    findDebounce.stop()
    findMode = false
    pathBar.closeFilter()
    var p = activePane()
    if (p) {
      p.filter = ""
      p.stopSearch()
    }
  }
  function enterSidebar() {
    if (!sidebarVisible) { sidebarVisible = true; rememberSession() }
    sidebar.keyboardActive = true
    focusZone = "sidebar"
  }

  function leaveSidebar() {
    sidebar.keyboardActive = false
    focusZone = "pane"
    keyCatcher.forceActiveFocus()
  }

  function setView(mode) {
    var p = activePane()
    if (!p || !Model.isViewMode(mode)) return
    p.view = mode
    if (service && folderViewsOn()) service.rememberFolderView(p.path, mode)
    rememberSession()
  }

  function folderViewsOn() {
    return boolSetting("rememberFolderViews", true)
  }

  function applyFolderView(side) {
    if (!service || !folderViewsOn()) return
    var p = paneFor(side)
    p.view = service.viewForFolder(p.path, String(service.settingNow("defaultView", "list")))
  }

  function viewGlyph() {
    var p = activePane()
    var mode = p ? p.view : "list"
    for (var i = 0; i < Model.viewModes.length; i++)
      if (Model.viewModes[i].key === mode) return Model.viewModes[i].glyph
    return "list"
  }

  function applySortPreset(key) {
    var preset = Model.sortPreset(key)
    var p = activePane()
    if (!preset || !p) return
    p.setSortOrder(preset.sortBy, preset.descending)
    rememberSession()
  }

  function toolbarMenuActions(kind) {
    var p = activePane()
    var items = []
    var check = Icons.actionGlyph("check")
    if (kind === "main") {
      var canCreate = service && p && !p.virtualView
      items.push({ key: "newfolder", label: "New folder", glyph: Icons.actionGlyph("newfolder"), hint: "Ctrl+Shift+N",
        disabled: !canCreate })
      items.push({ key: "newfile", label: "New file", glyph: Icons.actionGlyph("newfile"), hint: "Ctrl+N",
        disabled: !canCreate })
      items.push({ key: "newlink", label: "New link", glyph: Icons.actionGlyph("link"),
        disabled: !canCreate })
      items.push({ label: "" })
      items.push({ key: "paste", label: "Paste", glyph: Icons.actionGlyph("paste"), hint: "Ctrl+V", disabled: !service })
      items.push({ label: "" })
      items.push({ key: "settings", label: "Settings", glyph: Icons.actionGlyph("settings"), hint: "Ctrl+," })
      items.push({ key: "shortcuts", label: "Keyboard shortcuts", glyph: Icons.actionGlyph("keyboard"), hint: "F1" })
      return items
    }
    var mode = p ? p.view : "list"
    var viewHints = { list: "Ctrl+1", grid: "Ctrl+2", compact: "Ctrl+3", gallery: "Ctrl+4" }
    for (var j = 0; j < Model.viewModes.length; j++) {
      var view = Model.viewModes[j]
      items.push({ key: "view:" + view.key, label: view.label, hint: viewHints[view.key] || "",
        glyph: view.key === mode ? check : Icons.actionGlyph(view.glyph) })
    }
    items.push({ label: "" })
    items.push({ key: "zoom:reset", kind: "zoom", label: "Zoom" })
    items.push({ label: "" })
    items.push({ kind: "header", label: "Sort by", disabled: true })
    var current = p ? Model.sortPresetKey(p.sortBy, p.descending) : ""
    for (var i = 0; i < Model.sortPresets.length; i++) {
      var preset = Model.sortPresets[i]
      items.push({ key: "sort:" + preset.key, label: preset.label,
        glyph: preset.key === current ? check : "", disabled: !p || p.virtualView })
    }
    items.push({ label: "" })
    items.push({ key: "togglehidden", label: "Show hidden files", hint: "Ctrl+H",
      glyph: p && p.showHidden ? check : Icons.actionGlyph("hidden") })
    items.push({ key: "captions", label: "Grid captions\u2026", glyph: Icons.actionGlyph("properties") })
    return items
  }
  FontMetrics { id: menuLabelMetrics; font.family: Style.font.family; font.pixelSize: Style.font.bodySmall }
  FontMetrics { id: menuHintMetrics; font.family: Style.font.family; font.pixelSize: Style.font.caption }

  function menuWidth() {
    var widest = 0
    for (var i = 0; i < menuActions.length; i++) {
      var a = menuActions[i]
      if (!a || !a.label || a.kind === "zoom") continue
      var w = a.kind === "header" ? menuHintMetrics.advanceWidth(a.label)
        : menuLabelMetrics.advanceWidth(a.label) + Style.space(24) + (a.hint ? menuHintMetrics.advanceWidth(a.hint) + Style.space(24) : 0)
      widest = Math.max(widest, w)
    }
    var least = Style.space(230)
    var room = Math.max(least, keyCatcher.width - Style.space(16))
    return Math.min(room, Math.max(least, Math.ceil(widest) + Style.space(32)))
  }

  function openToolbarMenu(kind, anchor) {
    if (menuOpen && menuKind === kind) {
      closeMenu()
      return
    }
    menuEntry = null
    menuKind = kind
    menuActions = toolbarMenuActions(kind)
    menuCursor = -1
    var pt = anchor.mapToItem(keyCatcher, 0, anchor.height)
    menuX = pt.x + anchor.width - menuWidth()
    menuY = pt.y + Style.space(4)
    menuOpen = true
  }

  function paneAt(x, y) {
    if (split) {
      var pt = paneB.mapFromItem(keyCatcher, x, y)
      if (pt.x >= 0 && pt.y >= 0 && pt.x <= paneB.width && pt.y <= paneB.height) return 1
    }
    return 0
  }

  function mouseNavigate(button, x, y) {
    if (dialogMode !== "" || confirm.opened || previewOpen) return
    menuOpen = false
    activeSide = paneAt(x, y)
    var p = activePane()
    if (button === Qt.BackButton || button === Qt.ExtraButton4) p.goBack()
    else p.goForward()
  }

  function cycleTab(delta) {
    var list = tabsFor(activeSide)
    if (list.length < 2) return
    var index = activeIndexFor(activeSide) + delta
    if (index < 0) index = list.length - 1
    if (index >= list.length) index = 0
    selectTab(activeSide, index)
  }

  function openCursorInNewTab() {
    var entry = activePane().cursorEntry()
    if (entry && entry.isDir) newTab(activeSide, entry.path)
  }

  function toggleBookmarkHere() {
    if (!service) return
    var p = activePane()
    var entry = p.cursorEntry()
    var target = (entry && entry.isDir) ? entry.path : p.path
    service.togglePinned(target)
    statusText = isBookmarked(target) ? "Bookmarked" : "Bookmark removed"
  }

  function partNote(outcome, verb) {
    if (!outcome || !outcome.left) return ""
    return ". " + outcome.left + " of " + outcome.total + " could not be " + verb
      + (outcome.message ? ": " + String(outcome.message) : "")
  }

  function doUndo() {
    if (!service || !pickAllows("undo")) return
    service.undo(function (entry, outcome) {
      root.statusText = "Undone: " + String(entry.label || "") + root.partNote(outcome, "undone")
      root.refreshPanes()
    }, function (m) {
      root.statusText = String(m.message || "Nothing to undo")
    })
  }

  function doRedo() {
    if (!service || !pickAllows("redo")) return
    service.redo(function (entry, outcome) {
      root.statusText = "Redone: " + String(entry.label || "") + root.partNote(outcome, "redone")
      root.refreshPanes()
    }, function (m) {
      root.statusText = String(m.message || "Nothing to redo")
    })
  }

  function refreshPanes() {
    paneA.refresh()
    if (split) paneB.refresh()
  }

  property int openConfirmLimit: 5

  function openSelectedItems() {
    var p = activePane()
    var sel = p.selectedEntries
    if (sel.length <= 1 || picking) { p.activateCursor(); return }
    openSeveral(sel)
  }

  function openSeveral(sel) {
    if (sel.length > openConfirmLimit) {
      confirmAction = "openmany"
      confirm.message = "Open " + Model.formatCount(sel.length, "item", "items") + "?"
      confirm.confirmText = "Open"
      dialogPayload = sel
      confirm.opened = true
      return
    }
    openEntries(sel)
  }

  function openEntries(sel) {
    var dirs = []
    var archives = []
    var files = []
    for (var i = 0; i < sel.length; i++) {
      if (sel[i].isDir && !sel[i].isBroken) dirs.push(sel[i].path)
      else if (extractsOnOpen(sel[i])) archives.push(sel[i])
      else files.push(sel[i].path)
    }
    for (var d = 0; d < dirs.length; d++) newTab(activeSide, dirs[d])
    if (files.length > 0 && service) service.openExternallyFiles(files)
    extractArchives(archives)
    if (archives.length < sel.length) afterLaunch()
  }

  function openFolderMenu() {
    menuKind = ""
    menuEntry = null
    menuActions = contextActions(null)
    menuCursor = firstMenuIndex()
    menuX = (sidebarVisible ? sidebar.width : 0) + Style.space(60) + (activeSide === 1 ? sideA.width : 0)
    menuY = toolbar.height + Style.space(20)
    menuOpen = true
  }

  function searchEverywhere() {
    var p = activePane()
    if (p.path !== home) p.navigate(home)
    enterFind()
    statusText = "Searching your home folder"
  }

  function openMenuAtCursor() {
    var p = activePane()
    var entry = p.cursorEntry()
    menuKind = ""
    menuEntry = entry
    menuActions = contextActions(entry)
    menuCursor = firstMenuIndex()
    var row = Math.max(0, p.cursorIndex)
    menuX = (sidebarVisible ? sidebar.width : 0) + Style.space(60)
      + (activeSide === 1 ? sideA.width : 0)
    var trashBar = activeSide === 1 ? trashBarB : trashBarA
    menuY = toolbar.height + Style.space(40) + Math.min(row, 18) * Style.space(22)
      + (trashBar.visible ? trashBar.height : 0)
    menuOpen = true
  }

  function refreshEntryMenu() {
    if (!menuOpen || menuKind !== "" || !menuEntry) return
    var current = menuCursor >= 0 && menuCursor < menuActions.length ? menuActions[menuCursor].key : ""
    menuActions = contextActions(menuEntry)
    if (current === "trash" || current === "delete") current = shiftHeld ? "delete" : "trash"
    menuCursor = -1
    for (var i = 0; i < menuActions.length; i++) if (current !== "" && menuActions[i].key === current) menuCursor = i
  }

  function closeMenu() {
    linkoder.cursor = 0
    menuOpen = false
    menuKind = ""
    menuCursor = -1
    keyCatcher.forceActiveFocus()
  }

  property int toolChoice: -1
  onMenuCursorChanged: toolChoice = -1

  function isToolItem(item) {
    return !!item && (item.kind === "linkoder" || item.kind === "sevenzip")
  }

  function toolAllowed(item, index) {
    return item.kind === "sevenzip" ? sevenAllowed(index) : true
  }

  function firstToolChoice(item) {
    for (var spread = 0; spread < 3; spread++) {
      var low = 1 - spread, high = 1 + spread
      if (low >= 0 && toolAllowed(item, low)) return low
      if (high <= 2 && toolAllowed(item, high)) return high
    }
    return -1
  }

  function stepToolChoice(item, direction) {
    if (toolChoice < 0) { toolChoice = firstToolChoice(item); return }
    for (var step = 0; step < 3; step++) {
      toolChoice = (toolChoice + direction + 3) % 3
      if (toolAllowed(item, toolChoice)) return
    }
  }

  function toolOptionCount(item) {
    var count = 0
    for (var i = 0; i < 3; i++) if (toolAllowed(item, i)) count++
    return count
  }

  function runToolChoice(item, copyOnly) {
    if (toolChoice < 0) {
      toolChoice = firstToolChoice(item)
      if (toolOptionCount(item) > 1) return
    }
    if (toolChoice < 0 || !toolAllowed(item, toolChoice)) return
    if (item.kind === "sevenzip") { sevenCursor = toolChoice; sevenLaunch(toolChoice); return }
    linkoder.cursor = toolChoice
    linkoder.launch(linkoder.cursor, copyOnly)
  }

  function firstMenuIndex() {
    for (var i = 0; i < menuActions.length; i++)
      if ((menuActions[i].label !== "" || isToolItem(menuActions[i])) && !menuActions[i].disabled) return i
    return -1
  }

  function lastMenuIndex() {
    for (var i = menuActions.length - 1; i >= 0; i--)
      if ((menuActions[i].label !== "" || isToolItem(menuActions[i])) && !menuActions[i].disabled) return i
    return -1
  }

  function moveMenuCursor(delta) {
    if (menuActions.length === 0) return
    var index = menuCursor
    for (var step = 0; step < menuActions.length; step++) {
      index = index + delta
      if (index < 0) index = menuActions.length - 1
      if (index >= menuActions.length) index = 0
      var item = menuActions[index]
      if ((item.label !== "" || isToolItem(item)) && !item.disabled) { menuCursor = index; return }
    }
  }

  function activateMenuCursor() {
    if (menuCursor < 0 || menuCursor >= menuActions.length) return
    var item = menuActions[menuCursor]
    if (!item || item.disabled) return
    if (isToolItem(item)) { runToolChoice(item, false); return }
    if (item.label === "") return
    if (item.kind === "zoom") {
      runAction(item.key)
      return
    }
    menuCursor = -1
    runAction(item.key)
    keyCatcher.forceActiveFocus()
  }

  function moveAppCursor(delta) {
    var list = filteredApps()
    var floor = canRunTyped ? -1 : 0
    if (list.length === 0) {
      appCursor = floor
      return
    }
    appCursor = Math.max(floor, Math.min(list.length - 1, appCursor + delta))
  }

  function openWithLabel(entry) {
    var targets = selectionTargets(entry)
    if (targets.length > 1) return Model.formatCount(targets.length, "item", "items")
    return entry ? entry.name : ""
  }

  function runTypedCommand() {
    var entry = dialogPayload
    var typed = appFilter
    closeDialog()
    if (!entry || !service) return
    service.runCommandOn(typed, targetPaths(selectionTargets(entry)))
    afterLaunch()
  }

  function chooseApp() {
    var list = filteredApps()
    if (canRunTyped && (appCursor < 0 || list.length === 0)) {
      runTypedCommand()
      return
    }
    if (appCursor < 0 || appCursor >= list.length) return
    launchApp(list[appCursor])
  }

  function launchApp(app) {
    if (!app) return
    var command = service ? service.appCommand(app) : []
    var inTerminal = app.runInTerminal === true
    var entry = dialogPayload
    closeDialog()
    if (!entry || !service) return
    service.openWith(command, targetPaths(selectionTargets(entry)), inTerminal)
    if (appAlways && app.id && !entry.isDir)
      service.setDefaultApp(entry.path, String(app.id), null, function (m) {
        root.statusText = "Could not set the default app: " + String((m && m.message) || "")
      })
    afterLaunch()
  }

  function handleKey(event) {
    if (pickInputHeld) {
      holdPickKey()
      return true
    }
    if (confirm.opened) return confirm.handleKey(event)
    if (textEditor.open) {
      textEditor.focusEditor()
      return true
    }
    if (duplicates.open) return duplicates.handleKey(event)
    if (dialogMode === "conflict") {
      if (Date.now() - conflictShownMs < conflictKeyDelay) return true
      if (folderConflict) {
        if (event.key === Qt.Key_R) resolveConflict("overwrite", false)
        else if (event.key === Qt.Key_M) resolveConflict("merge", false)
        else if (event.key === Qt.Key_Escape) resolveConflict("cancel", false)
        return true
      }
      if (event.key === Qt.Key_Escape) { resolveConflict("skip", false); return true }
      if (event.key === Qt.Key_R) { resolveConflict("overwrite", conflictAll); return true }
      if (event.key === Qt.Key_K) { resolveConflict("rename", conflictAll); return true }
      if (event.key === Qt.Key_S) { resolveConflict("skip", conflictAll); return true }
      if (event.key === Qt.Key_A) { conflictAll = !conflictAll; return true }
      return true
    }
    if (dialogMode !== "") return handleDialogKey(event)
    if (previewOpen) return handlePreviewKey(event)
    if (menuOpen) return handleMenuKey(event)
    if ((event.modifiers & Qt.ControlModifier) && (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab)) { cycleTab(event.key === Qt.Key_Tab ? 1 : -1); return true }
    if (focusZone === "sidebar") return handleSidebarKey(event)
    return handlePaneKey(event)
  }

  function handleDialogKey(event) {
    if (event.key === Qt.Key_Escape) {
      closeDialog()
      return true
    }
    if (dialogMode === "openwith") {
      if (event.key === Qt.Key_Down) { moveAppCursor(1); return true }
      if (event.key === Qt.Key_Up) { moveAppCursor(-1); return true }
      if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) { chooseApp(); return true }
    }
    if (dialogMode === "editorpick") {
      if (event.key === Qt.Key_Down) { moveEditorPick(1); return true }
      if (event.key === Qt.Key_Up) { moveEditorPick(-1); return true }
      if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) { submitEditorPick(); return true }
    }
    if (dialogMode === "transcode" && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)) {
      submitDialog()
      return true
    }
    if (dialogMode === "settings" || dialogMode === "shortcuts" || dialogMode === "properties") {
      if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) { closeDialog(); return true }
    }
    return false
  }

  function handleMenuKey(event) {
    if (menuCursor >= 0 && isToolItem(menuActions[menuCursor])) {
      var tool = menuActions[menuCursor]
      if (event.key === Qt.Key_Left || event.key === Qt.Key_Right) {
        stepToolChoice(tool, event.key === Qt.Key_Right ? 1 : -1)
        return true
      }
      if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
        runToolChoice(tool, !!(event.modifiers & Qt.ShiftModifier))
        return true
      }
    }
    if (event.key === Qt.Key_Escape) { closeMenu(); return true }
    if (event.key === Qt.Key_Down) { moveMenuCursor(1); return true }
    if (event.key === Qt.Key_Up) { moveMenuCursor(-1); return true }
    if (event.key === Qt.Key_Home) { menuCursor = firstMenuIndex(); return true }
    if (event.key === Qt.Key_End) { menuCursor = lastMenuIndex(); return true }
    if (menuKind === "view") {
      var onZoom = menuCursor >= 0 && menuCursor < menuActions.length
        && menuActions[menuCursor].kind === "zoom"
      if (event.key === Qt.Key_Plus || event.key === Qt.Key_Equal || (onZoom && event.key === Qt.Key_Right)) {
        runZoom("in")
        return true
      }
      if (event.key === Qt.Key_Minus || (onZoom && event.key === Qt.Key_Left)) {
        runZoom("out")
        return true
      }
      if (event.key === Qt.Key_0) { runZoom("reset"); return true }
    }
    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
      activateMenuCursor()
      return true
    }
    return true
  }

  function handleSidebarKey(event) {
    var ctrl = (event.modifiers & Qt.ControlModifier) !== 0
    if (event.key === Qt.Key_Escape) { leaveSidebar(); return true }
    if (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab) { leaveSidebar(); return true }
    if (event.key === Qt.Key_Right) { leaveSidebar(); return true }
    if (ctrl && event.key === Qt.Key_Down) { sidebar.moveCursorRow(1); return true }
    if (ctrl && event.key === Qt.Key_Up) { sidebar.moveCursorRow(-1); return true }
    if (event.key === Qt.Key_Down) { sidebar.moveCursor(1); return true }
    if (event.key === Qt.Key_Up) { sidebar.moveCursor(-1); return true }
    if (event.key === Qt.Key_Home) { sidebar.cursorIndex = 0; return true }
    if (event.key === Qt.Key_End) { sidebar.cursorIndex = sidebar.flatRows.length - 1; return true }
    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
      sidebar.activateCursor(ctrl)
      if (!ctrl) leaveSidebar()
      return true
    }
    if (event.key === Qt.Key_Delete) { sidebar.removeCursor(); return true }
    if (ctrl && event.key === Qt.Key_B) { sidebarVisible = false; leaveSidebar(); return true }
    return true
  }

  function handlePaneKey(event) {
    var p = activePane()
    var ctrl = (event.modifiers & Qt.ControlModifier) !== 0
    var shiftKey = (event.modifiers & Qt.ShiftModifier) !== 0
    var alt = (event.modifiers & Qt.AltModifier) !== 0

    if (event.key === Qt.Key_Escape) {
      if (p.searching || findMode) { exitFind(); return true }
      if (p.filter !== "" || pathBar.filterOpen) { pathBar.closeFilter(); return true }
      if (p.selectedCount > 0) { p.clearSelection(); return true }
      if (picking) { cancelPick(); return true }
      if (popupMode) requestClose()
      return true
    }

    if (event.key === Qt.Key_Tab && !ctrl) {
      if (shiftKey) { enterSidebar(); return true }
      if (split) { activeSide = otherSide(); return true }
      enterSidebar()
      return true
    }
    if (event.key === Qt.Key_Backtab) { enterSidebar(); return true }

    if (event.key === Qt.Key_Menu || (shiftKey && event.key === Qt.Key_F10)) {
      openMenuAtCursor()
      return true
    }
    if (event.key === Qt.Key_F10) { openFolderMenu(); return true }
    if (event.key === Qt.Key_F9) { sidebarVisible = !sidebarVisible; rememberSession(); return true }

    if (ctrl && shiftKey && event.key === Qt.Key_T) { restoreClosedTab(); return true }
    if (ctrl && shiftKey && event.key === Qt.Key_F) { searchEverywhere(); return true }
    if (ctrl && shiftKey && event.key === Qt.Key_PageUp) { moveTab(-1); return true }
    if (ctrl && shiftKey && event.key === Qt.Key_PageDown) { moveTab(1); return true }
    if (ctrl && (event.key === Qt.Key_Question || (shiftKey && event.key === Qt.Key_Slash))) {
      showDialog("shortcuts", "Keyboard shortcuts", "", null)
      return true
    }
    if (alt && !ctrl && event.key >= Qt.Key_1 && event.key <= Qt.Key_9) { jumpToTab(event.key - Qt.Key_1); return true }
    if (alt && event.key === Qt.Key_Down) { openSelectedItems(); return true }

    if (ctrl && shiftKey && event.key === Qt.Key_N) { showDialog("newfolder", "New folder", "untitled folder", null); return true }
    if (ctrl && shiftKey && event.key === Qt.Key_C) { transferToOtherPane("copy"); return true }
    if (ctrl && shiftKey && event.key === Qt.Key_M) { transferToOtherPane("move"); return true }
    if (ctrl && shiftKey && event.key === Qt.Key_I) { p.invertSelection(); return true }
    if (ctrl && shiftKey && event.key === Qt.Key_Z) { doRedo(); return true }

    if (ctrl && event.key === Qt.Key_N) { if (pickAllows("newfile")) showDialog("newfile", "New file", "untitled", null); return true }
    if (ctrl && event.key === Qt.Key_O) { openSelectedItems(); return true }
    if (ctrl && event.key === Qt.Key_T) { newTab(activeSide, null); return true }
    if (ctrl && event.key === Qt.Key_Period) { if (!p.virtualView && pickAllows("terminal")) service.openTerminal(p.path, function (m) { statusText = m }); return true }
    if (ctrl && !shiftKey && !alt && event.key === Qt.Key_E) { editText(p.cursorEntry()); return true }
    if (ctrl && event.key === Qt.Key_W) { closeTab(activeSide, activeIndexFor(activeSide)); return true }
    if (ctrl && event.key === Qt.Key_Q) { requestClose(); return true }
    if (ctrl && event.key === Qt.Key_L) { pathBar.beginEdit(); return true }
    if (ctrl && event.key === Qt.Key_H) { p.showHidden = !p.showHidden; rememberSession(); return true }
    if (ctrl && (event.key === Qt.Key_Plus || event.key === Qt.Key_Equal)) { nudgeViewScale(0.1); return true }
    if (ctrl && event.key === Qt.Key_Minus) { nudgeViewScale(-0.1); return true }
    if (ctrl && event.key === Qt.Key_0) { setViewScale(1); return true }
    if (ctrl && event.key === Qt.Key_A) { p.selectAll(); return true }
    if (ctrl && event.key === Qt.Key_C) { doCopy(); return true }
    if (ctrl && event.key === Qt.Key_X) { doCut(); return true }
    if (ctrl && event.key === Qt.Key_V) { doPaste(); return true }
    if (ctrl && event.key === Qt.Key_F) { root.enterFind(); return true }
    if (ctrl && event.key === Qt.Key_R) { p.refresh(); return true }
    if (ctrl && event.key === Qt.Key_B) { sidebarVisible = !sidebarVisible; rememberSession(); return true }
    if (ctrl && event.key === Qt.Key_D) { toggleBookmarkHere(); return true }
    if (ctrl && event.key === Qt.Key_Z) { doUndo(); return true }
    if (ctrl && event.key === Qt.Key_I) { showProperties(p.cursorEntry()); return true }
    if (ctrl && event.key === Qt.Key_Space) { p.toggleCursorSelection(); return true }
    if (ctrl && event.key === Qt.Key_Comma) { showDialog("settings", "Settings", "", null); return true }
    if (ctrl && event.key === Qt.Key_1) { setView("list"); return true }
    if (ctrl && event.key === Qt.Key_2) { setView("grid"); return true }
    if (ctrl && event.key === Qt.Key_3) { setView("compact"); return true }
    if (ctrl && event.key === Qt.Key_4) { setView("gallery"); return true }
    if (ctrl && event.key === Qt.Key_PageDown) { cycleTab(1); return true }
    if (ctrl && event.key === Qt.Key_PageUp) { cycleTab(-1); return true }
    if (ctrl && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)) { openCursorInNewTab(); return true }

    if (event.key === Qt.Key_F1) { showDialog("shortcuts", "Keyboard shortcuts", "", null); return true }
    if (event.key === Qt.Key_F2) { doRename(); return true }
    if (event.key === Qt.Key_F5) { p.refresh(); return true }
    if (event.key === Qt.Key_F6) { toggleSplit(); return true }

    if (alt && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)) { showProperties(p.cursorEntry()); return true }
    if (alt && event.key === Qt.Key_Left) { p.goBack(); return true }
    if (alt && event.key === Qt.Key_Right) { p.goForward(); return true }
    if (alt && event.key === Qt.Key_Up) { p.goUp(); return true }
    if (alt && event.key === Qt.Key_Home) { p.navigate(home); return true }

    if (event.key === Qt.Key_Delete) {
      if (shiftKey) askDelete(null)
      else doTrash()
      return true
    }
    if (event.key === Qt.Key_Backspace) { if (!p.virtualView) p.goUp(); return true }

    if (event.key === Qt.Key_Slash) { pathBar.beginEditWith("/"); return true }
    if (event.key === Qt.Key_AsciiTilde) { pathBar.beginEditWith("~"); return true }

    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) { openSelectedItems(); return true }
    if (event.key === Qt.Key_Space) { togglePreview(); return true }
    if (event.key === Qt.Key_Down) { p.moveCursor(p.columnsPerRow(), shiftKey); return true }
    if (event.key === Qt.Key_Up) { p.moveCursor(-p.columnsPerRow(), shiftKey); return true }
    if (event.key === Qt.Key_Right && p.view !== "list") { p.moveCursor(1, shiftKey); return true }
    if (event.key === Qt.Key_Left && p.view !== "list") { p.moveCursor(-1, shiftKey); return true }
    if (event.key === Qt.Key_PageDown) { p.moveCursor(12, shiftKey); return true }
    if (event.key === Qt.Key_PageUp) { p.moveCursor(-12, shiftKey); return true }
    if (event.key === Qt.Key_Home) { p.jumpCursor(0, shiftKey); return true }
    if (event.key === Qt.Key_End) { p.jumpCursor(p.rows.length - 1, shiftKey); return true }

    if (!ctrl && !alt && event.text && event.text.length === 1 && event.text >= " ") {
      root.enterFind()
      pathBar.seedFilter(event.text)
      return true
    }
    return false
  }
  Timer {
    id: pickHoldTimer
    interval: root.pickKeyDelay
    repeat: false
    onTriggered: root.releasePickInput()
  }
  Timer {
    id: selectTimer
    interval: 260
    repeat: false
    property string pendingName: ""
    property var pendingPane: null
    onTriggered: {
      if (!pendingPane || !pendingName) return
      pendingPane.focusName(pendingName)
      pendingName = ""
      pendingPane = null
    }
  }

  Timer {
    id: findDebounce
    interval: 320
    repeat: false
    onTriggered: {
      if (!root.findMode) return
      root.activePane().startSearch(pathBar.filterText)
    }
  }
  property bool sessionRestored: false
  function ensureSession() {
    if (sessionRestored) return
    sessionRestored = true
    restoreSession()
  }
  onServiceChanged: {
    if (!service) return
    ensureSession()
    if (paneA.path && paneA.rows.length === 0 && !paneA.loading) paneA.reload()
    if (root.split && paneB.path && paneB.rows.length === 0 && !paneB.loading) paneB.reload()
  }
  Connections {
    target: root.service
    enabled: root.service !== null
    function onConflictRaised(jobId, info) {
      var owner = typeof root.service.transferOwner === "function" ? root.service.transferOwner(jobId) : null
      if (owner && owner !== root) return
      root.presentConflict(jobId, info)
    }
  }
  Item {
    id: keyCatcher
    anchors.fill: parent
    focus: true
    property int shiftScanCode: -1
    Keys.onPressed: function (event) {
      if (event.key === Qt.Key_Shift) shiftScanCode = event.nativeScanCode
      root.shiftHeld = (event.modifiers & Qt.ShiftModifier) !== 0 || event.key === Qt.Key_Shift
      if (root.handleKey(event)) event.accepted = true
    }
    Keys.onReleased: function (event) {
      if (event.key === Qt.Key_Shift || (shiftScanCode > 0 && event.nativeScanCode === shiftScanCode)) {
        shiftScanCode = -1
        root.shiftHeld = false
      }
    }
    onActiveFocusChanged: if (!activeFocus) root.shiftHeld = false

    Column {
      anchors.fill: parent
      spacing: 0

      Rectangle {
        id: toolbar
        width: parent.width
        height: Style.space(38)
        color: Util.alpha(Commons.Color.foreground, 0.04)

        Row {
          id: navButtons
          anchors.left: parent.left
          anchors.leftMargin: Style.space(8)
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.space(4)

          Button {
            iconText: Icons.actionGlyph("back")
            tooltipText: "Back"
            enabled: root.activePane() ? root.activePane().canGoBack : false
            opacity: enabled ? 1 : 0.35
            onClicked: root.activePane().goBack()
          }

          Button {
            iconText: Icons.actionGlyph("forward")
            tooltipText: "Forward"
            enabled: root.activePane() ? root.activePane().canGoForward : false
            opacity: enabled ? 1 : 0.35
            onClicked: root.activePane().goForward()
          }

          Button {
            iconText: Icons.actionGlyph("up")
            tooltipText: "Up"
            onClicked: root.activePane().goUp()
          }
        }

        Row {
          id: rightControls
          anchors.right: parent.right
          anchors.rightMargin: Style.space(8)
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.space(4)

          Button {
            id: viewButton
            objectName: "viewButton"
            anchors.verticalCenter: parent.verticalCenter
            iconText: Icons.actionGlyph(root.viewGlyph())
            tooltipText: "View, zoom and sort"
            selected: root.menuOpen && root.menuKind === "view"
            onClicked: root.openToolbarMenu("view", viewButton)
          }

          Button {
            anchors.verticalCenter: parent.verticalCenter
            iconText: Icons.actionGlyph("copy")
            visible: root.split && root.activePane() !== null
              && root.activePane().selectedCount > 0
            tooltipText: "Copy the selection to the other pane"
            onClicked: root.transferToOtherPane("copy")
          }

          Button {
            anchors.verticalCenter: parent.verticalCenter
            iconText: Icons.actionGlyph("split")
            tooltipText: root.split ? "Close the second pane" : "Split into two panes"
            selected: root.split
            onClicked: root.toggleSplit()
          }

          Button {
            id: mainMenuButton
            objectName: "mainMenuButton"
            anchors.verticalCenter: parent.verticalCenter
            iconText: Icons.actionGlyph("menu")
            tooltipText: "Menu"
            selected: root.menuOpen && root.menuKind === "main"
            onClicked: root.openToolbarMenu("main", mainMenuButton)
          }
        }

        PathBar {
          id: pathBar
          objectName: "pathBar"
          onFilesDropped: function (urls, target, position) { root.handleDrop(urls, target, position) }
          anchors.left: navButtons.right
          anchors.right: rightControls.left
          anchors.leftMargin: Style.space(6)
          anchors.rightMargin: Style.space(6)
          anchors.verticalCenter: parent.verticalCenter
          path: root.activePane() ? root.activePane().path : ""
          home: root.home
          findMode: root.findMode

          onNavigate: function (target) {
            root.activePane().navigate(target)
            keyCatcher.forceActiveFocus()
          }

          onFilterEdited: function (text) {
            if (root.findMode) {
              findDebounce.restart()
              return
            }
            var p = root.activePane()
            if (p) p.filter = text
          }

          onSearchSubmitted: function (text) {
            if (!root.findMode) return
            findDebounce.stop()
            root.activePane().startSearch(text)
          }

          onDismissed: {
            root.exitFind()
            keyCatcher.forceActiveFocus()
          }

          onEditingFinished: keyCatcher.forceActiveFocus()
        }
      }

      Row {
        width: parent.width
        height: parent.height - toolbar.height - statusBar.height
          - (pickBar.visible ? pickBar.height : 0)
        spacing: 0

        SidebarPlaces {
          id: sidebar
          objectName: "sidebar"
          width: root.sidebarVisible ? Style.space(190) : 0
          height: parent.height
          visible: root.sidebarVisible
          service: root.service
          currentPath: root.activePane() ? root.activePane().path : ""
          showDrives: root.service ? root.service.settingNow("showDrives", true) !== false : true
          onNavigate: function (target) {
            pathBar.endEdit()
            root.activePane().navigate(target)
            keyCatcher.forceActiveFocus()
          }
          onOpenInNewTab: function (target) { root.newTab(root.activeSide, target) }
          onRemoveBookmark: function (target) { root.service.togglePinned(target) }
          onDropRequested: function (urls, dest, position) { root.handleDrop(urls, dest, position) }
          onHideDrive: function (key) { root.service.toggleHiddenDrive(key) }
          onMountDrive: function (device) { root.mountDriveAndOpen(device) }
          onUnlockDrive: function (row) { root.askUnlock(row) }
          onPlaceMenuRequested: function (row, x, y) { root.openPlaceMenu(row, x, y) }
          onBookmarkDropped: function (paths) { root.bookmarkFolders(paths) }
          onShowAllDrives: root.showDialog("settings", "Settings", "", null)
          onConnectServer: function (uri) { root.openServer(String(uri || "")) }
          onDisconnectServer: function (path) {
            if (root.service) root.service.disconnectServer(path, null, null)
          }
        }

        Row {
          id: panesRow
          width: parent.width - (root.sidebarVisible ? sidebar.width : 0)
          height: parent.height
          spacing: Style.space(2)

          Column {
            id: sideA
            width: root.split ? (panesRow.width - Style.space(2)) / 2 : panesRow.width
            height: parent.height
            spacing: 0

            TabStrip {
              id: tabStripA
              width: parent.width
              tabs: root.tabsA
              activeIndex: root.activeA
              visible: root.tabsA.length > 1 || root.split
              onSelectTab: function (index) { root.selectTab(0, index) }
              onCloseTab: function (index) { if (root.tabsA.length > 1) root.closeTab(0, index) }
              onAddTab: root.newTab(0, null)
            }

            TrashBar {
              id: trashBarA
              objectName: "trashBarA"
              width: parent.width
              recentPane: !root.picking && paneA.virtualView ? paneA : null
              visible: !!recentPane || root.paneInTrash(paneA)
              onForgetRequested: function (all) {
                root.activeSide = 0
                if (all) root.askClearRecent(); else root.forgetRecent(paneA.selectedPaths())
              }
              service: root.service
              onEmptyRequested: {
                root.activeSide = 0
                root.askEmptyTrash()
              }
            }

            PaneView {
              id: paneA
              width: parent.width
              patterns: root.picking ? root.pickPatterns() : []
              picking: root.picking
              height: parent.height - (tabStripA.visible ? tabStripA.height : 0)
                - (trashBarA.visible ? trashBarA.height : 0)
              service: root.service
              viewScale: root.viewScale
              captions: root.gridCaptions
              active: root.activeSide === 0
              onActivated: {
                root.activeSide = 0
                pathBar.endEdit()
                keyCatcher.forceActiveFocus()
              }
              onOpenRequested: function (entry) { root.handleOpenRequest(entry) }
              onNewTabRequested: function (path) { root.newTab(0, path) }
              onNavigated: function (p) { root.applyFolderView(0); root.rememberSession() }
              onDropRequested: function (urls, dest, position) { root.handleDrop(urls, dest, position) }
              onZoomRequested: function (delta) { root.nudgeViewScale(delta) }
              onContextRequested: function (entry, x, y) {
                root.menuKind = ""
                root.menuEntry = entry
                root.menuActions = root.contextActions(entry)
                root.menuCursor = -1
                root.menuX = x + (root.sidebarVisible ? sidebar.width : 0)
                root.menuY = y + toolbar.height + (tabStripA.visible ? tabStripA.height : 0)
                  + (trashBarA.visible ? trashBarA.height : 0)
                root.menuOpen = true
              }
            }
          }

          Column {
            id: sideB
            width: root.split ? (panesRow.width - Style.space(2)) / 2 : 0
            height: parent.height
            visible: root.split
            spacing: 0

            TabStrip {
              id: tabStripB
              width: parent.width
              tabs: root.tabsB
              activeIndex: root.activeB
              visible: root.tabsB.length > 1 || root.split
              onSelectTab: function (index) { root.selectTab(1, index) }
              onCloseTab: function (index) { if (root.tabsB.length > 1) root.closeTab(1, index) }
              onAddTab: root.newTab(1, null)
            }

            TrashBar {
              id: trashBarB
              objectName: "trashBarB"
              width: parent.width
              recentPane: !root.picking && paneB.virtualView ? paneB : null
              visible: !!recentPane || root.paneInTrash(paneB)
              onForgetRequested: function (all) {
                root.activeSide = 1
                if (all) root.askClearRecent(); else root.forgetRecent(paneB.selectedPaths())
              }
              service: root.service
              onEmptyRequested: {
                root.activeSide = 1
                root.askEmptyTrash()
              }
            }

            PaneView {
              id: paneB
              width: parent.width
              patterns: root.picking ? root.pickPatterns() : []
              picking: root.picking
              height: parent.height - (tabStripB.visible ? tabStripB.height : 0)
                - (trashBarB.visible ? trashBarB.height : 0)
              service: root.service
              viewScale: root.viewScale
              captions: root.gridCaptions
              active: root.activeSide === 1
              onActivated: {
                root.activeSide = 1
                pathBar.endEdit()
                keyCatcher.forceActiveFocus()
              }
              onOpenRequested: function (entry) { root.handleOpenRequest(entry) }
              onNewTabRequested: function (path) { root.newTab(1, path) }
              onNavigated: function (p) { root.applyFolderView(1); root.rememberSession() }
              onDropRequested: function (urls, dest, position) { root.handleDrop(urls, dest, position) }
              onZoomRequested: function (delta) { root.nudgeViewScale(delta) }
              onContextRequested: function (entry, x, y) {
                root.menuKind = ""
                root.menuEntry = entry
                root.menuActions = root.contextActions(entry)
                root.menuCursor = -1
                root.menuX = x + (root.sidebarVisible ? sidebar.width : 0) + sideA.width
                root.menuY = y + toolbar.height + (tabStripB.visible ? tabStripB.height : 0)
                  + (trashBarB.visible ? trashBarB.height : 0)
                root.menuOpen = true
              }
            }
          }
        }
      }

      Rectangle {
        id: pickBar
        objectName: "pickBar"
        width: parent.width
        height: Style.space(48)
        visible: root.picking
        color: Util.alpha(Commons.Color.accent, 0.08)

        Rectangle {
          width: parent.width
          height: Math.max(1, Style.space(1))
          color: Util.alpha(Commons.Color.accent, 0.35)
        }

        Row {
          id: pickLeft
          anchors.left: parent.left
          anchors.right: pickRight.left
          anchors.leftMargin: Style.space(12)
          anchors.rightMargin: Style.space(10)
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.space(10)

          Text {
            textFormat: Text.PlainText
            id: pickTitleText
            anchors.verticalCenter: parent.verticalCenter
            width: Math.min(implicitWidth, pickLeft.width * (root.pickNeedsName ? 0.35 : 1))
            text: root.pickTitle()
            color: Commons.Color.foreground
            font.family: Style.font.family
            font.pixelSize: Style.font.body
            elide: Text.ElideRight
          }

          EditField {
            id: pickNameField
            objectName: "pickNameField"
            anchors.verticalCenter: parent.verticalCenter
            width: pickLeft.width - pickTitleText.width - pickLeft.spacing
            visible: root.pickNeedsName
            placeholderText: "File name"
            onAccepted: root.acceptPick(null)
            Keys.onEscapePressed: root.cancelPick()
          }
        }

        Row {
          id: pickRight
          anchors.right: parent.right
          anchors.rightMargin: Style.space(12)
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.space(8)

          Dropdown {
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(190)
            visible: root.pickFilters().length > 0
            showLabel: false
            value: String(root.pickFilter)
            options: {
              var list = root.pickFilters()
              var out = []
              for (var i = 0; i < list.length; i++) out.push({ label: String(list[i].name || "Filter"), value: String(i) })
              return out
            }
            onChanged: function (v) { root.pickFilter = Number(v) }
          }

          Button {
            anchors.verticalCenter: parent.verticalCenter
            text: "Cancel"
            bordered: true
            onClicked: root.cancelPick()
          }

          Button {
            objectName: "pickAccept"
            anchors.verticalCenter: parent.verticalCenter
            enabled: !root.pickInputHeld
            opacity: enabled ? 1 : 0.4
            text: root.pickAcceptLabel()
            bordered: true
            selected: true
            onClicked: root.acceptPick(null)
          }
        }
      }

      Rectangle {
        id: statusBar
        width: parent.width
        height: Style.space(24)
        color: Util.alpha(Commons.Color.foreground, 0.04)

        Row {
          anchors.fill: parent
          anchors.leftMargin: Style.space(10)
          anchors.rightMargin: Style.space(10)
          spacing: Style.space(12)

          Text {
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: {
              var p = root.activePane()
              if (!p) return ""
              if (p.loading)
                return Model.formatCount(p.rows.length, "item", "items") + ", reading"
              if (p.selectedCount > 0)
                return Model.selectionSummary(p.selectedEntries)
              if (p.searching)
                return Model.formatCount(p.rows.length, "match", "matches")
                  + (p.searchTruncated ? " (truncated)" : "")
              return Model.formatCount(p.rows.length, "item", "items")
                + (p.truncated ? " (folder too large, showing the first " + p.total + ")" : "")
            }
            color: Util.alpha(Commons.Color.foreground, 0.6)
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }

          Text {
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: root.statusText
            color: Util.alpha(Commons.Color.foreground, 0.45)
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
            elide: Text.ElideRight
          }
        }

        Rectangle {
          id: transferChip
          objectName: "transferChip"
          anchors.right: helperErrorText.visible ? helperErrorText.left : parent.right
          anchors.rightMargin: Style.space(8)
          anchors.verticalCenter: parent.verticalCenter
          visible: root.transferCount > 0
          width: chipRow.implicitWidth + Style.space(14)
          height: Style.space(18)
          radius: Style.cornerRadius
          color: root.transfersOpen ? Util.alpha(Commons.Color.accent, 0.2)
            : (chipHover.hovered ? Util.alpha(Commons.Color.foreground, 0.1) : "transparent")

          HoverHandler { id: chipHover }

          MouseArea {
            anchors.fill: parent
            onClicked: root.showTransfers(!root.transfersOpen)
          }

          Row {
            id: chipRow
            anchors.centerIn: parent
            spacing: Style.space(6)

            Text {
              textFormat: Text.PlainText
              anchors.verticalCenter: parent.verticalCenter
              text: Icons.actionGlyph(root.runningTransfers > 0 ? "copy" : "check")
              color: root.runningTransfers > 0 ? Commons.Color.accent : Util.alpha(Commons.Color.foreground, 0.55)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }

            Rectangle {
              anchors.verticalCenter: parent.verticalCenter
              visible: root.runningTransfers > 0
              width: Style.space(48)
              height: Style.space(4)
              radius: height / 2
              color: Util.alpha(Commons.Color.foreground, 0.15)

              Rectangle {
                width: parent.width * (root.service ? root.service.transferFraction : 0)
                height: parent.height
                radius: parent.radius
                color: Commons.Color.accent
              }
            }

            Text {
              textFormat: Text.PlainText
              anchors.verticalCenter: parent.verticalCenter
              text: root.runningTransfers > 0
                ? Model.formatCount(root.runningTransfers, "transfer", "transfers")
                : Model.formatCount(root.transferCount, "transfer done", "transfers done")
              color: Util.alpha(Commons.Color.foreground, 0.6)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }

            Text {
              textFormat: Text.PlainText
              anchors.verticalCenter: parent.verticalCenter
              text: Icons.actionGlyph(root.transfersOpen ? "chevronDown" : "chevronUp")
              color: Util.alpha(Commons.Color.foreground, 0.45)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }
          }
        }

        Text {
          textFormat: Text.PlainText
          id: helperErrorText
          anchors.right: parent.right
          anchors.rightMargin: Style.space(10)
          anchors.verticalCenter: parent.verticalCenter
          visible: text !== ""
          text: root.service ? (root.service.bookmarksError || root.service.helperError || "") : ""
          color: Commons.Color.urgent
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }
    }

    TransferBar {
      objectName: "transferPanel"
      anchors.bottom: parent.bottom
      anchors.bottomMargin: Style.space(28)
      anchors.right: parent.right
      anchors.rightMargin: Style.space(12)
      service: root.service
      visible: root.transfersOpen && root.transferCount > 0
      onMinimizeRequested: root.showTransfers(false)
    }

    MouseArea {
      objectName: "sideButtons"
      anchors.fill: parent
      acceptedButtons: Qt.BackButton | Qt.ForwardButton | Qt.ExtraButton3 | Qt.ExtraButton4
      onPressed: function (mouse) { root.mouseNavigate(mouse.button, mouse.x, mouse.y) }
    }

    MouseArea {
      anchors.fill: parent
      visible: root.menuOpen
      acceptedButtons: Qt.LeftButton | Qt.RightButton
      onPressed: root.closeMenu()
    }

    Rectangle {
      id: contextMenu
      objectName: "contextMenu"
      visible: root.menuOpen
      x: Math.max(0, Math.min(root.menuX, keyCatcher.width - width - Style.space(8)))
      y: Math.max(0, Math.min(root.menuY, keyCatcher.height - height - Style.space(8)))
      width: root.menuWidth()
      height: menuColumn.implicitHeight + Style.space(8)
      color: Commons.Color.menu.background
      border.width: Math.max(1, Style.space(1))
      border.color: Commons.Color.menu.border
      radius: Style.cornerRadius

      Column {
        id: menuColumn
        anchors.fill: parent
        anchors.margins: Style.space(4)
        spacing: 0

        Repeater {
          model: root.menuOpen ? root.menuActions : []

          delegate: Item {
            id: menuRow
            required property var modelData
            required property int index
            readonly property bool isHeader: modelData.kind === "header"
            readonly property bool isZoom: modelData.kind === "zoom"
            readonly property bool isSeven: modelData.kind === "sevenzip"
            readonly property bool isToolRow: modelData.kind === "linkoder" || isSeven
            readonly property bool highlighted: !modelData.disabled && !isHeader
              && (root.menuCursor === index || (itemHover.hovered && !isZoom))
            width: menuColumn.width
            height: modelData.label === "" ? (isToolRow ? Style.space(24) : Style.space(7))
              : (isHeader ? Style.space(20) : Style.space(24))

            Rectangle {
              anchors.centerIn: parent
              width: parent.width - Style.space(8)
              height: 1
              visible: modelData.label === "" && !menuRow.isToolRow
              color: Util.alpha(Commons.Color.menu.text, 0.15)
            }

            Text {
              textFormat: Text.PlainText
              anchors.left: parent.left
              anchors.leftMargin: Style.space(8)
              anchors.bottom: parent.bottom
              anchors.bottomMargin: Style.space(2)
              visible: menuRow.isHeader
              text: modelData.label
              color: Util.alpha(Commons.Color.menu.text, 0.5)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }

            Rectangle {
              anchors.fill: parent
              visible: modelData.label !== "" && !menuRow.isHeader
              radius: Style.cornerRadius
              color: menuRow.highlighted ? Commons.Color.menu.selectedBackground : "transparent"

              HoverHandler { id: itemHover }

              Row {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Style.space(8)
                spacing: Style.space(8)

                Text {
                  textFormat: Text.PlainText
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(16)
                  horizontalAlignment: Text.AlignHCenter
                  text: menuRow.isZoom ? Icons.actionGlyph("search") : (modelData.glyph || "")
                  color: Util.alpha(Commons.Color.menu.text, modelData.disabled ? 0.3 : 0.7)
                  font.family: Style.font.family
                  font.pixelSize: Style.font.iconSmall
                }

                Text {
                  textFormat: Text.PlainText
                  anchors.verticalCenter: parent.verticalCenter
                  text: modelData.label
                  color: modelData.disabled
                    ? Util.alpha(Commons.Color.menu.text, 0.35)
                    : (menuRow.highlighted ? Commons.Color.menu.selectedText : Commons.Color.menu.text)
                  font.family: Style.font.family
                  font.pixelSize: Style.font.bodySmall
                }
              }

              Text {
                textFormat: Text.PlainText
                anchors.right: parent.right
                anchors.rightMargin: Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                visible: !menuRow.isZoom && !!modelData.hint
                text: modelData.hint || ""
                color: Util.alpha(menuRow.highlighted ? Commons.Color.menu.selectedText : Commons.Color.menu.text, 0.45)
                font.family: Style.font.family
                font.pixelSize: Style.font.caption
              }

              MouseArea {
                anchors.fill: parent
                enabled: !modelData.disabled && !menuRow.isZoom
                onClicked: root.runAction(modelData.key)
              }

              Row {
                anchors.right: parent.right
                anchors.rightMargin: Style.space(4)
                anchors.verticalCenter: parent.verticalCenter
                visible: menuRow.isZoom
                spacing: Style.space(2)

                Repeater {
                  model: menuRow.isZoom ? [
                    { action: "out", text: "\u2212", wide: false },
                    { action: "reset", text: "", wide: true },
                    { action: "in", text: "+", wide: false }
                  ] : []

                  delegate: Rectangle {
                    required property var modelData
                    readonly property bool atLimit: (modelData.action === "out" && root.viewScale <= root.minViewScale)
                      || (modelData.action === "in" && root.viewScale >= root.maxViewScale)
                    objectName: "zoom-" + modelData.action
                    width: Style.space(modelData.wide ? 44 : 22)
                    height: Style.space(20)
                    radius: Style.cornerRadius
                    color: zoomHover.hovered && !atLimit ? Util.alpha(Commons.Color.menu.text, 0.12) : "transparent"

                    HoverHandler { id: zoomHover }

                    Text {
                      textFormat: Text.PlainText
                      anchors.centerIn: parent
                      text: modelData.wide ? Math.round(root.viewScale * 100) + "%" : modelData.text
                      color: Util.alpha(menuRow.highlighted ? Commons.Color.menu.selectedText : Commons.Color.menu.text,
                        parent.atLimit ? 0.3 : 1)
                      font.family: Style.font.family
                      font.pixelSize: modelData.wide ? Style.font.caption : Style.font.bodySmall
                    }

                    MouseArea {
                      anchors.fill: parent
                      enabled: !parent.atLimit
                      onClicked: root.runZoom(modelData.action)
                    }
                  }
                }
              }
            }
            Row {
              anchors.horizontalCenter: parent.horizontalCenter
              anchors.verticalCenter: parent.verticalCenter
              spacing: 0
              visible: menuRow.isToolRow
              Repeater {
                model: menuRow.isSeven ? [
                  { mode: "extract", label: "7z-ex", first: true, disabled: !menuRow.modelData.readable },
                  { mode: "create", label: "7z-co", first: false },
                  { mode: "view", label: "7z-vi", first: false, disabled: !menuRow.modelData.readable }
                ] : [
                  { index: 0, label: "link", first: true },
                  { index: 1, label: "safe", first: false },
                  { index: 2, label: "make", first: false }
                ]
                delegate: Row {
                  required property var modelData
                  required property int index
                  spacing: 0
                  Text {
                    textFormat: Text.PlainText
                    visible: !modelData.first
                    text: "   |   "
                    color: Util.alpha(Commons.Color.menu.text, 0.4)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    anchors.verticalCenter: parent.verticalCenter
                  }
                  Text {
                    textFormat: Text.PlainText
                    text: modelData.label
                    color: toolItemHover.hovered || (root.menuCursor === menuRow.index
                      && (root.toolChoice === index
                        || (root.toolChoice < 0 && root.toolAllowed(menuRow.modelData, index))))
                      ? Commons.Color.menu.selectedText : Commons.Color.menu.text
                    opacity: modelData.disabled ? 0.35 : 1
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    anchors.verticalCenter: parent.verticalCenter
                    HoverHandler { id: toolItemHover }
                    MouseArea {
                      anchors.fill: parent
                      enabled: !modelData.disabled
                      onClicked: function (mouse) {
                        var copyOnly = (mouse.modifiers & Qt.ShiftModifier) !== 0
                        if (menuRow.isSeven) root.sevenAction(modelData.mode)
                        else linkoder.launch(modelData.index, copyOnly)
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }

    Rectangle {
      id: previewScrim
      objectName: "previewScrim"
      anchors.fill: parent
      visible: root.previewOpen
      color: Util.alpha(Commons.Color.background, 0.7)

      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onClicked: root.closePreview()
      }

      Rectangle {
        id: previewCard
        anchors.centerIn: parent
        width: Math.max(Style.space(240), parent.width - Style.space(60))
        height: Math.max(Style.space(200), parent.height - Style.space(60))
        color: Commons.Color.popups.background
        border.width: Math.max(1, Style.space(1))
        border.color: Commons.Color.popups.border
        radius: Style.cornerRadius

        MouseArea { anchors.fill: parent }

        Item {
          id: previewHeader
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: parent.top
          anchors.margins: Style.space(12)
          height: Style.space(40)

          Column {
            anchors.left: parent.left
            anchors.right: previewButtons.left
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(2)

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: root.previewEntry ? root.previewEntry.name : ""
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.subtitle
              elide: Text.ElideMiddle
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: root.previewDetails()
              color: Util.alpha(Commons.Color.popups.text, 0.55)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
            }
          }

          Row {
            id: previewButtons
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(6)

            Button {
              text: "Open"
              bordered: true
              onClicked: {
                var entry = root.previewEntry
                root.closePreview()
                root.activePane().openEntry(entry)
              }
            }

            Button {
              iconText: Icons.actionGlyph("close")
              tooltipText: "Close preview"
              onClicked: root.closePreview()
            }
          }
        }

        Item {
          id: previewBody
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: previewHeader.bottom
          anchors.bottom: parent.bottom
          anchors.margins: Style.space(12)
          clip: true

          ThumbImage {
            id: previewBase
            objectName: "previewBase"
            width: previewBody.width * root.previewZoom
            height: previewBody.height * root.previewZoom
            x: (previewBody.width - width) / 2 + root.previewPanX
            y: (previewBody.height - height) / 2 + root.previewPanY
            service: root.service
            active: root.previewOpen && root.previewKind === "image" && root.previewSide > 1024
            entry: active ? root.previewEntry : null
            generated: active && root.previewThumbable()
            requestSize: 1024
            sourceSize.width: requestSize
            sourceSize.height: requestSize
            visible: String(source) !== "" && status === Image.Ready && previewImage.status !== Image.Ready
          }

          ThumbImage {
            id: previewImage
            objectName: "previewImage"
            width: previewBody.width * root.previewZoom
            height: previewBody.height * root.previewZoom
            x: (previewBody.width - width) / 2 + root.previewPanX
            y: (previewBody.height - height) / 2 + root.previewPanY
            service: root.service
            active: root.previewOpen && root.previewKind === "image"
            entry: active ? root.previewEntry : null
            generated: active && root.previewThumbable()
            requestSize: root.previewSide
            sourceSize.width: requestSize
            sourceSize.height: requestSize
            cache: requestSize <= 1024
          }

          MouseArea {
            id: previewZoomArea
            objectName: "previewZoomArea"
            anchors.fill: parent
            enabled: root.previewOpen && root.previewKind === "image" && root.previewImageReady
            acceptedButtons: Qt.LeftButton
            cursorShape: root.previewZoom > 1 ? (pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor) : Qt.ArrowCursor
            property real startX: 0
            property real startY: 0
            property real startPanX: 0
            property real startPanY: 0
            onPressed: function (mouse) {
              startX = mouse.x
              startY = mouse.y
              startPanX = root.previewPanX
              startPanY = root.previewPanY
            }
            onPositionChanged: function (mouse) {
              if (pressed && root.previewZoom > 1) root.panPreview(startPanX + mouse.x - startX, startPanY + mouse.y - startY)
            }
            onDoubleClicked: root.resetPreviewZoom()
            onWheel: function (wheel) {
              var steps = wheel.angleDelta.y / 120
              if (steps !== 0) root.zoomPreviewAt(Math.pow(1.25, steps), wheel.x, wheel.y)
            }
          }

          Flickable {
            id: previewFlick
            anchors.fill: parent
            visible: root.previewKind === "text" && !root.previewBinary && !root.previewLoading
            contentWidth: Math.max(width, previewTextItem.implicitWidth)
            contentHeight: previewTextItem.implicitHeight + (root.previewTruncated ? Style.space(28) : 0)
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            ScrollBar.vertical: ScrollHandle {}
            ScrollBar.horizontal: ScrollHandle {}

            TextEdit {
              id: previewTextItem
              objectName: "previewText"
              readOnly: true
              selectByMouse: true
              textFormat: TextEdit.PlainText
              text: root.previewText
              color: Commons.Color.popups.text
              selectionColor: Util.alpha(Commons.Color.accent, 0.35)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
            }

            Text {
              textFormat: Text.PlainText
              y: previewTextItem.implicitHeight + Style.space(8)
              visible: root.previewTruncated
              text: "Showing the first 256 KB"
              color: Util.alpha(Commons.Color.popups.text, 0.5)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }
          }

          Loader {
            id: audioPreview
            objectName: "audioPreviewLoader"
            anchors.fill: parent
            active: root.previewOpen && root.previewKind === "audio"
            source: "AudioPreview.qml"
            onLoaded: {
              item.service = Qt.binding(function () { return root.service })
              item.thumbnails = Qt.binding(function () { return root.boolSetting("thumbnails", true) && !root.picking })
              item.volume = Qt.binding(function () { return root.previewVolume })
              item.muted = Qt.binding(function () { return root.previewMuted })
              item.entry = Qt.binding(function () { return root.previewKind === "audio" ? root.previewEntry : null })
              item.volumeMoved.connect(function (v) {
                root.previewVolume = v
                root.previewMuted = false
              })
              item.muteToggled.connect(function () { root.previewMuted = !root.previewMuted })
            }
          }

          Column {
            anchors.centerIn: parent
            spacing: Style.space(10)
            visible: root.previewKind === "folder" || root.previewKind === "none" || root.previewKind === "remoteaudio"
              || (root.previewKind === "text" && (root.previewBinary || root.previewLoading))
              || (root.previewKind === "image" && !root.previewImageReady)
              || (root.previewKind === "audio" && audioPreview.status === Loader.Error)

            Text {
              textFormat: Text.PlainText
              anchors.horizontalCenter: parent.horizontalCenter
              text: Icons.glyphFor(root.previewEntry)
              color: root.previewEntry && root.previewEntry.isDir ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.7)
              font.family: Style.font.family
              font.pixelSize: Style.font.displayLarge * 3
            }

            Text {
              textFormat: Text.PlainText
              anchors.horizontalCenter: parent.horizontalCenter
              text: root.previewLoading ? "Reading"
                : (root.previewKind === "image" && !root.previewImageFailed && root.previewThumbable() ? "Making a preview"
                : (root.previewKind === "image" ? "No preview for this image. Turn on Previews and thumbnails, or install a thumbnailer for it"
                : (root.previewKind === "folder" ? "Folder. Press Enter to open it."
                  : (root.previewKind === "remoteaudio" ? "Audio preview is off for network folders. Press Enter to open it."
                  : (root.previewKind === "audio" ? "Playing audio here needs the qt6-multimedia package"
                    : "No preview for this kind of file")))))
              color: Util.alpha(Commons.Color.popups.text, 0.55)
              font.family: Style.font.family
              font.pixelSize: Style.font.body
            }
          }
        }
      }
    }

    TextEditorView {
      id: textEditor
      service: root.service
      home: root.home
      onClosed: keyCatcher.forceActiveFocus()
      onSavedFile: function (saved) {
        var p = root.activePane()
        if (p && p.path === Model.dirname(saved)) p.refresh()
      }
    }

    DuplicatesView {
      id: duplicates
      service: root.service
      home: root.home
      thumbnails: root.boolSetting("thumbnails", true) && !root.picking
      onClosed: keyCatcher.forceActiveFocus()
      onOpenPath: function (path) {
        if (root.service) root.service.openExternally(path)
      }
      onReveal: function (path) {
        duplicates.close()
        root.revealFile(path)
      }
    }

    Rectangle {
      id: dialogScrim
      anchors.fill: parent
      visible: root.dialogMode !== ""
      color: Util.alpha(Commons.Color.background, 0.6)

      MouseArea {
        anchors.fill: parent
        onClicked: {
          if (root.dialogMode === "conflict") root.resolveConflict(root.folderConflict ? "cancel" : "skip", false)
          else root.closeDialog()
        }
      }

      Rectangle {
        objectName: "dialogCard"
        anchors.centerIn: parent
        width: Math.min(root.width - Style.space(24), root.dialogMode === "settings" ? Style.space(780)
          : (root.dialogMode === "shortcuts" ? Style.space(600)
          : (root.dialogMode === "properties" ? Style.space(460)
          : (root.dialogMode === "openwith" ? Style.space(540) : Style.space(360)))))
        height: dialogColumn.implicitHeight + Style.space(28)
        color: Commons.Color.popups.background
        border.width: Math.max(1, Style.space(1))
        border.color: Commons.Color.popups.border
        radius: Style.cornerRadius

        MouseArea { anchors.fill: parent }

        Column {
          id: dialogColumn
          objectName: "dialogColumn"
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.leftMargin: Style.space(14)
          anchors.rightMargin: Style.space(14)
          spacing: Style.space(10)

          Text {
            textFormat: Text.PlainText
            visible: root.dialogMode !== "properties"
            width: parent.width
            elide: Text.ElideMiddle
            text: root.dialogTitle
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.subtitle
          }

          EditField {
            id: dialogField
            objectName: "dialogField"
            width: parent.width
            placeholderText: root.dialogMode === "newlink" ? "Name of the link, or leave it empty to use the linked name" : ""
            visible: root.dialogMode === "rename" || root.dialogMode === "newfolder"
              || root.dialogMode === "newfile" || root.dialogMode === "path"
              || root.dialogMode === "bookmarkname" || root.dialogMode === "compress"
              || root.dialogMode === "newlink"
            onAccepted: root.submitDialog()
            Keys.onEscapePressed: root.closeDialog()
          }

          EditField {
            id: linkTargetField
            objectName: "linkTargetField"
            width: parent.width
            placeholderText: "Path to link to"
            visible: root.dialogMode === "newlink"
            onAccepted: root.submitDialog()
            Keys.onEscapePressed: root.closeDialog()
          }

          Text {
            objectName: "newlinkNote"
            textFormat: Text.PlainText
            width: parent.width
            visible: root.dialogMode === "newlink"
            text: "Type the absolute path to link to. A relative path is accepted too: it resolves to an absolute link against this folder."
            color: Util.alpha(Commons.Color.popups.text, 0.55)
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
            wrapMode: Text.Wrap
          }

          Dropdown {
            objectName: "compressFormat"
            width: parent.width
            visible: root.dialogMode === "compress"
            label: "Format"
            value: root.compressFormat
            options: [
              { label: ".zip, opens anywhere", value: ".zip" },
              { label: ".tar.xz, smaller, for Linux and macOS", value: ".tar.xz" },
              { label: ".tar.gz, for Linux and macOS", value: ".tar.gz" },
              { label: ".7z, smallest, needs 7-Zip on Windows", value: ".7z" }
            ]
            onChanged: function (v) { root.compressFormat = v }
          }

          Dropdown {
            objectName: "transcodeFormat"
            width: parent.width
            visible: root.dialogMode === "transcode"
            label: "Format"
            value: root.transcodeFormat
            options: root.dialogMode === "transcode" && root.dialogPayload ? root.transcodeChoices[root.dialogPayload.kind].formats : []
            onChanged: function (v) { root.setTranscodeFormat(v) }
          }

          Dropdown {
            objectName: "transcodeSize"
            width: parent.width
            visible: root.dialogMode === "transcode"
            label: "Size"
            value: root.transcodeResolution
            options: root.transcodeSizeOptions()
            onChanged: function (v) { root.transcodeResolution = v }
          }

          Text {
            textFormat: Text.PlainText
            width: parent.width
            visible: root.dialogMode === "transcode"
            text: root.transcodeResolution === "lossless"
              ? "A new file is made next to each one. Nothing is replaced. A lossless repack keeps every pixel and the photo's metadata, so the JPG can be rebuilt exactly with djxl."
              : "A new file is made next to each one. Nothing is replaced."
            color: Util.alpha(Commons.Color.popups.text, 0.6)
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
            wrapMode: Text.Wrap
          }

          Text {
            textFormat: Text.PlainText
            width: parent.width
            visible: root.dialogError !== ""
            text: root.dialogError
            color: Commons.Color.urgent
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.Wrap
          }

          EditField {
            id: appField
            objectName: "appField"
            width: parent.width
            visible: root.dialogMode === "openwith"
            placeholderText: "Search applications or type a command"
            onTextChanged: {
              root.appFilter = text
              root.appCursor = 0
            }
            onAccepted: root.chooseApp()
            Keys.onEscapePressed: root.closeDialog()
          }

          Rectangle {
            width: parent.width
            height: Style.space(30)
            visible: root.canRunTyped
            color: (runHover.hovered || root.appCursor < 0)
              ? Util.alpha(Commons.Color.foreground, 0.08) : "transparent"
            radius: Style.cornerRadius

            HoverHandler { id: runHover }

            Text {
              textFormat: Text.PlainText
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Style.space(8)
              anchors.rightMargin: Style.space(8)
              text: "Run " + root.appFilter
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              elide: Text.ElideRight
            }

            MouseArea {
              anchors.fill: parent
              onClicked: {
                root.appCursor = -1
                appField.forceActiveFocus()
              }
              onDoubleClicked: root.runTypedCommand()
            }
          }

          ListView {
            objectName: "openWithList"
            width: parent.width
            height: Math.max(Style.space(80), Math.min(Style.space(240), root.dialogRoom - Style.space(90)))
            currentIndex: root.appCursor
            onCurrentIndexChanged: if (currentIndex >= 0) positionViewAtIndex(currentIndex, ListView.Contain)
            visible: root.dialogMode === "openwith"
            clip: true
            model: root.dialogMode === "openwith" ? root.filteredApps() : []

            ScrollBar.vertical: ScrollHandle {}

            delegate: Rectangle {
              required property var modelData
              width: ListView.view.width
              height: Style.space(26)
              required property int index
              color: (appHover.hovered || root.appCursor === index)
                ? Util.alpha(Commons.Color.foreground, 0.08) : "transparent"
              radius: Style.cornerRadius

              HoverHandler { id: appHover }

              Image {
                id: appIcon
                anchors.left: parent.left
                anchors.leftMargin: Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(18)
                height: Style.space(18)
                sourceSize.width: width * 2
                sourceSize.height: height * 2
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                source: String(modelData.icon || "").charAt(0) === "/"
                  ? "file://" + modelData.icon
                  : Quickshell.iconPath(String(modelData.icon || ""), "application-x-executable")
              }

              Text {
                textFormat: Text.PlainText
                anchors.left: appIcon.right
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Style.space(8)
                text: modelData.name
                color: Commons.Color.popups.text
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                elide: Text.ElideRight
              }

              MouseArea {
                anchors.fill: parent
                onClicked: {
                  root.appCursor = index
                  appField.forceActiveFocus()
                }
                onDoubleClicked: root.launchApp(modelData)
              }
            }
          }

          Toggle {
            objectName: "appAlwaysToggle"
            width: parent.width
            visible: root.dialogMode === "openwith" && !(root.dialogPayload && root.dialogPayload.isDir)
            label: Model.alwaysOpenLabel(root.dialogPayload)
            titleSize: Style.font.bodySmall
            checked: root.appAlways
            onClicked: root.appAlways = !root.appAlways
          }

          Flickable {
            width: parent.width
            height: Math.min(Style.space(430), shortcutColumn.implicitHeight, root.dialogRoom)
            visible: root.dialogMode === "shortcuts"
            contentHeight: shortcutColumn.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            ScrollBar.vertical: ScrollHandle {}

            Column {
              id: shortcutColumn
              objectName: "shortcutColumn"
              width: parent.width
              spacing: Style.space(2)

              Repeater {
                model: root.dialogMode === "shortcuts" ? root.shortcutRows() : []

                delegate: Item {
                  required property var modelData
                  width: shortcutColumn.width
                  height: modelData.section ? Style.space(26)
                    : Math.max(Style.space(20), shortcutKeys.implicitHeight + Style.space(4), shortcutLabel.implicitHeight + Style.space(4))

                  Text {
                    textFormat: Text.PlainText
                    anchors.left: parent.left
                    anchors.bottom: parent.bottom
                    visible: modelData.section !== undefined
                    text: modelData.section ? modelData.section : ""
                    color: Commons.Color.accent
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                  }

                  Text {
                    id: shortcutKeys
                    textFormat: Text.PlainText
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.topMargin: Style.space(2)
                    visible: modelData.section === undefined
                    width: Style.space(220)
                    wrapMode: Text.Wrap
                    text: modelData.keys ? modelData.keys : ""
                    color: Commons.Color.popups.text
                    font.family: Style.font.family
                    font.pixelSize: Style.font.bodySmall
                  }

                  Text {
                    id: shortcutLabel
                    textFormat: Text.PlainText
                    anchors.left: parent.left
                    anchors.leftMargin: Style.space(228)
                    anchors.right: parent.right
                    anchors.rightMargin: Style.space(10)
                    anchors.top: parent.top
                    anchors.topMargin: Style.space(2)
                    visible: modelData.section === undefined
                    text: modelData.label ? modelData.label : ""
                    color: Util.alpha(Commons.Color.popups.text, 0.65)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.bodySmall
                    wrapMode: Text.Wrap
                  }
                }
              }
            }
          }

          Row {
            id: settingsBody
            objectName: "settingsBody"
            width: parent.width
            height: Math.min(Style.space(430), root.dialogRoom)
            visible: root.dialogMode === "settings"
            spacing: Style.space(10)

            Column {
              id: settingsNav
              width: settingsBody.width < Style.space(520) ? Style.space(104) : Style.space(150)
              height: parent.height
              spacing: Style.space(2)

              Repeater {
                model: root.dialogMode === "settings" ? root.settingsSections() : []

                delegate: Rectangle {
                  required property var modelData
                  width: settingsNav.width
                  height: Style.space(28)
                  radius: Style.cornerRadius
                  color: root.settingsSection === modelData.key
                    ? Util.alpha(Commons.Color.accent, 0.18)
                    : (navHover.hovered ? Util.alpha(Commons.Color.foreground, 0.08) : "transparent")

                  HoverHandler { id: navHover }

                  Text {
                    textFormat: Text.PlainText
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: Style.space(10)
                    anchors.rightMargin: Style.space(6)
                    text: modelData.label
                    color: Commons.Color.popups.text
                    font.family: Style.font.family
                    font.pixelSize: Style.font.bodySmall
                    elide: Text.ElideRight
                  }

                  MouseArea {
                    anchors.fill: parent
                    onClicked: root.settingsSection = modelData.key
                  }
                }
              }
            }

            Rectangle {
              width: Math.max(1, Style.space(1))
              height: parent.height
              color: Util.alpha(Commons.Color.foreground, 0.12)
            }

            Flickable {
              width: settingsBody.width - settingsNav.width
                - Style.space(20) - Math.max(1, Style.space(1))
              height: parent.height
              contentHeight: settingsColumn.implicitHeight
              clip: true
              boundsBehavior: Flickable.StopAtBounds

              ScrollBar.vertical: ScrollHandle {}

              Column {
                id: settingsColumn
                width: parent.width
                spacing: Style.space(4)

                Column {
                  width: settingsColumn.width
                  spacing: Style.space(4)
                  visible: root.settingsSection === "opening"

                  Toggle {
                    width: parent.width
                    label: "Open as a popup"
                    description: root.popupMode
                      ? "A centred panel over the desktop that closes when you click away"
                      : "Currently a normal window that tiles and resizes like any app"
                    checked: root.popupMode
                    onClicked: {
                      if (!root.service) return
                      root.service.updateSetting("windowMode", root.popupMode ? "window" : "popup")
                    }
                  }

                  Toggle {
                    width: parent.width
                    label: "Default file manager"
                    description: root.service && root.service.isDefaultFileManager
                      ? "Folders opened from other apps come here"
                      : "Other apps currently open folders in something else"
                    checked: root.service ? root.service.isDefaultFileManager : false
                    onClicked: {
                      if (!root.service) return
                      root.service.setDefaultFileManager(!checked, null, null)
                    }
                  }

                  Toggle {
                    width: parent.width
                    label: "Pick files for other apps"
                    description: root.service && root.service.filePickerBusy
                      ? "Waiting for your password"
                      : (root.service && root.service.filePicker
                        ? "Upload and save dialogs in browsers and other apps open Omafile"
                        : "Use Omafile instead of the GTK dialog when an app asks for a file. Asks for your password once.")
                    checked: root.service ? root.service.filePicker : false
                    onClicked: {
                      if (!root.service) return
                      root.service.setFilePicker(!checked)
                    }
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    visible: root.service ? root.service.filePickerError !== "" : false
                    text: root.service ? root.service.filePickerError : ""
                    color: Commons.Color.urgent
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.Wrap
                  }

                  PanelSectionHeader {
                    width: parent.width
                    text: "Start folder"
                  }

                  EditField {
                    width: parent.width
                    text: root.textSetting("homePath", "")
                    placeholderText: "Your home folder"
                    onAccepted: root.applySettingNow("homePath", text)
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    text: "Press Enter to save"
                    color: Util.alpha(Commons.Color.popups.text, 0.5)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                  }
                }

                Column {
                  width: settingsColumn.width
                  spacing: Style.space(4)
                  visible: root.settingsSection === "browsing"

                  Repeater {
                    model: root.dialogMode === "settings" ? root.browsingRows() : []

                    delegate: Toggle {
                      required property var modelData
                      width: settingsColumn.width
                      label: modelData.label
                      description: modelData.description
                      checked: root.boolSetting(modelData.key, modelData.fallback !== false)
                      onClicked: root.applySettingNow(modelData.key, !checked)
                    }
                  }

                  Dropdown {
                    objectName: "previewSizeSetting"
                    width: parent.width
                    label: "Image preview size"
                    value: root.textSetting("previewSize", "auto")
                    options: [
                      { label: "Automatic, sharp on your screen", value: "auto" },
                      { label: "1024 px, quickest", value: "1024" },
                      { label: "2048 px", value: "2048" },
                      { label: "4096 px, for 4K screens", value: "4096" },
                      { label: "7680 px, for 8K pictures", value: "7680" }
                    ]
                    onChanged: function (v) { root.applySettingNow("previewSize", v) }
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    text: "The Space preview. Bigger is sharper when you zoom in, takes a few seconds the first time, and is kept in Omafile's cache. Automatic stops at 4096 px."
                    color: Util.alpha(Commons.Color.popups.text, 0.5)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.Wrap
                  }

                  Dropdown {
                    objectName: "dropActionSetting"
                    width: parent.width
                    label: "Drag and drop"
                    value: root.textSetting("dropAction", "auto")
                    options: [
                      { label: "Automatic", value: "auto" },
                      { label: "Always ask", value: "ask" },
                      { label: "Always copy", value: "copy" },
                      { label: "Always move", value: "move" }
                    ]
                    onChanged: function (v) { root.applySettingNow("dropAction", v) }
                  }

                  PanelSectionHeader {
                    width: parent.width
                    text: "Defaults for new tabs"
                  }

                  Dropdown {
                    width: parent.width
                    label: "Sort by"
                    value: root.textSetting("sortBy", "name")
                    options: [
                      { label: "Name", value: "name" },
                      { label: "Size", value: "size" },
                      { label: "Modified", value: "modified" },
                      { label: "Type", value: "type" }
                    ]
                    onChanged: function (v) { root.applySettingNow("sortBy", v) }
                  }

                  Dropdown {
                    width: parent.width
                    label: "View"
                    value: root.textSetting("defaultView", "list")
                    options: [
                      { label: "List", value: "list" },
                      { label: "Compact", value: "compact" },
                      { label: "Grid", value: "grid" },
                      { label: "Gallery", value: "gallery" }
                    ]
                    onChanged: function (v) { root.applySettingNow("defaultView", v) }
                  }
                }

                Column {
                  width: settingsColumn.width
                  spacing: Style.space(6)
                  visible: root.settingsSection === "view"

                  PanelSectionHeader {
                    width: parent.width
                    text: "Rows, icons and grid cells"
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    text: "Currently " + Math.round(root.viewScale * 100) + " percent. Ctrl with plus, minus, zero or the scroll wheel also works."
                    color: Util.alpha(Commons.Color.popups.text, 0.6)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.Wrap
                  }

                  PanelSlider {
                    width: parent.width
                    value: root.viewScale
                    minimum: root.minViewScale
                    maximum: root.maxViewScale
                    step: 0.05
                    onReleased: function (v) { root.setViewScale(v) }
                  }

                  Button {
                    text: "Reset to 100 percent"
                    bordered: true
                    onClicked: root.setViewScale(1)
                  }

                  PanelSectionHeader {
                    width: parent.width
                    text: "Grid captions"
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    text: "Extra lines under names in grid view. More of them appear as you zoom in."
                    color: Util.alpha(Commons.Color.popups.text, 0.6)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.Wrap
                  }

                  Repeater {
                    model: [
                      { key: "gridCaption1", label: "First" },
                      { key: "gridCaption2", label: "Second" },
                      { key: "gridCaption3", label: "Third" }
                    ]

                    delegate: Dropdown {
                      required property var modelData
                      objectName: "captionPicker-" + modelData.key
                      width: settingsColumn.width
                      label: modelData.label
                      value: root.textSetting(modelData.key, "none")
                      options: root.captionOptions
                      onChanged: function (v) { root.applySettingNow(modelData.key, v) }
                    }
                  }
                }

                Column {
                  width: settingsColumn.width
                  spacing: Style.space(4)
                  visible: root.settingsSection === "deleting"

                  Repeater {
                    model: root.dialogMode === "settings" ? root.deletingRows() : []

                    delegate: Toggle {
                      required property var modelData
                      width: settingsColumn.width
                      label: modelData.label
                      description: modelData.description
                      checked: root.boolSetting(modelData.key, true)
                      onClicked: root.applySettingNow(modelData.key, !checked)
                    }
                  }
                }

                Loader {
                  width: settingsColumn.width
                  active: root.dialogMode === "settings" && root.settingsSection === "linkoder"
                  visible: active
                  sourceComponent: LinkoderSettings { browser: root }
                }
                Column {
                  width: settingsColumn.width
                  spacing: Style.space(4)
                  visible: root.settingsSection === "commands"

                  PanelSectionHeader {
                    width: parent.width
                    text: "Terminal"
                  }

                  EditField {
                    width: parent.width
                    text: root.textSetting("terminal", "")
                    placeholderText: "System default"
                    onAccepted: root.applySettingNow("terminal", text)
                  }

                  PanelSectionHeader {
                    width: parent.width
                    text: "Editor"
                  }

                  Dropdown {
                    objectName: "editorSetting"
                    width: parent.width
                    showLabel: false
                    value: root.editorSettingValue
                    options: root.dialogMode === "settings" ? root.editorSettingOptions() : []
                    onChanged: function (v) { root.chooseEditorSetting(v) }
                  }

                  EditField {
                    objectName: "editorCommandField"
                    width: parent.width
                    visible: root.editorSettingValue === "own"
                    text: root.textSetting("editor", "")
                    placeholderText: "For example code --new-window"
                    onAccepted: root.saveEditorCommand(text)
                  }

                  PanelSectionHeader {
                    width: parent.width
                    text: "Agent"
                  }

                  EditField {
                    width: parent.width
                    objectName: "agentField"
                    text: root.textSetting("agent", "")
                    placeholderText: root.dialogMode === "settings" ? root.agentPlaceholder() : ""
                    onAccepted: root.applySettingNow("agent", text)
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    text: "Commands such as alacritty -e nvim or omp. Leave the agent empty to follow omarchy default agent. Press Enter to save."
                    color: Util.alpha(Commons.Color.popups.text, 0.5)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.Wrap
                  }
                }

                Column {
                  width: settingsColumn.width
                  spacing: Style.space(4)
                  visible: root.settingsSection === "bar"

                  Repeater {
                    model: root.dialogMode === "settings" ? root.barRows() : []

                    delegate: Toggle {
                      required property var modelData
                      width: settingsColumn.width
                      label: modelData.label
                      description: modelData.description
                      checked: root.boolSetting(modelData.key, true)
                      onClicked: root.applySettingNow(modelData.key, !checked)
                    }
                  }

                  Toggle {
                    width: parent.width
                    label: "Trash can in the bar"
                    description: root.service && root.service.trashIcon
                      ? "A trash can of its own in the bar. Drag it anywhere from the Omarchy bar settings."
                      : "Adds a trash can to the bar, separate from this icon, showing how many items are in it"
                    checked: root.service ? root.service.trashIcon : false
                    onClicked: {
                      if (!root.service) return
                      root.service.setTrashIcon(!checked, null, null)
                    }
                  }

                  Toggle {
                    width: parent.width
                    visible: root.service ? root.service.trashIcon : false
                    label: "Ask before emptying"
                    description: "The first right click arms the trash can, the second empties it"
                    checked: root.boolSetting("trashConfirm", true)
                    onClicked: root.applySettingNow("trashConfirm", !checked)
                  }

                  PanelSectionHeader {
                    width: parent.width
                    text: "Bar glyph"
                  }

                  EditField {
                    width: parent.width
                    text: root.textSetting("glyph", "")
                    placeholderText: "Folder"
                    onAccepted: root.applySettingNow("glyph", text)
                  }
                }

                Column {
                  width: settingsColumn.width
                  spacing: Style.space(4)
                  visible: root.settingsSection === "drives"

                  Toggle {
                    width: parent.width
                    label: "Show drives"
                    description: "The Drives section in the sidebar"
                    checked: root.boolSetting("showDrives", true)
                    onClicked: root.applySettingNow("showDrives", !checked)
                  }

                  PanelSectionHeader {
                    width: parent.width
                    visible: root.hiddenDriveRows().length > 0
                    text: "Hidden drives"
                  }

                  Repeater {
                    model: root.dialogMode === "settings" ? root.hiddenDriveRows() : []

                    delegate: PlaceRow {
                      required property var modelData
                      width: settingsColumn.width
                      label: modelData.path
                      glyph: Icons.placeGlyph("drive")
                      trailing: "show"
                      onClicked: root.service.toggleHiddenDrive(modelData.path)
                    }
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    visible: root.hiddenDriveRows().length === 0
                    text: "No hidden drives"
                    color: Util.alpha(Commons.Color.popups.text, 0.5)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                  }
                }
                Column {
                  width: settingsColumn.width
                  visible: root.settingsSection === "sevenzip"
                  Toggle {
                    width: parent.width
                    label: "Enable 7-Zip"
                    description: root.sevenStatus || "Browse, extract and create archives with the installed 7zip package"
                    checked: root.sevenEnabled
                    onClicked: root.applySettingNow("sevenZipEnabled", !checked)
                  }
                }
              }
            }
          }

          Column {
            width: parent.width
            visible: root.dialogMode === "connect"
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: "Address, for example smb://server/share, sftp://user@host or dav://host/path"
              color: Util.alpha(Commons.Color.popups.text, 0.6)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
            }

            EditField {
              id: serverField
              objectName: "serverField"
              width: parent.width
              placeholderText: "smb://server/share"
              onAccepted: root.submitConnect()
              Keys.onEscapePressed: root.closeDialog()
            }

            Toggle {
              width: parent.width
              label: "Connect anonymously"
              description: "Leave the user and password blank"
              checked: root.connectAnonymous
              onClicked: root.connectAnonymous = !root.connectAnonymous
            }

            EditField {
              id: userField
              objectName: "userField"
              width: parent.width
              visible: !root.connectAnonymous
              placeholderText: "User name"
              Keys.onEscapePressed: root.closeDialog()
            }

            EditField {
              id: domainField
              width: parent.width
              visible: !root.connectAnonymous
              placeholderText: "Domain or workgroup, optional"
              Keys.onEscapePressed: root.closeDialog()
            }

            EditField {
              id: passwordField
              objectName: "passwordField"
              width: parent.width
              visible: !root.connectAnonymous
              placeholderText: "Password"
              password: true
              onAccepted: root.submitConnect()
              Keys.onEscapePressed: root.closeDialog()
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              visible: root.connectStatus !== ""
              text: root.connectStatus
              color: root.connectFailed ? Commons.Color.urgent : Util.alpha(Commons.Color.popups.text, 0.7)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.Wrap
            }
          }

          Column {
            id: editorPickColumn
            width: parent.width
            visible: root.dialogMode === "editorpick"
            spacing: Style.space(6)

            Text {
              textFormat: Text.PlainText
              objectName: "editorPickMessage"
              width: parent.width
              text: root.editorPickError !== "" ? root.editorPickError
                : "Pick how Omafile opens files in an editor. It remembers your choice."
              color: root.editorPickError !== "" ? Commons.Color.urgent : Util.alpha(Commons.Color.popups.text, 0.7)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.Wrap
            }

            Repeater {
              model: root.dialogMode === "editorpick" ? root.editorPickOptions() : []

              delegate: Rectangle {
                required property var modelData
                objectName: "editorPick-" + modelData.value
                width: editorPickColumn.width
                height: pickLabels.implicitHeight + Style.space(12)
                radius: Style.cornerRadius
                color: root.editorPick === modelData.value
                  ? Util.alpha(Commons.Color.accent, 0.18)
                  : (pickHover.hovered ? Util.alpha(Commons.Color.foreground, 0.08) : "transparent")

                HoverHandler { id: pickHover }

                Column {
                  id: pickLabels
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.leftMargin: Style.space(8)
                  anchors.rightMargin: Style.space(8)
                  anchors.verticalCenter: parent.verticalCenter

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    text: modelData.label
                    color: Commons.Color.popups.text
                    font.family: Style.font.family
                    font.pixelSize: Style.font.body
                    elide: Text.ElideRight
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    visible: modelData.description !== ""
                    text: modelData.description
                    color: Util.alpha(Commons.Color.popups.text, 0.55)
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                    elide: Text.ElideRight
                  }
                }

                MouseArea {
                  anchors.fill: parent
                  onClicked: root.chooseEditorPick(modelData.value)
                  onDoubleClicked: {
                    root.chooseEditorPick(modelData.value)
                    if (modelData.value !== "own") root.submitEditorPick()
                  }
                }
              }
            }

            EditField {
              id: editorCustomField
              objectName: "editorCustomField"
              width: parent.width
              visible: root.dialogMode === "editorpick" && root.editorPick === "own"
              placeholderText: "For example code --new-window"
              onAccepted: root.submitEditorPick()
              Keys.onEscapePressed: root.closeDialog()
            }

            Toggle {
              objectName: "editorPickAlso"
              width: parent.width
              visible: root.editorPickCanAlso
              label: "Also make it Omarchy's default editor"
              description: "Changes it for all of Omarchy, not just Omafile"
              checked: root.editorPickAlso
              onClicked: root.editorPickAlso = !root.editorPickAlso
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: "Change it later in Settings, under Commands."
              color: Util.alpha(Commons.Color.popups.text, 0.5)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
            }
          }

          Column {
            width: parent.width
            visible: root.dialogMode === "unlock"
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: "Enter the passphrase for this encrypted drive. It is not stored."
              color: Util.alpha(Commons.Color.popups.text, 0.6)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
            }

            EditField {
              id: unlockField
              objectName: "unlockField"
              width: parent.width
              placeholderText: "Passphrase"
              password: true
              onAccepted: root.submitUnlock()
              Keys.onEscapePressed: root.closeDialog()
            }

            Text {
              textFormat: Text.PlainText
              objectName: "unlockStatus"
              width: parent.width
              visible: root.unlockStatus !== ""
              text: root.unlockStatus
              color: root.unlockFailed ? Commons.Color.urgent : Util.alpha(Commons.Color.popups.text, 0.7)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.Wrap
            }
          }

          Flickable {
            id: propsFlick
            objectName: "propsFlick"
            width: parent.width
            visible: root.dialogMode === "properties"
            height: Math.min(propsPanel.implicitHeight, Math.max(Style.space(120), root.dialogRoom - Style.space(60)))
            implicitHeight: height
            contentHeight: propsPanel.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            ScrollBar.vertical: ScrollHandle {}

            PropertiesPanel {
              id: propsPanel
              objectName: "propsPanel"
              width: propsFlick.width
              entry: root.dialogMode === "properties" ? root.dialogPayload : null
              info: root.propsInfo
              identity: root.propsIdentity
              service: root.service
              bytes: root.propsBytes
              files: root.propsFiles
              dirs: root.propsDirs
              usageDone: root.propsUsageDone
              openerMime: root.propsOpenerMime
              openerHandler: root.propsOpenerHandler
              onOpenerChosen: function (handler) { root.chooseOpener(handler) }
              onApplied: function (path, settled) { root.refreshPropsInfo(path, settled) }
            }
          }

          Column {
            width: parent.width
            visible: root.dialogMode === "conflict"
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: root.conflictMessage()
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.Wrap
            }

            Row {
              visible: root.folderConflict
              spacing: Style.space(8)
              Button { text: "Merge  M"; bordered: true; onClicked: root.resolveConflict("merge", false) }
              Button { text: "Replace  R"; bordered: true; onClicked: root.resolveConflict("overwrite", false) }
              Button { text: "Cancel  Esc"; bordered: true; onClicked: root.resolveConflict("cancel", false) }
            }

            Row {
              visible: !root.folderConflict
              spacing: Style.space(8)

              Button {
                text: "Replace  R"
                bordered: true
                onClicked: root.resolveConflict("overwrite", root.conflictAll)
              }

              Button {
                text: "Keep both  K"
                bordered: true
                onClicked: root.resolveConflict("rename", root.conflictAll)
              }

              Button {
                text: "Skip  S"
                bordered: true
                onClicked: root.resolveConflict("skip", root.conflictAll)
              }

              Button {
                objectName: "conflictAllButton"
                text: "For all  A"
                bordered: true
                selected: root.conflictAll
                onClicked: root.conflictAll = !root.conflictAll
              }
            }
          }

          Row {
            width: parent.width
            layoutDirection: Qt.RightToLeft
            spacing: Style.space(8)
            visible: root.dialogMode !== "conflict"

            Button {
              objectName: "dialogConfirmButton"
              enabled: (root.dialogMode !== "openwith" || root.appChoiceReady)
                && (root.dialogMode !== "unlock" || !root.unlockBusy) && !root.propsApplying
              opacity: enabled ? 1 : 0.4
              text: root.isReadOnlyDialog() ? "Close"
                : (root.dialogMode === "connect" ? "Connect"
                  : (root.dialogMode === "unlock" ? "Unlock" : (root.dialogMode === "editorpick" ? "Open"
                    : (root.dialogMode === "openwith" ? "Open"
                      : (root.dialogMode === "compress" ? "Compress"
                        : (root.dialogMode === "transcode" ? "Transcode"
                          : (root.dialogMode === "newlink" ? "Create link" : "Confirm")))))))
              bordered: true
              onClicked: {
                if (root.isReadOnlyDialog()) root.closeDialog()
                else if (root.dialogMode === "openwith") root.chooseApp()
                else if (root.dialogMode === "connect") root.submitConnect()
                else if (root.dialogMode === "unlock") root.submitUnlock()
                else if (root.dialogMode === "editorpick") root.submitEditorPick()
                else root.submitDialog()
              }
            }

            Button {
              text: "Cancel"
              bordered: true
              visible: !root.isReadOnlyDialog()
              onClicked: root.closeDialog()
            }
          }
        }
      }
    }

    ConfirmDialog {
      id: confirm
      anchors.fill: parent
      cancelText: "Cancel"
      onOpenedChanged: if (!opened && root.pendingConflicts.length > 0) Qt.callLater(root.showNextConflict)
      onCanceled: {
        confirm.opened = false
        root.dialogPayload = null
        root.confirmAction = ""
        if (root.pickNeedsName) pickNameField.forceActiveFocus()
        else keyCatcher.forceActiveFocus()
      }
      onConfirmed: {
        confirm.opened = false
        var targets = root.dialogPayload
        var action = root.confirmAction
        root.dialogPayload = null
        root.confirmAction = ""
        if (action === "emptytrash") root.performEmptyTrash()
        else if (action === "clearrecent") root.forgetRecent(null)
        else if (targets && action === "trash") root.performTrash(targets)
        else if (targets && action === "pickreplace") root.completePick(targets)
        else if (targets && action === "openmany") root.openEntries(targets)
        else if (targets) root.performDelete(targets)
        keyCatcher.forceActiveFocus()
      }
    }
  }

  function filteredApps() {
    var out = []
    var all = DesktopEntries.applications ? DesktopEntries.applications.values : []
    var needle = String(appFilter || "").toLowerCase()
    for (var i = 0; i < all.length; i++) {
      var app = all[i]
      if (!app || app.noDisplay) continue
      if (needle && String(app.name || "").toLowerCase().indexOf(needle) < 0) continue
      out.push(app)
      if (out.length >= 200) break
    }
    out.sort(function (a, b) {
      return String(a.name || "").toLowerCase() < String(b.name || "").toLowerCase() ? -1 : 1
    })
    return out
  }

  function shortcutRows() {
    return [
      { section: "Navigation" },
      { keys: "Enter / Ctrl+O / Alt+Down", label: "Open the selected items" },
      { keys: "Backspace / Alt+Up", label: "Go to the parent folder" },
      { keys: "Alt+Left / Alt+Right", label: "Back and forward" },
      { keys: "Alt+Home", label: "Go to your home folder" },
      { keys: "Ctrl+L", label: "Type a path" },
      { keys: "/  or  ~", label: "Type a path, starting from root or home" },
      { keys: "Arrows", label: "Move the cursor, Shift+Arrows to select as you go" },
      { keys: "PageUp / PageDown", label: "Move the cursor a page at a time" },
      { keys: "Home / End", label: "First and last item" },
      { keys: "F5 / Ctrl+R", label: "Refresh" },
      { keys: "Ctrl+.", label: "Open a terminal in this folder" },
      { section: "Moving around without a mouse" },
      { keys: "Tab", label: "Sidebar, or the other pane when split" },
      { keys: "Shift+Tab", label: "Jump to the sidebar" },
      { keys: "Arrows, Enter", label: "Move and open, once in the sidebar" },
      { keys: "Ctrl+Up / Ctrl+Down", label: "Move a sidebar row within its section" },
      { keys: "Ctrl+Enter", label: "Open a sidebar place in a new tab" },
      { keys: "Delete", label: "Remove a bookmark or hide a drive, in the sidebar" },
      { keys: "Escape / Right", label: "Leave the sidebar" },
      { keys: "Shift+F10 / Menu", label: "Open the context menu on the current item" },
      { keys: "F10", label: "Open the menu for this folder" },
      { section: "Selection" },
      { keys: "Ctrl+Click", label: "Add one item to the selection" },
      { keys: "Ctrl+Space", label: "Add the item under the cursor" },
      { keys: "Shift+Click, Shift+Arrows", label: "Select a range" },
      { keys: "Ctrl+A", label: "Select everything" },
      { keys: "Ctrl+Shift+I", label: "Invert the selection" },
      { keys: "Escape", label: "Close search or the filter, then clear the selection" },
      { section: "Files" },
      { keys: "Ctrl+C / Ctrl+X / Ctrl+V", label: "Copy, cut and paste" },
      { keys: "Ctrl+Z / Ctrl+Shift+Z", label: "Undo and redo the last file change" },
      { keys: "F2", label: "Rename" },
      { keys: "Ctrl+E", label: "Edit a text file in Omafile" },
      { keys: "Ctrl+Shift+N", label: "New folder" },
      { keys: "Ctrl+N", label: "New file" },
      { keys: "Delete", label: "Move to trash, or delete permanently on network shares and inside the trash" },
      { keys: "Shift+Delete", label: "Delete permanently" },
      { keys: "Ctrl+I / Alt+Enter", label: "Properties" },
      { keys: "Ctrl+D", label: "Bookmark this folder" },
      { section: "Panes and tabs" },
      { keys: "Ctrl+T", label: "New tab" },
      { keys: "Ctrl+W", label: "Close the tab, or the window when it is the last one" },
      { keys: "Ctrl+Shift+T", label: "Reopen the last closed tab" },
      { keys: "Ctrl+PageUp / PageDown", label: "Previous and next tab" },
      { keys: "Ctrl+Tab / Ctrl+Shift+Tab", label: "Next and previous tab" },
      { keys: "Ctrl+Shift+PageUp / PageDown", label: "Move the tab left or right" },
      { keys: "Alt+1 to Alt+9", label: "Go to that tab" },
      { keys: "Middle click", label: "Open a folder in a new tab" },
      { keys: "Ctrl+Enter", label: "Open the folder under the cursor in a new tab" },
      { keys: "F6", label: "Split into two panes" },
      { keys: "Tab", label: "Switch the active pane, while split" },
      { keys: "Ctrl+Shift+C / Ctrl+Shift+M", label: "Copy and move to the other pane" },
      { section: "View" },
      { keys: "Ctrl+1 / Ctrl+2 / Ctrl+3 / Ctrl+4", label: "List, grid, compact and gallery" },
      { keys: "Ctrl+Plus / Ctrl+Minus", label: "Zoom in and out, also Ctrl with the scroll wheel" },
      { keys: "Ctrl+0", label: "Reset the zoom to 100 percent" },
      { keys: "Mouse back / forward", label: "Back and forward" },
      { keys: "Ctrl+H", label: "Show hidden files" },
      { keys: "F9 / Ctrl+B", label: "Show or hide the sidebar" },
      { keys: "Ctrl+F, or just type", label: "Search in this folder" },
      { keys: "Ctrl+Shift+F", label: "Search your whole home folder" },
      { keys: "Ctrl+Comma", label: "Settings" },
      { keys: "F1 / Ctrl+?", label: "This list" },
      { keys: "Ctrl+Q", label: "Close the window" },
      { section: "Preview" },
      { keys: "Space", label: "Open or close the preview of the item under the cursor" },
      { keys: "Arrows", label: "Previous and next item" },
      { keys: "Enter", label: "Open the item being previewed" },
      { keys: "Plus / Minus / 0", label: "Zoom a picture in, out and back to fit" },
      { keys: "K / P", label: "Play or pause audio" },
      { keys: "Shift+Left / Shift+Right", label: "Skip back or forward 5 seconds" },
      { keys: "M", label: "Mute audio" },
      { keys: "Escape", label: "Close the preview" },
      { section: "Text editor" },
      { keys: "Ctrl+S", label: "Save" },
      { keys: "Ctrl+F", label: "Find" },
      { keys: "Enter / Shift+Enter", label: "Next and previous match, in the find field" },
      { keys: "F3 / Shift+F3", label: "Next and previous match" },
      { keys: "Ctrl+Z / Ctrl+Shift+Z or Ctrl+Y", label: "Undo and redo" },
      { keys: "Tab / Shift+Tab", label: "Indent and outdent, every selected line at once" },
      { keys: "PageUp / PageDown", label: "Move a page, Shift+PageUp / PageDown to select" },
      { keys: "Alt+Z", label: "Turn line wrapping on or off" },
      { keys: "Escape / Ctrl+W / Ctrl+Q", label: "Close the editor" },
      { section: "Duplicates" },
      { keys: "Up / Down", label: "Previous and next group of copies" },
      { keys: "Left / Right", label: "Previous and next copy to compare" },
      { keys: "Delete", label: "Move the copy on the right to trash" },
      { keys: "Escape", label: "Close" },
      { section: "When a file already exists" },
      { keys: "R / K / S", label: "Replace, keep both, skip" },
      { keys: "A", label: "Do the same for the rest of this job, on or off" },
      { keys: "M / R", label: "Merge or replace, when the name is a folder on both sides" },
      { keys: "Escape", label: "Skip this one, or cancel the job when asked about folders" }
    ]
  }

  function isReadOnlyDialog() {
    return dialogMode === "properties" || dialogMode === "shortcuts" || dialogMode === "settings"
  }

  readonly property bool popupMode: service ? service.windowMode === "popup" : false
  readonly property real dialogRoom: Math.max(Style.space(140), height - Style.space(130))

  function boolSetting(key, fallback) {
    if (!service) return fallback
    var v = service.settingNow(key, fallback)
    if (typeof v === "boolean") return v
    var text = String(v).toLowerCase()
    if (text === "true" || text === "1" || text === "yes" || text === "on") return true
    if (text === "false" || text === "0" || text === "no" || text === "off") return false
    return fallback
  }

  function settingsSections() {
    return [
      { key: "opening", label: "Opening" },
      { key: "browsing", label: "Browsing" },
      { key: "view", label: "View size" },
      { key: "deleting", label: "Deleting" },
      { key: "commands", label: "Commands" },
      { key: "linkoder", label: "Linkoder" },
      { key: "bar", label: "Bar and trash" },
      { key: "drives", label: "Drives" },
      { key: "sevenzip", label: "7-Zip" }
    ]
  }

  function browsingRows() {
    return [
      { key: "showHidden", label: "Show hidden files",
        description: "Files and folders whose name starts with a dot" },
      { key: "sortDirsFirst", label: "Folders first",
        description: "List folders above files whatever the sort order" },
      { key: "thumbnails", label: "Previews and thumbnails",
        description: "Show images, video frames and document pages instead of a generic icon" },
      { key: "rememberFolderViews", label: "Remember the view for each folder",
        description: "A folder opens in the view you last picked there. Other folders open in the default view" },
      { key: "editorAutoSave", label: "Save edited text automatically", fallback: false,
        description: "The text editor saves a second after you stop typing and when it closes. Apps that reload their config on save, like Hyprland, then apply each change as you type" },
      { key: "extractOnOpen", label: "Extract archives when opened", fallback: false,
        description: "Double click or Enter extracts zip, tar, 7z and rar files next to themselves instead of opening them in your default app" }
    ]
  }

  function deletingRows() {
    return [
      { key: "useTrash", label: "Delete moves to trash",
        description: "Turn this off to delete permanently every time" },
      { key: "confirmTrash", label: "Confirm moves to trash",
        description: "Ask before items are moved to the trash" },
      { key: "confirmDelete", label: "Confirm permanent deletes",
        description: "Ask before anything is destroyed for good" }
    ]
  }

  function barRows() {
    return [
      { key: "showTransferBadge", label: "Transfer progress on the bar icon",
        description: "A progress ring while a copy or move is running" }
    ]
  }

  function textSetting(key, fallback) {
    if (!service) return fallback
    var v = service.settingNow(key, fallback)
    return v === undefined || v === null ? fallback : String(v)
  }

  function numberSetting(key, fallback) {
    if (!service) return fallback
    var v = service.settingNow(key, undefined)
    if (v === undefined || v === null || v === "") return fallback
    var n = Number(v)
    return isFinite(n) ? n : fallback
  }

  function applySettingNow(key, value) {
    if (!service) return
    service.updateSetting(key, value)
    if (key === "showHidden") {
      paneA.showHidden = value
      if (split) paneB.showHidden = value
    } else if (key === "sortDirsFirst") {
      paneA.dirsFirst = value
      if (split) paneB.dirsFirst = value
    } else if (key === "thumbnails") {
      paneA.thumbnails = value
      if (split) paneB.thumbnails = value
    }
    rememberSession()
  }

  function hiddenDriveRows() {
    if (!service) return []
    var out = []
    var list = service.hiddenDrives
    for (var i = 0; i < list.length; i++) out.push({ path: String(list[i]) })
    return out
  }

  function conflictMessage() {
    var payload = dialogPayload
    if (!payload || !payload.info) return ""
    var info = payload.info
    var exists = "\"" + Model.basename(String(info.dest || "")) + "\" already exists in this folder."
    if (info.folders) return exists + " Merge adds to it and asks about any file that clashes. Replace deletes it first. This applies to every folder in this job."
    if (info.destKind === "d") return exists + " Replace deletes that folder and everything in it."
    return exists
  }

  property var pendingConflicts: []
  property double conflictShownMs: 0
  readonly property int conflictKeyDelay: 600

  function presentConflict(jobId, info) {
    if (dialogMode !== "" || confirm.opened) {
      pendingConflicts = pendingConflicts.concat([{ jobId: jobId, info: info }])
      return
    }
    conflictShownMs = Date.now()
    conflictAll = false
    showDialog("conflict", info && info.destKind === "d" ? "Folder exists" : "File exists", "", { jobId: jobId, info: info })
  }

  function showNextConflict() {
    if (dialogMode !== "" || confirm.opened || pendingConflicts.length === 0) return
    var next = pendingConflicts[0]
    pendingConflicts = pendingConflicts.slice(1)
    presentConflict(next.jobId, next.info)
  }

  function resolveConflict(action, applyAll) {
    var payload = dialogPayload
    closeDialog()
    if (!payload || !service) return
    service.resolveConflict(payload.jobId, action, applyAll, payload.info ? payload.info.seq : undefined)
  }
}
