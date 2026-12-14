import importlib.machinery
import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.dom import minidom


def load_helper():
    path = Path(__file__).resolve().parents[1] / "bin" / "omafile-helper"
    loader = importlib.machinery.SourceFileLoader("recent_helper", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    helper = importlib.util.module_from_spec(spec)
    loader.exec_module(helper)
    return helper


class RecentHistory(unittest.TestCase):
    def setUp(self):
        self.helper = load_helper()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.history = Path(tmp.name) / "recently-used.xbel"
        self.helper.RECENT_FILE = str(self.history)

    def request(self, **fields):
        with patch.object(self.helper, "emit") as emit:
            self.helper.dispatch(dict(id=1, op="forgetrecent", **fields))
            return emit.call_args.args[0]

    def test_selection_matches_paths_and_retains_metadata(self):
        self.history.write_text('<xbel xmlns:b="urn:bookmark"><!--retain-->'
                                '<bookmark href="file:///a/a%20b"/><bookmark href="file://localhost/a/a%20b"/>'
                                '<bookmark href="file:///a/folder"/><bookmark href="file:///a/folder/child"/>'
                                '<bookmark href="file:///b/a%20b"><b:app name="editor"/></bookmark></xbel>')
        result = self.request(paths=["/a/a b", "/a/folder"])
        self.assertEqual(result["removed"], 3)
        with minidom.parse(str(self.history)) as doc:
            self.assertEqual([m.getAttribute("href") for m in doc.getElementsByTagName("bookmark")],
                             ["file:///a/folder/child", "file:///b/a%20b"])
            self.assertEqual(doc.getElementsByTagNameNS("urn:bookmark", "app")[0].getAttribute("name"), "editor")
            self.assertIn("<!--retain-->", doc.toxml())

    def test_clear_includes_entries_beyond_the_view_and_only_local_uris(self):
        self.history.write_text('<xbel>' + ''.join('<bookmark href="file:///missing/%s"/>' % i for i in range(250))
                                + '<bookmark href="https://example.org/"/><bookmark href="file://server/share"/></xbel>')
        self.assertEqual(self.request(all=True)["removed"], 250)
        unchanged = self.history.read_bytes()
        self.assertIn(b"file://server/share", unchanged)
        self.assertIn(b"https://example.org/", unchanged)
        for fields in ({}, {"all": False}, {"all": True, "paths": []}, {"paths": ["relative"]}):
            self.assertEqual(self.request(**fields)["code"], "EINVAL")
        self.assertEqual(self.request(paths=[])["removed"], 0)
        self.assertEqual(self.history.read_bytes(), unchanged)

    def test_rewrite_keeps_the_mode_and_reaches_the_disk_before_replacing(self):
        self.history.write_text('<xbel><bookmark href="file:///a/one"/><bookmark href="file:///a/two"/></xbel>')
        self.history.chmod(0o644)
        synced = []
        real_fsync, real_replace = os.fsync, os.replace
        def fsync(fd):
            synced.append(os.readlink("/proc/self/fd/%d" % fd))
            real_fsync(fd)
        def replace(src, dst):
            self.assertEqual(synced, [src])
            self.assertEqual(stat.S_IMODE(os.stat(src).st_mode), 0o644)
            real_replace(src, dst)
        with patch.object(self.helper.os, "fsync", side_effect=fsync), \
                patch.object(self.helper.os, "replace", side_effect=replace):
            self.assertEqual(self.request(paths=["/a/one"])["removed"], 1)
        self.assertEqual(stat.S_IMODE(self.history.stat().st_mode), 0o644)
        self.history.chmod(0o600)
        self.assertEqual(self.request(all=True)["removed"], 1)
        self.assertEqual(stat.S_IMODE(self.history.stat().st_mode), 0o600)

    def test_missing_or_malformed_history(self):
        self.assertEqual(self.request(all=True)["removed"], 0)
        self.assertFalse(self.history.exists())
        self.history.write_bytes(b"<xbel>")
        self.assertEqual(self.request(all=True)["t"], "error")
        self.assertEqual(self.history.read_bytes(), b"<xbel>")
