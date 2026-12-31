import QtQuick
import QtTest
import Quickshell
import "FilePlugin/components" as Plugin
ShellRoot {
  id: harness
  property bool passed: false
  FloatingWindow {
    id: window
    visible: true
    implicitWidth: 700; implicitHeight: 1400
    QtObject {
      id: browser
      property var settings: ({ lnkrEnabled: true })
      property var writes: []
      property var service: browser
      function settingNow(key, fallback) { return settings[key] !== undefined ? settings[key] : fallback }
      function updateSetting(key, value) {
        settings = Object.assign({}, settings, { [key]: value })
        writes.push([key, value])
      }
      function boolSetting(key, fallback) { return settingNow(key, fallback) }
      function textSetting(key, fallback) { return String(settingNow(key, fallback)) }
      function numberSetting(key, fallback) { return Number(settingNow(key, fallback)) }
      function applySettingNow(key, value) { updateSetting(key, value) }
    }
    Plugin.LinkoderSettings { id: panel; width: 600; browser: browser }
    TestCase {
      name: "LinkoderSlider"
      when: window.visible
      onCompletedChanged: {
        if (!harness.passed) console.log("OMAFILE_LINKODER_SLIDER_FAILED")
        Qt.quit()
      }
      function stopX(slider, stop) {
        return slider.knobSize / 2 + (slider.width - slider.knobSize) * stop / slider.maximum
      }
      function saved(slider, stop, megabytes, how) {
        compare(browser.writes, [["lnkrMemoryMB", megabytes]], how + " saves once")
        compare(slider.liveValue, stop, how + " keeps the knob where it was left")
        browser.writes = []
      }
      function test_every_way_to_move_it_saves() {
        tryVerify(function () { return findChild(panel, "memorySlider") !== null && findChild(panel, "memorySlider").width > 100 })
        var slider = findChild(panel, "memorySlider")
        var y = slider.height / 2
        compare(slider.value, 0)
        mousePress(slider, stopX(slider, 0), y)
        for (var i = 1; i <= 6; ++i) mouseMove(slider, stopX(slider, i / 2), y, 10)
        compare(browser.writes, [], "nothing is saved while dragging")
        mouseRelease(slider, stopX(slider, 3), y)
        saved(slider, 3, 3072, "a drag")
        mouseClick(slider, stopX(slider, 1), y)
        saved(slider, 1, 1536, "a click")
        mouseWheel(slider, slider.width / 2, y, 0, 120)
        saved(slider, 2, 2048, "the wheel")
        mouseClick(findChild(panel, "memoryReset"))
        saved(slider, 0, 1024, "reset")
        console.log("OMAFILE_LINKODER_SLIDER_PASSED")
        harness.passed = true
      }
    }
  }
}
