import QtQuick 6.11
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../Icons.js" as Icons

Column {
  id: panel

  property var entry: null
  property var info: null
  property var identity: null
  property var service: null
  property real bytes: 0
  property int files: 0
  property int dirs: 0
  property bool usageDone: false
  property string openerMime: ""
  property string openerHandler: ""

  signal applied(string path, var settled)

  readonly property real labelWidth: Style.space(100)
  readonly property color fg: Commons.Color.popups.text
  readonly property color dim: Util.alpha(Commons.Color.popups.text, 0.55)
  readonly property bool isLink: info ? (Number(info.mode) & 61440) === 40960 : false
  readonly property bool isRoot: identity ? identity.root === true : false
  readonly property bool isOwner: info && identity ? info.uid === identity.uid : false
  readonly property bool held: info !== null && !info.error && !!info.pin
  readonly property bool canChmod: held && !isLink && (isOwner || isRoot)
  readonly property bool canChown: held && isRoot && !isLink
  readonly property int originalBits: info ? (Number(info.mode) & 4095) : 0
  readonly property int specialBits: info ? ((Number(info.mode) >> 9) & 7) : 0

  property int editBits: 0
  property string editGroup: ""
  property string editOwner: ""
  property bool recursive: false
  property bool busy: false
  property bool reading: false
  property int guardGeneration: 0
  property int inheritGeneration: 0
  property string errorText: ""
  property string tab: "general"
  property bool choosingOpener: false
  property bool ownerMenuOpen: false
  property bool groupMenuOpen: false
  property bool inheritOpen: false
  property bool confirmOpen: false
  onEntryChanged: {
    choosingOpener = false
    errorText = ""
    inheritNotice = ""
    reading = false
    inheritGeneration++
    probeFoldersAbove()
  }

  readonly property bool modeDirty: editBits !== originalBits
  readonly property bool groupDirty: info !== null && editGroup !== "" && editGroup !== String(info.group)
  readonly property bool ownerDirty: info !== null && editOwner !== "" && editOwner !== String(info.owner)
  readonly property bool dirty: modeDirty || groupDirty || ownerDirty

  spacing: Style.space(12)

  onInfoChanged: resetEdits()

  function resetEdits() {
    editBits = info ? (Number(info.mode) & 4095) : 0
    editGroup = info ? String(info.group || "") : ""
    editOwner = info ? String(info.owner || "") : ""
    inheritNotice = ""
    recursive = false
    ownerMenuOpen = false
    groupMenuOpen = false
    inheritOpen = false
    confirmOpen = false
  }
  onInheritOpenChanged: if (!inheritOpen && typeof inheritPathField !== "undefined") inheritPathField.text = ""

  function bitFor(row, col) {
    return 1 << (8 - (row * 3 + col))
  }

  function toggleBit(row, col) {
    if (!canChmod || busy) return
    errorText = ""
    inheritNotice = ""
    editBits = editBits ^ bitFor(row, col)
  }

  function specialBit(index) {
    return [2048, 1024, 512][index]
  }

  function toggleSpecial(bit) {
    if (!canChmod || busy) return
    errorText = ""
    inheritNotice = ""
    editBits = editBits ^ bit
  }

  readonly property string modeDigits: {
    var text = Model.formatOctal(editBits)
    return text.length >= 4 ? text : "0" + text
  }

  function templatedBits(from) {
    var nine = Number(from.mode) & 511
    var out = nine
    var took = []
    var left = []
    var dir = entry !== null && entry.isDir === true
    if ((Number(from.mode) & 2048) !== 0) left.push("setuid, which the first write drops")
    if ((Number(from.mode) & 1024) !== 0) {
      if (dir) { out = out | 1024; took.push("setgid") }
      else left.push("setgid, which only holds on a folder")
    }
    if ((Number(from.mode) & 512) !== 0) {
      if (dir && (nine & 18) !== 0) { out = out | 512; took.push("the sticky bit") }
      else left.push("the sticky bit, which only belongs where others can write")
    }
    return { bits: out, took: took, left: left }
  }

  function templateNotice(copy) {
    var text = "Copied " + (Model.formatOctal(copy.bits).length >= 4
      ? Model.formatOctal(copy.bits) : "0" + Model.formatOctal(copy.bits))
    if (copy.took.length > 0) text = text + ", including " + copy.took.join(" and ")
    if (copy.left.length > 0) text = text + "; left out " + copy.left.join(" and ")
    return text
  }

  function uniqueNames(lists) {
    var out = []
    var seen = {}
    for (var i = 0; i < lists.length; i++)
      for (var j = 0; j < lists[i].length; j++) {
        var name = String(lists[i][j] || "")
        if (name === "" || seen[name] === true) continue
        seen[name] = true
        out.push(name)
      }
    return out
  }

  function optionList(names, needsAuth) {
    var out = []
    for (var i = 0; i < names.length; i++)
      out.push({ value: names[i], label: names[i], needsAuth: needsAuth(names[i]) === true })
    return out
  }

  function ownerOptions() {
    return optionList(uniqueNames([
      identity && identity.users ? identity.users : [],
      identity && identity.allUsers ? identity.allUsers : [],
      info ? [String(info.owner || "")] : []
    ]), function () { return !canChown })
  }

  function groupSettable(name) {
    if (!canChmod) return false
    if (isRoot) return true
    var mine = identity && identity.groups ? identity.groups : []
    return mine.indexOf(name) >= 0
  }

  function groupOptions() {
    return optionList(uniqueNames([
      identity && identity.groups ? identity.groups : [],
      info ? [String(info.group || "")] : [],
      identity && identity.allGroups ? identity.allGroups : []
    ]), function (name) { return !groupSettable(name) })
  }

  readonly property bool ownerNeedsAuth: ownerDirty && !canChown
  readonly property bool groupNeedsAuth: groupDirty && !groupSettable(editGroup)
  readonly property bool authNeeded: ownerNeedsAuth || groupNeedsAuth

  property string guardFolder: ""
  property string inheritNotice: ""

  readonly property bool pathGuarded: guardFolder !== "" && !canChown
  readonly property bool ownerChangeEnabled: held && !isLink && (guardFolder === "" || canChown)
  readonly property bool groupChangeEnabled: held && !isLink && (guardFolder === "" || canChmod
    && (isRoot || (identity && identity.groups ? identity.groups.length > 0 : false)))

  function probeFoldersAbove() {
    guardFolder = ""
    var generation = ++guardGeneration
    if (!service || !entry) return
    var path = String(entry.path || "")
    if (path === "") return
    var home = String(Quickshell.env("HOME") || "")
    service.folderGuard(path, function (m) {
      if (generation !== panel.guardGeneration || !panel.entry || String(panel.entry.path || "") !== path) return
      panel.guardFolder = m && m.folder ? panel.showFolder(String(m.folder), home) : ""
    })
  }

  function showFolder(path, home) {
    return home !== "" && path.indexOf(home + "/") === 0 ? "~" + path.substring(home.length) : path
  }

  function chooseOwner(name) {
    if (busy) return
    errorText = ""
    inheritNotice = ""
    ownerMenuOpen = false
    editOwner = name
    confirmOpen = ownerDirty || groupDirty
  }

  function chooseGroup(name) {
    if (busy) return
    errorText = ""
    inheritNotice = ""
    groupMenuOpen = false
    editGroup = name
    confirmOpen = ownerDirty || groupDirty
  }

  function inheritSource() {
    if (!entry) return ""
    var home = service && service.home ? String(service.home) : ""
    return Model.resolveTargetPath(inheritPathField.text, Model.dirname(String(entry.path || "")), home)
  }

  function inheritFrom() {
    if (!service || !entry || busy || reading) return
    var source = inheritSource()
    if (source === "") {
      errorText = "Enter the path to copy permissions from"
      return
    }
    reading = true
    errorText = ""
    var generation = ++inheritGeneration
    service.statPaths([source], function (items) {
      if (generation !== panel.inheritGeneration) return
      panel.reading = false
      var from = items && items.length > 0 ? items[0] : null
      if (!from || from.error) {
        panel.errorText = "Could not read " + Model.basename(source)
        return
      }
      if ((Number(from.mode) & 61440) === 40960) {
        panel.errorText = "That path is a link. Enter the path it points to instead"
        return
      }
      var copy = panel.templatedBits(from)
      if (panel.canChmod) {
        panel.editBits = copy.bits
        panel.inheritNotice = panel.templateNotice(copy)
      }
      panel.editOwner = String(from.owner || panel.editOwner)
      panel.editGroup = String(from.group || panel.editGroup)
      panel.inheritOpen = false
      if (panel.dirty) panel.confirmOpen = true
      else panel.errorText = "Those permissions are already the same here"
    }, false, function () {
      if (generation !== panel.inheritGeneration) return
      panel.reading = false
      panel.errorText = "Could not read " + Model.basename(source)
    })
  }

  function acceptConfirm() {
    if (busy) return
    confirmOpen = false
    apply()
  }

  function cancelConfirm() {
    if (busy) return
    confirmOpen = false
    resetEdits()
    errorText = ""
  }

  function revert() {
    if (busy) return
    resetEdits()
    errorText = ""
  }

  function reasonOf(m) {
    var text = String((m && m.message) || (m && m.code) || "Could not apply the change")
    var home = String(Quickshell.env("HOME") || "")
    if (m && m.failed && String(m.failed) !== String(m.path || "")) text = text + " at " + showFolder(String(m.failed), home)
    if (m && Number(m.changed) > 0)
      text = withNote(text, Model.formatCount(m.changed, "item was", "items were") + " already changed.")
    return text
  }

  function skippedNote(m) {
    var count = m ? Number(m.skipped) || 0 : 0
    if (count <= 0) return ""
    var first = m.skippedPaths && m.skippedPaths.length > 0 ? String(m.skippedPaths[0]) : ""
    var home = String(Quickshell.env("HOME") || "")
    return "Could not open " + Model.formatCount(count, "folder", "folders") + " inside, so what is in them was not changed"
      + (first !== "" ? ": " + showFolder(first, home) : "")
  }

  function withNote(reason, note) {
    var text = String(reason || "Could not apply the change")
    return (/[.!?]$/.test(text) ? text + " " : text + ". ") + note
  }

  function apply() {
    if (!service || !entry || !held || busy || reading || !dirty) return
    var job = {
      service: service,
      path: String(entry.path),
      pin: String(info.pin),
      owner: ownerDirty ? editOwner : "",
      group: groupDirty ? editGroup : "",
      ownerDirty: ownerDirty,
      groupDirty: groupDirty,
      privileged: authNeeded,
      tree: recursive && entry.isDir === true && !authNeeded,
      change: modeDirty ? Model.modeChange(originalBits, editBits) : null
    }
    busy = true
    errorText = ""
    var written = null
    var skipped = ""
    var settle = function (message) {
      var text = message || ""
      if (skipped !== "") text = text === "" ? skipped : panel.withNote(text, skipped)
      panel.errorText = text
      panel.applied(job.path, function () { panel.busy = false })
    }
    var failed = function (m) { settle(panel.reasonOf(m)) }
    var ownerFailed = function (m) {
      if (written === null) {
        failed(m)
        return
      }
      var reason = panel.reasonOf(m)
      if (job.tree) {
        settle(panel.withNote(reason, "The permission bits were already written."))
        return
      }
      job.service.changeMode(job.path, written.clear, written.set, false, job.pin, true,
        function () { settle(panel.withNote(reason, "The permission bits were put back.")) },
        function () { settle(panel.withNote(reason, "The permission bits were written and could not be put back.")) })
    }
    var changeOwnerNow = function () {
      if (!job.ownerDirty && !job.groupDirty) {
        settle("")
        return
      }
      job.service.changeOwner(job.path, job.owner, job.group, job.tree, job.privileged, job.pin, function (m) {
        if (skipped === "") skipped = panel.skippedNote(m)
        settle("")
      }, ownerFailed)
    }
    if (job.change !== null) {
      job.service.changeMode(job.path, job.change.set, job.change.clear, job.tree, job.pin, false, function (m) {
        written = job.change
        skipped = panel.skippedNote(m)
        changeOwnerNow()
      }, failed)
    } else changeOwnerNow()
  }

  Row {
    id: tabBar
    width: parent.width
    spacing: Style.space(4)

    Repeater {
      model: [{ key: "general", label: "General" }, { key: "security", label: "Security" }]

      delegate: Button {
        required property var modelData
        objectName: modelData.key + "Tab"
        text: modelData.label
        bordered: true
        selected: panel.tab === modelData.key
        onClicked: panel.tab = modelData.key
      }
    }
  }

  function generalGroups() {
    if (!entry) return []
    var groups = []
    var kind = []
    kind.push({ label: "Type of file", value: Model.kindLabel(entry) + (openerMime !== "" && !entry.isDir ? " (" + openerMime + ")" : "") })
    if (!entry.isDir) kind.push({ label: "Opens with", opener: true })
    if (entry.linkTarget) kind.push({ label: "Links to", value: String(entry.linkTarget) })
    groups.push(kind)

    var place = []
    place.push({ label: "Location", value: Model.dirname(entry.path) })
    if (!entry.isDir) {
      place.push({ label: "Size", value: Model.formatSize(entry.size) + "  (" + Model.formatExactSize(entry.size) + ")" })
    } else if (!entry.skipUsage) {
      place.push({ label: "Size", value: Model.formatSize(bytes) + "  (" + Model.formatExactSize(bytes) + ")" })
      place.push({ label: "Contains", value: Model.formatCount(files, "file", "files") + ", " + Model.formatCount(dirs, "folder", "folders") })
    }
    if (info && !info.error && info.disk !== undefined && !entry.isDir) {
      place.push({ label: "Size on disk", value: Model.formatSize(info.disk) + "  (" + Model.formatExactSize(info.disk) + ")" })
    }
    groups.push(place)

    var times = [{ label: "Modified", value: Model.formatFullDate(entry.mtime) }]
    if (info && !info.error) {
      if (info.atime) times.push({ label: "Accessed", value: Model.formatFullDate(info.atime) })
      if (info.ctime) times.push({ label: "Changed", value: Model.formatFullDate(info.ctime) })
    }
    groups.push(times)
    return groups
  }

  signal openerChosen(string handler)

  function openerApp() {
    if (openerHandler === "") return null
    return DesktopEntries.byId(openerHandler.replace(/\.desktop$/, ""))
  }

  function appOptions() {
    var out = []
    var all = DesktopEntries.applications ? DesktopEntries.applications.values : []
    for (var i = 0; i < all.length; i++) {
      var app = all[i]
      if (!app || app.noDisplay || !app.id) continue
      out.push({ value: String(app.id) + ".desktop", label: String(app.name || app.id) })
    }
    out.sort(function (a, b) { return a.label.toLowerCase() < b.label.toLowerCase() ? -1 : 1 })
    return out
  }

  readonly property real tallest: Math.max(generalSection.implicitHeight, permissionsSection.implicitHeight)

  Column {
    id: generalSection
    width: parent.width
    visible: panel.tab === "general"
    spacing: Style.space(10)

    Row {
      width: parent.width
      spacing: Style.space(14)

      Text {
        textFormat: Text.PlainText
        width: Style.space(40)
        height: Style.space(40)
        verticalAlignment: Text.AlignVCenter
        horizontalAlignment: Text.AlignHCenter
        text: panel.entry ? Icons.glyphFor(panel.entry) : ""
        color: panel.entry && panel.entry.isDir ? Commons.Color.accent : Util.alpha(panel.fg, 0.8)
        font.family: Style.font.family
        font.pixelSize: Style.font.display
      }

      Rectangle {
        width: parent.width - Style.space(54)
        height: Style.spacing.controlHeight
        anchors.verticalCenter: parent.verticalCenter
        color: "transparent"
        radius: Math.min(Style.cornerRadius, Style.space(5))
        border.width: Math.max(1, Style.space(1))
        border.color: Util.alpha(panel.fg, 0.3)

        Text {
          textFormat: Text.PlainText
          anchors.fill: parent
          anchors.leftMargin: Style.space(8)
          anchors.rightMargin: Style.space(8)
          verticalAlignment: Text.AlignVCenter
          text: panel.entry ? (panel.entry.placeLabel || panel.entry.name) : ""
          color: panel.fg
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          elide: Text.ElideMiddle
        }
      }
    }

    Repeater {
      model: panel.generalGroups()

      delegate: Column {
        id: group
        required property var modelData
        width: generalSection.width
        spacing: Style.space(6)

        Rectangle {
          width: parent.width
          height: 1
          color: Util.alpha(panel.fg, 0.14)
        }

        Item { width: 1; height: Style.space(2) }

        Repeater {
          model: group.modelData

          delegate: Row {
            id: infoRow
            required property var modelData
            width: group.width
            spacing: Style.space(10)

            Text {
              textFormat: Text.PlainText
              width: panel.labelWidth
              anchors.verticalCenter: parent.verticalCenter
              text: infoRow.modelData.label + ":"
              color: panel.dim
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
            }

            Text {
              textFormat: Text.PlainText
              visible: !infoRow.modelData.opener
              width: parent.width - panel.labelWidth - Style.space(10)
              anchors.verticalCenter: parent.verticalCenter
              text: infoRow.modelData.value || ""
              color: panel.fg
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              elide: Text.ElideMiddle
            }

            Row {
              visible: infoRow.modelData.opener === true
              width: parent.width - panel.labelWidth - Style.space(10)
              spacing: Style.space(8)
              anchors.verticalCenter: parent.verticalCenter

              Image {
                width: Style.space(18)
                height: Style.space(18)
                anchors.verticalCenter: parent.verticalCenter
                visible: status === Image.Ready
                sourceSize: Qt.size(width * 2, height * 2)
                source: panel.openerApp() && panel.openerApp().icon ? Quickshell.iconPath(panel.openerApp().icon, true) : ""
              }

              Item {
                width: parent.width - Style.space(26)
                height: Style.spacing.controlHeight
                anchors.verticalCenter: parent.verticalCenter

                Button {
                  objectName: "changeOpenerButton"
                  anchors.fill: parent
                  visible: !panel.choosingOpener
                  bordered: true
                  leftAlign: true
                  text: panel.openerApp() ? String(panel.openerApp().name || panel.openerHandler) : "Choose an application"
                  onClicked: panel.choosingOpener = true

                  Text {
                    textFormat: Text.PlainText
                    anchors.right: parent.right
                    anchors.rightMargin: Style.spacing.controlPaddingX
                    anchors.verticalCenter: parent.verticalCenter
                    text: Icons.actionGlyph("chevronDown")
                    color: panel.fg
                    font.family: Style.font.family
                    font.pixelSize: Style.font.caption
                  }
                }

                Loader {
                  objectName: "changeOpenerLoader"
                  anchors.fill: parent
                  active: panel.choosingOpener && infoRow.modelData.opener === true
                  sourceComponent: AppChooser {
                    objectName: "changeOpener"
                    showLabel: false
                    triggerLabel: "Choose an application"
                    placeholderText: "Search applications"
                    options: panel.appOptions()
                    value: panel.openerHandler
                    onChanged: function (v) { panel.openerChosen(v) }
                    onPopupOpenChanged: if (!popupOpen) Qt.callLater(function () { panel.choosingOpener = false })
                    Component.onCompleted: Qt.callLater(open)
                  }
                }
              }
            }
          }
        }

        Item { width: 1; height: Style.space(2) }
      }
    }
  }

  Column {
    id: permissionsSection
    width: parent.width
    visible: panel.tab === "security" && panel.info !== null && !panel.info.error
    spacing: Style.space(8)

    Row {
      width: parent.width
      spacing: Style.space(10)
      height: Style.spacing.controlHeight

      Text {
        textFormat: Text.PlainText
        width: panel.labelWidth
        anchors.verticalCenter: parent.verticalCenter
        text: "Owner:"
        color: panel.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
      }

      Text {
        objectName: "ownerValue"
        textFormat: Text.PlainText
        width: parent.width - panel.labelWidth - (panel.ownerChangeEnabled ? ownerChangeButton.implicitWidth : ownerChangeLabel.implicitWidth)
          - Style.space(20)
        anchors.verticalCenter: parent.verticalCenter
        text: panel.editOwner !== "" ? panel.editOwner : (panel.info ? String(panel.info.owner || "") : "")
        color: panel.ownerDirty ? Commons.Color.accent : panel.fg
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
      }

      Button {
        id: ownerChangeButton
        objectName: "ownerChangeButton"
        visible: panel.ownerChangeEnabled
        enabled: !panel.busy
        opacity: enabled ? 1 : 0.4
        anchors.verticalCenter: parent.verticalCenter
        text: panel.ownerMenuOpen ? "Close" : "Change"
        bordered: true
        onClicked: {
          panel.groupMenuOpen = false
          panel.ownerMenuOpen = !panel.ownerMenuOpen
        }
      }

      Text {
        id: ownerChangeLabel
        objectName: "ownerChangeLabel"
        textFormat: Text.PlainText
        visible: !panel.ownerChangeEnabled
        text: "Change N/A"
        color: panel.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    ChoiceList {
      objectName: "ownerChoices"
      width: parent.width
      enabled: !panel.busy
      guard: panel.pathGuarded
      visible: panel.ownerMenuOpen
      options: panel.ownerMenuOpen ? panel.ownerOptions() : []
      emptyLabel: "No other accounts to list"
      onPicked: function (value) { panel.chooseOwner(value) }
    }


    Row {
      width: parent.width
      spacing: Style.space(10)
      height: Style.spacing.controlHeight

      Text {
        textFormat: Text.PlainText
        width: panel.labelWidth
        anchors.verticalCenter: parent.verticalCenter
        text: "Group:"
        color: panel.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
      }

      Text {
        objectName: "groupValue"
        textFormat: Text.PlainText
        width: parent.width - panel.labelWidth - (panel.groupChangeEnabled ? groupChangeButton.implicitWidth : groupChangeLabel.implicitWidth)
          - Style.space(20)
        anchors.verticalCenter: parent.verticalCenter
        text: panel.editGroup !== "" ? panel.editGroup : (panel.info ? String(panel.info.group || "") : "")
        color: panel.groupDirty ? Commons.Color.accent : panel.fg
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
      }

      Button {
        id: groupChangeButton
        objectName: "groupChangeButton"
        visible: panel.groupChangeEnabled
        enabled: !panel.busy
        opacity: enabled ? 1 : 0.4
        anchors.verticalCenter: parent.verticalCenter
        text: panel.groupMenuOpen ? "Close" : "Change"
        bordered: true
        onClicked: {
          panel.ownerMenuOpen = false
          panel.groupMenuOpen = !panel.groupMenuOpen
        }
      }

      Text {
        id: groupChangeLabel
        objectName: "groupChangeLabel"
        textFormat: Text.PlainText
        visible: !panel.groupChangeEnabled
        text: "Change N/A"
        color: panel.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    ChoiceList {
      objectName: "groupChoices"
      width: parent.width
      enabled: !panel.busy
      guard: panel.pathGuarded
      visible: panel.groupMenuOpen
      options: panel.groupMenuOpen ? panel.groupOptions() : []
      emptyLabel: "No other groups to list"
      onPicked: function (value) { panel.chooseGroup(value) }
    }


    Text {
      objectName: "ownerNote"
      textFormat: Text.PlainText
      width: parent.width
      visible: panel.isLink
      text: "Open the link target to change its owner or group"
      color: panel.dim
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
      wrapMode: Text.Wrap
    }

    Text {
      objectName: "specialBitsNote"
      width: parent.width
      visible: panel.specialBits !== 0 && (panel.ownerDirty || panel.groupDirty)
      textFormat: Text.PlainText
      text: "Handing this item to another account or group clears its setuid and setgid bits."
      color: Commons.Color.urgent
      font.family: Style.font.family
      font.pixelSize: Style.font.bodySmall
      wrapMode: Text.WordWrap
    }

    Column {
      id: matrix
      width: parent.width
      spacing: Style.space(4)

      readonly property real cellWidth: (width - panel.labelWidth - Style.space(10)) / 3

      Row {
        width: parent.width
        spacing: Style.space(10)

        Item { width: panel.labelWidth; height: 1 }

        Repeater {
          model: ["Read", "Write", panel.entry && panel.entry.isDir ? "Open" : "Execute"]

          delegate: Text {
            required property string modelData
            textFormat: Text.PlainText
            width: matrix.cellWidth - Style.space(10) * 2 / 3
            horizontalAlignment: Text.AlignHCenter
            text: modelData
            color: panel.dim
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }

      }

      Repeater {
        model: ["Owner", "Group", "Others"]

        delegate: Row {
          id: matrixRow
          required property string modelData
          required property int index
          width: matrix.width
          spacing: Style.space(10)
          height: Style.space(26)

          Text {
            textFormat: Text.PlainText
            width: panel.labelWidth
            anchors.verticalCenter: parent.verticalCenter
                text: matrixRow.modelData
            color: panel.dim
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Repeater {
            model: 3

            delegate: Item {
              id: cell
              required property int index
              readonly property int bit: panel.bitFor(matrixRow.index, cell.index)
              readonly property bool on: (panel.editBits & bit) !== 0
              readonly property bool changed: ((panel.originalBits & bit) !== 0) !== on
              width: matrix.cellWidth - Style.space(10) * 2 / 3
              height: matrixRow.height

              Rectangle {
                objectName: "permBox"
                anchors.centerIn: parent
                width: Style.space(18)
                height: Style.space(18)
                radius: Math.min(Style.cornerRadius, Style.space(5))
                color: cell.on ? Commons.Color.accent : "transparent"
                opacity: panel.canChmod ? 1 : 0.5
                border.width: Math.max(1, Style.space(1))
                border.color: cell.changed ? Commons.Color.accent : Util.alpha(panel.fg, 0.4)

                Text {
                  textFormat: Text.PlainText
                  anchors.centerIn: parent
                  visible: cell.on
                  text: "✓"
                  color: Commons.Color.popups.background
                  font.family: Style.font.family
                  font.pixelSize: Style.font.bodySmall
                  font.bold: true
                }
              }

              MouseArea {
                anchors.fill: parent
                enabled: panel.canChmod && !panel.busy
                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: panel.toggleBit(matrixRow.index, cell.index)
              }
            }
          }
        }
      }
      Row {
        width: parent.width
        spacing: Style.space(10)
        height: Style.space(22)

        Text {
          objectName: "specialBitsHeader"
          textFormat: Text.PlainText
          width: panel.labelWidth
          anchors.verticalCenter: parent.verticalCenter
          text: "Special"
          color: panel.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
        }

        Repeater {
          model: ["Setuid", "Setgid", "Sticky"]

          delegate: Text {
            required property string modelData
            textFormat: Text.PlainText
            width: matrix.cellWidth - Style.space(10) * 2 / 3
            horizontalAlignment: Text.AlignHCenter
            text: modelData
            color: panel.dim
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }
      }

      Row {
        id: specialBitsRow
        width: parent.width
        spacing: Style.space(10)
        height: Style.space(26)

        Item { width: panel.labelWidth; height: 1 }

        Repeater {
          model: ["Setuid", "Setgid", "Sticky"]

          delegate: Item {
            id: specialCell
            required property int index
            readonly property int bit: panel.specialBit(specialCell.index)
            readonly property bool on: (panel.editBits & bit) !== 0
            readonly property bool changed: ((panel.originalBits & bit) !== 0) !== on
            width: matrix.cellWidth - Style.space(10) * 2 / 3
            height: specialBitsRow.height

            Rectangle {
              objectName: "specialBit"
              anchors.centerIn: parent
              width: Style.space(18)
              height: Style.space(18)
              radius: Math.min(Style.cornerRadius, Style.space(5))
              color: specialCell.on ? Commons.Color.accent : "transparent"
              opacity: panel.canChmod ? 1 : 0.5
              border.width: Math.max(1, Style.space(1))
              border.color: specialCell.changed ? Commons.Color.accent : Util.alpha(panel.fg, 0.4)

              Text {
                textFormat: Text.PlainText
                anchors.centerIn: parent
                visible: specialCell.on
                text: "\u2713"
                color: Commons.Color.popups.background
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.bold: true
              }
            }

            MouseArea {
              anchors.fill: parent
              enabled: panel.canChmod && !panel.busy
              cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
              onClicked: panel.toggleSpecial(specialCell.bit)
            }
          }
        }
      }
    }

    Row {
      width: parent.width
      spacing: Style.space(10)

      Text {
        textFormat: Text.PlainText
        width: panel.labelWidth
        text: "Mode:"
        color: panel.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
      }

      Text {
        objectName: "modeText"
        textFormat: Text.PlainText
        width: parent.width - panel.labelWidth - Style.space(10)
        text: panel.modeDigits + "   "
          + Model.formatMode(((panel.info ? Number(panel.info.mode) : 0) & ~511) | panel.editBits)
        color: panel.modeDirty ? Commons.Color.accent : panel.fg
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
      }
    }

    Button {
      objectName: "inheritButton"
      text: "Inherit from"
      bordered: true
      visible: !panel.isLink
      enabled: !panel.busy
      opacity: enabled ? 1 : 0.4
      onClicked: {
        panel.inheritOpen = !panel.inheritOpen
        if (panel.inheritOpen) Qt.callLater(function () { inheritPathField.forceActiveFocus() })
      }
    }

    Column {
      width: parent.width
      visible: panel.inheritOpen && !panel.isLink
      spacing: Style.space(6)

      Item {
        width: parent.width
        height: Style.spacing.controlHeight

        Button {
          id: inheritUseButton
          objectName: "inheritUseButton"
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: panel.reading ? "Reading" : "Use"
          bordered: true
          enabled: !panel.busy
          opacity: enabled ? 1 : 0.4
          onClicked: panel.inheritFrom()
        }

        EditField {
          id: inheritPathField
          objectName: "inheritPathField"
          anchors.left: parent.left
          anchors.right: inheritUseButton.left
          anchors.rightMargin: Style.space(10)
          anchors.verticalCenter: parent.verticalCenter
          enabled: !panel.busy
          placeholderText: "Absolute path to copy permissions from"
          onAccepted: panel.inheritFrom()
          Keys.onEscapePressed: panel.inheritOpen = false
        }
      }

      Text {
        objectName: "inheritNote"
        textFormat: Text.PlainText
        width: parent.width
        text: "Type the absolute path to copy permissions from. A relative path is accepted too: it resolves to an absolute path against this folder."
        color: panel.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        wrapMode: Text.Wrap
      }
    }

    Text {
      objectName: "templateNote"
      textFormat: Text.PlainText
      width: parent.width
      visible: panel.inheritNotice !== ""
      text: panel.inheritNotice
      color: panel.dim
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
      wrapMode: Text.Wrap
    }

    Text {
      objectName: "permNote"
      textFormat: Text.PlainText
      width: parent.width
      visible: !panel.canChmod
      text: panel.isLink ? "Open the link target to change its permissions"
        : panel.info !== null && !panel.info.error && !panel.held
          ? "Omafile could not open this item safely, so its permissions cannot be changed here"
        : "Only the owner can change these permissions"
      color: panel.dim
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
      wrapMode: Text.Wrap
    }

    Toggle {
      objectName: "recursiveToggle"
      width: parent.width
      visible: panel.canChmod && panel.entry !== null && panel.entry.isDir && !panel.authNeeded
      enabled: !panel.busy
      opacity: enabled ? 1 : 0.4
      label: "Apply to enclosed items"
      description: "Also change everything inside this folder"
      checked: panel.recursive
      onClicked: if (!panel.busy) panel.recursive = !panel.recursive
    }

    Text {
      objectName: "authFolderOnlyNote"
      textFormat: Text.PlainText
      width: parent.width
      visible: panel.entry !== null && panel.entry.isDir && panel.authNeeded
      text: "Changes that need authentication apply to this folder only"
      color: panel.dim
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
      wrapMode: Text.Wrap
    }

    Text {
      objectName: "pathGuardNote"
      textFormat: Text.PlainText
      width: parent.width
      visible: panel.pathGuarded
      text: "a folder in this path can be changed by others"
      color: Commons.Color.urgent
      font.family: Style.font.family
      font.pixelSize: Style.font.bodySmall
      wrapMode: Text.Wrap
    }

    Text {
      objectName: "pathGuardFolder"
      textFormat: Text.PlainText
      width: parent.width
      visible: panel.pathGuarded
      text: panel.guardFolder
      color: Commons.Color.urgent
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
      elide: Text.ElideMiddle
    }

    Text {
      objectName: "permissionsError"
      textFormat: Text.PlainText
      width: parent.width
      visible: panel.errorText !== ""
      text: panel.errorText
      color: Commons.Color.urgent
      font.family: Style.font.family
      font.pixelSize: Style.font.bodySmall
      wrapMode: Text.Wrap
    }

    Row {
      objectName: "confirmRow"
      width: parent.width
      layoutDirection: Qt.RightToLeft
      spacing: Style.space(8)
      visible: panel.confirmOpen && panel.dirty

      Button {
        objectName: "confirmYes"
        text: panel.busy ? "Applying" : "Yes"
        enabled: !panel.busy
        bordered: true
        selected: true
        onClicked: panel.acceptConfirm()
      }

      Button {
        objectName: "confirmCancel"
        text: "Cancel"
        enabled: !panel.busy
        opacity: enabled ? 1 : 0.4
        bordered: true
        foreground: Commons.Color.urgent
        onClicked: panel.cancelConfirm()
      }

      Text {
        objectName: "confirmQuestion"
        textFormat: Text.PlainText
        anchors.verticalCenter: parent.verticalCenter
        text: "Are you sure?"
        color: panel.fg
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
      }
    }

    Row {
      width: parent.width
      layoutDirection: Qt.RightToLeft
      spacing: Style.space(8)
      visible: panel.dirty && !panel.confirmOpen

      Button {
        objectName: "applyPermissions"
        text: panel.busy ? "Applying" : "Apply"
        enabled: !panel.busy
        bordered: true
        onClicked: panel.apply()
      }

      Button {
        objectName: "revertPermissions"
        text: "Revert"
        enabled: !panel.busy
        opacity: enabled ? 1 : 0.4
        bordered: true
        onClicked: panel.revert()
      }
    }
  }

  Column {
    id: permissionsGoneSection
    width: parent.width
    visible: panel.tab === "security" && panel.info !== null && !!panel.info.error
    spacing: Style.space(8)

    Text {
      objectName: "permissionsGoneNote"
      textFormat: Text.PlainText
      width: parent.width
      text: "This item is no longer here."
      color: panel.dim
      font.family: Style.font.family
      font.pixelSize: Style.font.bodySmall
    }

    Text {
      objectName: "permissionsGoneError"
      textFormat: Text.PlainText
      width: parent.width
      visible: panel.errorText !== ""
      text: panel.errorText
      color: Commons.Color.urgent
      font.family: Style.font.family
      font.pixelSize: Style.font.bodySmall
      wrapMode: Text.Wrap
    }
  }

  Item {
    width: 1
    height: Math.max(0, panel.tallest - (panel.tab === "general" ? generalSection.implicitHeight
      : Math.max(permissionsSection.implicitHeight, permissionsGoneSection.implicitHeight)))
  }
}
