import QtQuick
import QtTest
import "FilePlugin/components" as Plugin

TestCase {
  id: test
  name: "Linkoder"
  onCompletedChanged: {
    var tally = null
    for (var i = 0; i < resources.length; ++i)
      if (typeof resources[i].failCount === "number")
        tally = resources[i]
    console.log(tally !== null && tally.passCount > 0 && tally.failCount === 0
      ? "OMAFILE_LINKODER_PASSED" : "OMAFILE_LINKODER_FAILED")
    Qt.quit()
  }
  property bool enabledSetting: false
  property bool picking: false
  property int selectedCount: 1
  property string statusText: ""
  property var menuEntry: ({kind: "f", path: "/tmp/file.md", name: "file.md"})
  property var service: test
  property var payload: null
  property var reply: null
  property var opened: []
  property var cancelled: []
  function activePane() { return test }
  function boolSetting(key, fallback) { return key === "lnkrEnabled" ? enabledSetting : fallback }
  function textSetting(key, fallback) { return key === "lnkrMakeBase" ? "example.org/make" : (key === "lnkrLinkBase" ? "example.org" : fallback) }
  function numberSetting(key, fallback) { return key === "lnkrMemoryMB" ? 1024 : fallback }
  function closeMenu() {}
  function request(data, handlers) { payload = data; reply = handlers; return 41 }
  property string launcherError: ""
  function openLinkoderUrl(url) { if (!launcherError) opened.push(url); return launcherError }
  function cancel(id) { cancelled.push(id) }

  Plugin.Linkoder { id: tool; browser: test }
  function init() {
    enabledSetting = false; picking = false; selectedCount = 1
    payload = null; reply = null; opened = []; cancelled = []; statusText = ""; launcherError = ""
  }
  function test_selection() {
    verify(!tool.canLink(menuEntry))
    enabledSetting = true
    verify(tool.canLink(menuEntry))
    verify(!tool.canLink({kind: "d"}))
    verify(!tool.canLink({kind: "b"}))
    selectedCount = 2
    verify(!tool.canLink(menuEntry))
    selectedCount = 1; picking = true
    verify(!tool.canLink(menuEntry))
  }
  function test_open_and_copy() {
    enabledSetting = true
    tool.launch(0, false)
    compare(payload, {op: "linkoder", mode: "rich", path: menuEntry.path, fragment: false,
                      variant: "v3", linkBase: "example.org", makeBase: "example.org/make", memoryMB: 1024})
    reply.onDone({id: 41, url: "https://example.org/#m:+&#"})
    compare(opened, ["https://example.org/#m:+&#"])
    tool.launch(1, true)
    compare(payload.mode, "safe"); verify(payload.fragment)
    reply.onDone({id: 41, copied: "fragment"})
    compare(statusText, "Copied fragment for file.md"); compare(opened.length, 1)
    tool.launch(2, false)
    compare(payload.mode, "make")
    reply.onDone({id: 41, copied: "url", note: ""})
    compare(statusText, "Link for file.md is over 120,000 bytes, copied instead of opened"); compare(opened.length, 1)
  }
  function test_codec_change_is_reported() {
    enabledSetting = true
    tool.launch(1, false)
    reply.onDone({id: 41, url: "https://example.org/#x", note: "v3 took too long, so v4 was used"})
    compare(statusText, "Opened link for file.md (v3 took too long, so v4 was used)")
    tool.launch(1, true)
    reply.onDone({id: 41, copied: "fragment", note: "v3 was too long, so v3 base64 was used"})
    compare(statusText, "Copied fragment for file.md (v3 was too long, so v3 base64 was used)")
  }
  function test_unavailable_launcher() {
    enabledSetting = true
    launcherError = "Application unavailable"
    tool.launch(0, false)
    reply.onDone({id: 41, url: "https://example.org/#data"})
    compare(statusText, launcherError)
    compare(opened.length, 0)
  }
  function test_cancel_before_reply() {
    enabledSetting = true
    tool.launch(0, false)
    enabledSetting = false
    compare(cancelled, [41])
    reply.onDone({id: 41, url: "https://example.org/#old"})
    compare(opened.length, 0)
  }
}
